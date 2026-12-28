"""Independent TLS 1.2 MemoryBIO peer. Pipe commands never contain session material."""
import hashlib
import json
from pathlib import Path
import ssl
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'tools/p4_v212')]
from peer import deny_network, read, send


def fixtures():
    sys.path[:0] = [str(ROOT/'tools/p4_v206'), str(ROOT/'.local/epd_testlib')]
    import emulate
    emulate.OPENSSL = Path('C:/Actions/ZEPHYR_SDK/1.10/Git/mingw64/bin/openssl.exe')
    contexts = []
    for algo in ('RSA', 'ECDSA'):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            ctx, der = emulate.fixture(path, algo, chain=True)
            contexts.append(ctx)
            if algo == 'RSA':
                # Same chain and identity, independent empty server cache.
                other = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                other.minimum_version = other.maximum_version = ssl.TLSVersion.TLSv1_2
                other.set_ciphers('ECDHE-RSA-AES128-GCM-SHA256')
                other.load_cert_chain(path/'leaf.pem', path/'leaf.tmp')
                contexts.append(other)
        send(sys.stdout.buffer, der)
    return contexts


class Stream:
    def __init__(self, ctx, number):
        self.inp, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.names = []
        ctx.set_servername_callback(lambda obj, name, context: self.names.append(name))
        self.tls = ctx.wrap_bio(self.inp, self.out, server_side=True)
        self.ctx, self.hits = ctx, ctx.session_stats()['hits']
        self.stats = dict(conn=number, up=0, down=0, headers=0, verified=[], handshake='none',
                          notify=False, response_count=0, openssl_hits=0)
        self.partial = bytearray()
        self.remaining = 0

    def consume(self, data, plan, seen):
        ident, length, host, port, keep, case = plan
        st = self.stats
        if not self.remaining:
            self.partial.extend(data)
            if b'\r\n\r\n' not in self.partial:
                assert len(self.partial) <= 4096
                return
            header, data = self.partial.split(b'\r\n\r\n', 1)
            self.partial.clear()
            expected = ('PUT /part/%d HTTP/1.1\r\nHost: %s:%d\r\nContent-Length: %d\r\n'
                        'Connection: %s\r\nContent-Type: application/octet-stream\r\nX-Test: %d'
                        % (ident, host, port, length, 'keep-alive' if keep else 'close', ident))
            assert header == expected.encode() and ident not in seen
            assert self.names == [host]
            seen.add(ident)
            st['headers'] += 1
            self.remaining = length
            self.sha = hashlib.sha256()
            self.ref = bytes((x + ident - 1) & 255 for x in range(48000))*2
        pos = (length-self.remaining) % 48000
        assert len(data) <= self.remaining and data == self.ref[pos:pos+len(data)]
        self.sha.update(data)
        self.remaining -= len(data)
        if self.remaining:
            return
        st['verified'].append([ident, length, self.sha.hexdigest()])
        if case == 'lost':
            return
        body = ('ack-%d' % ident).encode()
        reply = b'HTTP/1.1 201 Created\r\n'
        if case in ('close','close_alert'):
            reply += b'cOnNection: keep-alive, ClOsE\r\nConnection: keep-alive\r\n'
        if case == 'chunk':
            reply += b'Transfer-Encoding: chunked\r\n\r\n%x\r\n'%len(body) + body + b'\r\n0\r\n\r\n'
        elif case in ('eof', 'bare'):
            reply += b'\r\n' + body
        else:
            reply += b'Content-Length: %d\r\n\r\n'%(len(body)+(case == 'short')) + body
        for pos in range(0, len(reply), 11):
            part = reply[pos:pos+11]
            assert self.tls.write(part) == len(part)
        st['response_count'] += 1
        if case == 'extra':
            self.tls.write(b'unexpected')
        if case in ('eof', 'alert', 'short', 'close_alert'):
            self.tls.unwrap()

    def feed(self, packet, plan, seen):
        st = self.stats
        self.inp.write(packet)
        st['up'] += len(packet)
        try:
            if st['handshake'] == 'none':
                self.tls.do_handshake()
                assert self.tls.version() == 'TLSv1.2'
                assert self.tls.cipher()[0] in ('ECDHE-RSA-AES128-GCM-SHA256',
                                                'ECDHE-ECDSA-AES128-GCM-SHA256')
                st['handshake'] = 'resume' if self.tls.session_reused else 'full'
                st['openssl_hits'] = self.ctx.session_stats()['hits'] - self.hits
                assert st['openssl_hits'] == int(self.tls.session_reused)
            while True:
                plain = self.tls.read(16384)
                if not plain:
                    st['notify'] = True
                    break
                self.consume(plain, plan, seen)
        except ssl.SSLWantReadError:
            pass
        except ssl.SSLZeroReturnError:
            st['notify'] = True
        except ssl.SSLError:
            if plan[-1] not in ('wrong_host', 'wrong_ca', 'wrong_cert', 'cert_expired'):
                raise
        out = self.out.read()
        st['down'] += len(out)
        return out


def main():
    assert __debug__
    sys.addaudithook(deny_network)
    contexts = fixtures()
    count, stream, seen = 0, None, set()
    while True:
        packet = read(sys.stdin.buffer)
        if not packet:
            assert stream is None
            return
        if packet.startswith(b'{'):
            cmd = json.loads(packet)
            if 'plan' in cmd:
                plan = cmd['plan']
            if 'open' in cmd:
                assert stream is None
                count += 1
                stream = Stream(contexts[cmd['open']], count)
            if 'reset' in cmd:
                assert stream is None
                seen.clear()
            if 'end' in cmd and stream.stats['notify']:
                # The bridge has already closed. Complete local OpenSSL
                # shutdown so it can retain a normally terminated session.
                stream.tls.unwrap()
                stream.stats['local_shutdown_bytes'] = stream.out.pending
            if 'late' in cmd:
                if cmd['late'] == 'notify':
                    try:
                        stream.tls.unwrap()
                    except ssl.SSLWantReadError:
                        pass
                else:
                    stream.tls.write(b'late')
                out = stream.out.read()
                stream.stats['down'] += len(out)
            else:
                out = json.dumps(stream.stats if stream else {}).encode()
            if 'end' in cmd:
                stream = None
        else:
            assert packet.startswith(b'D')
            out = stream.feed(packet[1:], plan, seen)
        send(sys.stdout.buffer, out)


if __name__ == '__main__':
    main()
