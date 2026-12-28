"""Independent OpenSSL endpoint. Standard pipes carry ciphertext, never sockets."""
import hashlib
import json
from pathlib import Path
import ssl
import struct
import sys
import tempfile


def deny_network(event, args):
    if event.startswith('socket.'):
        raise RuntimeError('sockets disabled')


def read(pipe):
    size, = struct.unpack('<I', pipe.read(4))
    assert size <= 65536
    buf = pipe.read(size)
    assert len(buf) == size
    return buf


def send(pipe, data):
    pipe.write(struct.pack('<I', len(data)) + data)
    pipe.flush()


def response(case):
    ok = b'HTTP/1.1 200 OK\r\n'
    return {
        'chunked': ok + b'Transfer-Encoding: Chunked\r\n\r\n2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n',
        'short': ok + b'Content-Length: 3\r\n\r\nok',
        'incomplete': ok + b'Transfer-Encoding: chunked\r\n\r\n2\r\nab\r\n',
        'conflict': ok + b'Content-Length: 0\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n',
        'overflow': ok + b'Content-Length: 4294967296\r\n\r\n',
        'large': ok + b'Content-Length: 6144\r\n\r\n' + bytes(range(256))*24,
        'record16k': ok + b'X: ' + b'1'*(16384-len(ok)-7) + b'\r\n\r\n',
        'close': ok + b'\r\nok',
        'bare': ok + b'\r\nok',
        'early': b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n',
        'early2xx': ok + b'Content-Length: 0\r\n\r\n',
        'deny': b'HTTP/1.1 503 Busy\r\nContent-Length: 3\r\n\r\nbad',
        'empty': b'HTTP/1.1 204 No Content\r\n\r\n'
    }.get(case, b'HTTP/1.1 201 Created\r\nContent-Length: 2\r\n\r\nok')


def serve(ctx, case, length):
    inp, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    sni = []
    ctx.set_servername_callback(lambda obj, name, ctx: sni.append(name))
    peer = ctx.wrap_bio(inp, out, server_side=True)
    stream = bytearray()
    sha = hashlib.sha256()
    checked = handshake = sent = closed = False
    count = 0
    ref = bytes(i & 255 for i in range(48000))
    while True:
        packet = read(sys.stdin.buffer)
        if not packet:
            data = dict(decrypted=count, digest=sha.hexdigest(), checked=checked, sent=sent,
                        handshake=handshake, closed=closed, sni=sni == ['offline.invalid'])
            send(sys.stdout.buffer, json.dumps(data).encode())
            return
        inp.write(packet)
        try:
            if not handshake:
                peer.do_handshake()
                assert peer.version() == 'TLSv1.2' and not peer.session_reused
                assert peer.cipher()[0] in ('ECDHE-RSA-AES128-GCM-SHA256', 'ECDHE-ECDSA-AES128-GCM-SHA256')
                handshake = True
            while True:
                plain = peer.read(16384)
                if not plain:
                    closed = True
                    break
                if not checked:
                    stream.extend(plain)
                    if b'\r\n\r\n' not in stream:
                        assert len(stream) <= 4096
                        continue
                    header, plain = stream.split(b'\r\n\r\n', 1)
                    assert header == (b'PUT /object%%2Fpart HTTP/1.1\r\nHost: offline.invalid:8443\r\n'
                                      b'Content-Length: %d\r\nConnection: close\r\n'
                                      b'Content-Type: application/octet-stream\r\nX-Test: demo' % length)
                    checked = True
                assert not sent and count + len(plain) <= length
                start = count % len(ref)
                assert plain == (ref + ref)[start:start+len(plain)]
                count += len(plain)
                sha.update(plain)
                if count == length or case in ('early', 'early2xx'):
                    reply = response(case)
                    for i in range(0, len(reply), 7 if case == 'chunked' else 16384):
                        part = reply[i:i+(7 if case == 'chunked' else 16384)]
                        assert peer.write(part) == len(part)
                    sent = True
                    if case == 'close':
                        peer.unwrap()
        except ssl.SSLWantReadError:
            pass
        except ssl.SSLZeroReturnError:
            assert case == 'close'
            closed = True
        except ssl.SSLError:
            if case not in ('wrong_ca', 'wrong_host', 'expired', 'future', 'tag', 'dma'):
                raise
        packet = out.read()
        if sent and packet and case == 'tag':
            packet = packet[:-1] + bytes([packet[-1] ^ 1])
        if sent and packet and case == 'cut_tls':
            packet = packet[:-3]
        send(sys.stdout.buffer, packet)


def main():
    sys.addaudithook(deny_network)
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root/'tools/p4_v206'), str(root/'.local/epd_testlib')]
    # Only the ephemeral certificate factory is used. Never run the old harness.
    import emulate
    emulate.OPENSSL = Path("C:/Actions/ZEPHYR_SDK/1.10/Git/mingw64/bin/openssl.exe")
    contexts = {}
    for algorithm in ('RSA', 'ECDSA'):
        with tempfile.TemporaryDirectory() as tmp:
            ctx, der = emulate.fixture(Path(tmp), algorithm, chain=True)
        contexts[algorithm] = ctx
        send(sys.stdout.buffer, der)
    while True:
        packet = read(sys.stdin.buffer)
        if not packet:
            break
        algo, case, length = json.loads(packet)
        serve(contexts[algo], case, length)


if __name__ == '__main__':
    main()
