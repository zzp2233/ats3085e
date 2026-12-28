"""L29 dual ARM PUT replay. No physical I/O. All stream data uses pipes."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v212'))
from dual import Dual, ARCHIVE, DIGEST, digest, IO, STREAM, LINK
from offline import (BASE, CLIENT, PORT, SPEC, RECORD, ROOT_CA, OUTPUT, RESULT,
                     TOTAL, pack, R, UC_ARM_REG_LR, UC_ARM_REG_PC)
from peer import read, send, deny_network

SESSION = CLIENT+128
DEFAULT = ARCHIVE.parent/'V2.0.13/arm/zephyr/zephyr.elf'
UMA = ARCHIVE/'uma/app.elf'


def report(**data):
    print(json.dumps(data, sort_keys=True), flush=True)


def returned(u, value):
    u.reg_write(R[0], value & 0xffffffff)
    u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))


class Series(Dual):
    def command(self, **kwargs):
        send(self.peer.stdin, json.dumps(kwargs).encode())
        data = read(self.peer.stdout)
        return data if 'late' in kwargs else json.loads(data)

    def reset(self, mode):
        assert not self.command(reset=True)
        self.mode = mode
        self.tick = 0
        self.utc_base = self.origin
        self.number = self.server = self.opens = self.finishes = 0
        self.ident = self.policy = self.credentials = 1
        self.port = 8443
        self.trust = 'RSA'
        self.next_offset = 0
        self.record_size = 0
        self.active = False
        self.streams = []
        self.u.mem_write(PORT, pack(0, *[self.s[n] | 1 for n in ('begin','exchange','finish')])+bytes(32))

    def callback(self, v, pc, size, name):
        if name == 'tx':
            p, n = [v.reg_read(r) for r in R[1:3]]
            if self.case == 'disconnect' and self.source > 4096:
                return returned(v, -7)
            if self.case == 'full' and 18 <= self.attempts <= 41:
                return returned(v, -1)
            count = min(n, 1337)
            send(self.peer.stdin, b'D'+bytes(v.mem_read(p, count)))
            reply = read(self.peer.stdout)
            self.down.extend(reply)
            self.inbound += len(reply)
            self.sent += count
            return returned(v, count)
        if name == 'rx' and self.case == 'peer_eof' and self.finishes == 0:
            return returned(v, 0)
        if name == 'rx' and self.case == 'bare' and self.source == self.length and self.sent == self.taken and not self.down:
            return returned(v, 0)
        return super().callback(v, pc, size, name)

    def hook(self, u, pc, size, op):
        a, b, n, d = [u.reg_read(r) for r in R]
        if op == 'utc':
            shift = {'rollback': -3, 'jump': 20}.get(self.case, 0)
            return returned(u, 0 if self.case == 'unsynced' else self.utc_base+self.tick//1000+shift)
        if op == 'source':
            b -= self.offset
            assert b == self.source and 0 < d <= 4096 and b+d <= self.length
            u.mem_write(n, self.ref[b % 48000:b % 48000+d])
            self.source += d
            return returned(u, 0)
        if op == 'z_impl_k_sleep' and self.case in ('lost', 'stall') and self.source == self.length:
            # Advance a simulated clock only, without changing the peer.
            self.tick += 4000
        if op == 'begin':
            if self.case == 'slow_open':
                self.tick += 3000
            assert not self.active and u.mem_read(b, len(self.host)+1) == self.host.encode()+b'\0'
            assert n == self.port and d == PORT
            self.active = True
            self.attempts = self.seq = self.taken = self.inbound = 0
            self.replays = self.closes = self.sent = 0
            self.down = bytearray()
            self.epoch += 1
            self.opens += 1
            run = 2*self.epoch+1
            self.win = 2
            assert not self.invoke('s212_open', STREAM, IO)
            assert not self.invoke('s212_bind', LINK, STREAM, run, 1, self.win, 0)
            u.mem_write(PORT+16, pack(run, 0x9e3779b9 ^ run, 1, 0, self.win, 0, 0, 0))
            self.command(open=self.server)
            return returned(u, 0)
        if op == 'finish':
            assert self.active
            self.active = False
            self.finishes += 1
            assert not self.invoke('s212_finish', LINK, b, n)
            import struct
            gen, taken, sent, got, confirmed, credit, active = struct.unpack('<7I', self.v.mem_read(STREAM, 28))
            assert self.closes == 1 and not active and gen == self.epoch
            assert not any(self.v.mem_read(STREAM+76, 9600+4096))
            assert not any(self.v.mem_read(LINK, 548))
            st = self.command(end=True)
            assert st['up'] == self.sent == sent and st['down'] == self.inbound
            if not n:
                assert sent == taken == self.taken and confirmed == got == b == self.inbound
                assert st['notify'] and not self.down
            st.update(aborted=n, ack=confirmed, taken=taken, exchanges=self.seq, replays=self.replays)
            self.streams.append(st)
            report(stream=st)
            return returned(u, 0)
        return super().hook(u, pc, size, op)

    def exchange(self, req, slots, ans):
        if self.case == 'stall' and self.source == self.length:
            return -11
        rc = super().exchange(req, slots, ans)
        if not rc and self.case == 'stale':
            self.u.mem_write(ans+12, pack(0))
        return rc

    def wiped(self, retained):
        symbols = ['job','put_stack','blocks','counters','owned']
        if not self.active:
            symbols.append('link25')
        if not retained:
            symbols += ['batch','arena']
        for name in symbols:
            assert not any(self.u.mem_read(self.s[name], self.sizes[name])), name

    def release(self):
        assert self.call('p4_tls_release', CLIENT) == 0
        assert self.call('p4_tls_release', CLIENT) == 0
        self.wiped(False)
        assert not self.active and self.opens == self.finishes == len(self.streams)

    def put(self, case='ok', length=8193, path=None, error=0, offered=None):
        self.case = self.fail = case
        self.number += 1
        i = self.number
        self.length = length
        self.ref = bytes((j+i-1) & 255 for j in range(48000))*2
        self.source = self.bulk = self.fragment = self.max_req = self.waits = 0
        self.short_write = self.stalls = 0
        self.calls = set()
        self.host = 'changed.invalid' if case == 'wrong_host' else 'offline.invalid'
        if case in ('late', 'notify'):
            late = self.command(late=case)
            self.inbound += len(late)
            self.down.extend(late)
        self.command(plan=[i, length, self.host, self.port, self.mode == 2, case])
        der = self.roots['ECDSA' if case == 'wrong_ca' else self.trust]
        u = self.u
        u.mem_write(ROOT_CA, der)
        spec = ('PUT\nhttps://%s:%d/part/%d\nContent-Type: application/octet-stream\r\nX-Test: %d\r\n'
                % (self.host, self.port, i, i)).encode()
        u.mem_write(SPEC, spec+b'\0')
        u.mem_write(CLIENT, pack(self.s['p4_l25_transport'], PORT, ROOT_CA, len(der),
                                 self.s['utc'] | 1, 0, 180000) + bytes(24) + pack(SESSION if self.mode else 0))
        u.mem_write(SESSION, pack(self.mode, self.ident, self.credentials, self.policy)+bytes(16))
        # Exercise real put_spec and part_read for every request. Only the
        # immutable recording source and the init result are synthetic.
        work = BASE+0x6200
        self.offset = self.next_offset
        self.next_offset += length
        u.mem_write(RECORD, pack(0, self.s['source'] | 1, self.record_size or self.next_offset)+bytes(32))
        u.mem_write(work, bytes(8192))
        u.mem_write(work+6916, pack(SPEC))
        u.mem_write(SPEC, bytes(3073))
        doc = json.dumps(dict(uploadedBytes=self.offset, contiguousUploadedBytes=self.offset,
            pendingParts=[dict(partNumber=i, offset=self.offset, length=length,
                               url='https://%s:%d/part/%d'%(self.host, self.port, i),
                               headers={'Content-Type':'application/octet-stream','X-Test':str(i)})])).encode()
        u.mem_write(OUTPUT, doc)
        assert self.call('p4_json_document', OUTPUT, len(doc), RESULT) == 0
        assert self.call('put_spec', work, *self.words_at(RESULT, 2), RECORD) == 0
        assert u.mem_read(SPEC, len(spec)+1) == spec+b'\0'
        part = work+7844
        assert self.words_at(part, 3) == (work, self.s['part_read'] | 1, length)
        assert self.call('part_read', work, length, OUTPUT, 1) == -1003
        u.mem_write(OUTPUT-1, b'X'*6147)
        u.mem_write(RESULT, b'X'*8)
        prev = self.opens
        rc = self.call('p4_tls_request', CLIENT, SPEC, 0, part, length, OUTPUT, 6144, RESULT, RESULT+4)
        submitted, accepted, flags, peak, headers, spare = self.words_at(CLIENT+28, 6)
        size, status = self.words_at(RESULT, 2)
        route, attempt, live, cached = self.words_at(SESSION+16, 4)
        st = self.command() if self.active else (self.streams[-1] if self.streams else {})
        retained = blocks = 0
        if live or cached:
            self.call('mbedtls_memory_buffer_alloc_cur_get', RESULT+8, RESULT+12)
            retained, blocks = self.words_at(RESULT+8, 2)
            assert 0 < retained <= peak
        report(case=case, mode=self.mode, request=i, rc=rc, path=route, offer=attempt,
               offset=self.offset, retained=retained, blocks=blocks,
               live=live, cached=cached, submitted=submitted, status=status, flags=flags, received=size,
               accepted=accepted, peak=peak, bound=peak+32*(headers+1) if peak else 0,
               stack_spare=spare, max_req=self.max_req, short=self.short_write, zero=self.stalls,
               waits=self.waits, peer_conn=st.get('conn'), peer_up=st.get('up'), peer_down=st.get('down'))
        assert self.opens-prev <= 1 and bool(live) == self.active and not (live and cached)
        assert u.mem_read(OUTPUT-1, 1) == b'X' and u.mem_read(OUTPUT+6145, 1) == b'X'
        assert (spare >= 1024 or case == 'stack_guard') and peak+32*(headers+1) <= 49152
        self.wiped(live or cached)
        assert rc == error, (case, rc, error)
        if offered is not None:
            assert attempt == offered
        if error:
            if case in ('disconnect','lost','stall','short','extra','late','bare','stale','rollback','jump','unsynced'):
                assert self.opens == prev
            assert not any((size,status,accepted,live,cached)) and not any(u.mem_read(OUTPUT,6145))
            assert self.call('request_error', rc & 0xffffffff, status, 1) == rc
            if error == -1005 or case in ('stale','late'):
                assert not submitted and not self.source
            if case in ('wrong_cert','wrong_ca','wrong_host','cert_expired'):
                assert flags not in (0, 0xffffffff) and not st['headers']
            if case == 'lost':
                assert submitted == length and st['verified'][-1][:2] == [i,length]
                assert st['response_count'] == len(st['verified'])-1
            if case == 'disconnect':
                assert submitted == 4096
            return
        assert accepted and status == 201 and submitted == self.source == length and flags == 0
        body = ('ack-%d'%i).encode()
        assert size == len(body) and u.mem_read(OUTPUT,size+1) == body+b'\0'
        assert st['verified'][-1][:2] == [i,length] and st['response_count'] == len(st['verified'])
        if path is not None:
            assert route == path
        if route == 3:
            assert self.opens == prev and 'mbedtls_ssl_handshake' not in self.calls
        else:
            assert self.opens == prev+1 and 'mbedtls_ssl_handshake' in self.calls
            assert st['handshake'] == ('resume' if route == 2 else 'full')
            assert ('mbedtls_x509_crt_verify_restartable' in self.calls) == (route != 2)
        if length == TOTAL:
            assert self.short_write and self.stalls and self.bulk >= 3312
            assert st['verified'][-1][2] == '51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869'
        return st['verified'][-1]


def compare(d, small=False):
    expected = None
    for mode in range(3):
        d.reset(mode)
        d.record_size = (8193 if small else TOTAL)+8193+16384+4133
        rows = [d.put('full', 8193 if small else TOTAL, int(mode > 0), offered=0)]
        for j, size in enumerate((8193, 16384, 4133)):
            rows.append(d.put('chunk' if j == 1 else 'ok', size, (0,2,3)[mode], offered=int(mode == 1)))
        d.release()
        if expected is None:
            expected = rows
        assert rows == expected
        streams = d.streams
        assert [s['headers'] for s in streams] == ([4] if mode == 2 else [1]*4)
        assert all(s['notify'] and not s['aborted'] for s in streams)
        assert [item for s in streams for item in s['verified']] == expected
        report(compare=mode, connections=len(streams), full=sum(s['handshake']=='full' for s in streams),
               resumed=sum(s['openssl_hits'] for s in streams), puts=[s['headers'] for s in streams],
               up=sum(s['up'] for s in streams), down=sum(s['down'] for s in streams))


def faults(d):
    d.reset(1)
    d.put()
    d.server = 1
    d.put('miss', path=1, offered=1)
    d.put('hit', path=2, offered=1)
    d.server = 2
    d.put('wrong_cert', error=-1005, offered=1)
    d.trust = 'ECDSA'
    d.put('recovery', path=1, offered=0)
    d.put('ecdsa', path=2, offered=1)
    d.release()

    d.reset(2)
    d.put('close')
    assert not d.active
    d.put('alert', path=2)
    assert not d.active
    d.put('eof', path=2)
    assert not d.active
    d.put('close_alert', path=2)
    assert not d.active
    d.put('after_eof', path=2)
    d.put('notify', path=2, offered=1)
    d.tick += 10500
    d.put('idle', path=2)
    d.tick += 110000
    d.put('ttl', path=1, offered=0)
    for attr in ('port','ident','credentials','policy'):
        setattr(d, attr, getattr(d, attr)+1)
        d.put(attr, path=1, offered=0)
    d.put('wrong_host', error=-1005, offered=0)
    d.release()

    for case, error in [('disconnect',-1002), ('lost',-1006), ('stall',-1006),
                        ('short',-1004), ('extra',-1004), ('late',-1004),
                        ('bare',-1002), ('stale',-1002), ('rollback',-1005),
                        ('jump',-1005), ('unsynced',-1005), ('wrong_ca',-1005),
                        ('stack_guard',-1007)]:
        d.reset(2)
        d.put()
        d.put(case, error=error, offered=0)
        d.put('recovery', path=1, offered=0)
        d.release()

    d.reset(2)
    d.put()
    d.put('peer_eof', offered=1)
    d.release()

    d.reset(1)
    d.put()
    d.tick += 118000
    d.put('slow_open', path=1, offered=0)
    d.release()

    d.reset(1)
    d.put()
    d.credentials += 1
    d.put('saved_credentials', path=1, offered=0)
    d.put('wrong_ca', error=-1005, offered=0)
    d.release()

    d.reset(1)
    d.utc_base += 86340
    d.put()
    d.tick += 90000
    d.put('cert_expired', error=-1005, offered=0)
    d.release()
    d.reset(1)
    d.put()
    d.tick += 121000
    d.put('ttl_saved', path=1, offered=0)
    d.release()
    print('PASS session fallback, expiry, separation, ambiguity and resource release', flush=True)


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    sys.addaudithook(deny_network)
    parser = argparse.ArgumentParser()
    parser.add_argument('elf', type=Path, nargs='?', default=DEFAULT)
    parser.add_argument('--test', choices=['compare','smoke','faults','repeat','all'], default='all')
    parser.add_argument('--cycles', type=int, default=1)
    args = parser.parse_args()
    assert digest(UMA) == DIGEST and args.cycles > 0
    report(ats=digest(args.elf), uma=DIGEST, test=args.test, cycles=args.cycles)
    with subprocess.Popen([sys.executable,'-B',Path(__file__).with_name('endpoint.py')],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        try:
            d = Series(args.elf, peer, UMA)
            d.origin = int(time.time())
            if args.test in ('compare','smoke','all'):
                compare(d, args.test == 'smoke')
            if args.test in ('faults','all'):
                faults(d)
            if args.test == 'repeat':
                for i in range(args.cycles):
                    compare(d, True)
                    report(cycle=i+1)
            send(peer.stdin, b'')
            assert peer.wait(timeout=10) == 0
        finally:
            if peer.poll() is None:
                peer.kill()
    assert digest(UMA) == DIGEST
    print('PASS', args.test, 'dual ARM offline. Board and TCP NOT_RUN.')


if __name__ == '__main__':
    main()
