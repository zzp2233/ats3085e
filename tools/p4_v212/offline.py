"""Execute the current L28 ARM ELF through the public PUT callback."""
import binascii
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from peer import deny_network, read, send

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'.local/epd_testlib'), str(ROOT/'tools/p4_v208')]
from emulate import Arm, R, Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP
from elftools.elf.elffile import ELFFile

BASE = 0x20000000
CLIENT, PORT, SPEC, RECORD, ROOT_CA, OUTPUT, RESULT = [BASE + i for i in
    (0x1000, 0x1100, 0x1200, 0x2100, 0x2200, 0x4000, 0x6000)]
TOTAL = 3393986
SPEC_BYTES = (b'PUT\nhttps://offline.invalid:8443/object%2Fpart\n'
              b'Content-Type: application/octet-stream\r\nX-Test: demo\r\n')
REF = bytes(range(256))*188
REF = REF[:48000]*2


def pack(*values):
    return struct.pack('<%dI' % len(values), *values)


class Device(Arm):
    def __init__(self, path, peer):
        self.peer = peer
        self.roots = {name: read(peer.stdout) for name in ('RSA', 'ECDSA')}
        self.u = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        from unicorn.arm_const import UC_CPU_ARM_CORTEX_M33
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
        u.mem_map(0x10000000, 0x200000)
        u.mem_map(0x2ff00000, 0x200000)
        u.mem_map(BASE, 0x10000)
        with path.open('rb') as f:
            elf = ELFFile(f)
            syms = {s.name: s for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
            self.s = {k: v['st_value'] & ~1 for k, v in syms.items()}
            self.sizes = {k: v['st_size'] for k, v in syms.items()}
            for seg in elf.iter_segments():
                if seg['p_type'] == 'PT_LOAD' and seg['p_filesz']:
                    u.mem_write(seg['p_vaddr'], seg.data())
        self.stack = BASE + 0x9000  # caller, not worker
        for i, name in enumerate(('begin', 'exchange', 'finish', 'utc', 'source', 'worker_done')):
            self.s[name] = BASE + 8*i
            u.mem_write(self.s[name], b'\x70\x47')
        for name in ('begin', 'exchange', 'finish', 'utc', 'source', 'worker_done',
                     'z_impl_k_thread_create', 'z_impl_k_thread_join', 'z_impl_k_thread_stack_space_get',
                     'k_thread_create', 'z_impl_k_sleep', 'z_tick_get', 'sys_clock_tick_get',
                     'z_impl_k_uptime_ticks', 'z_impl_k_uptime_get', 'sys_clock_cycle_get_32',
                     'memcpy', 'memmove', 'memcmp', 'memset', 'strlen', 'strcmp', 'strncmp', 'strchr',
                     'z_impl_k_mutex_lock', 'z_impl_k_mutex_unlock', '_sbrk', 'aes_cypher',
                     'se_trng_init', 'se_trng_deinit', 'se_trng_process', 'buffer_alloc_calloc', 'mbedtls_memory_buffer_alloc_init',
                     'send25', 'recv25',
                     'mbedtls_ssl_handshake', 'mbedtls_ssl_write', 'mbedtls_ssl_read',
                     'mbedtls_ssl_close_notify', 'mbedtls_x509_crt_verify_restartable'):
            if name in self.s:
                pc = self.s[name]
                u.hook_add(UC_HOOK_CODE, self.hook, name, begin=pc, end=pc)

    def words_at(self, ptr, n):
        return struct.unpack('<%dI' % n, self.u.mem_read(ptr, 4*n))

    def hook(self, u, pc, size, op):
        a, b, n, d = [u.reg_read(r) for r in R]
        ret = 0
        if op == 'mbedtls_memory_buffer_alloc_init' and self.case == 'oom':
            assert b == 49152
            u.reg_write(R[1], 16384)
            return
        if op == 'send25':
            self.requested = n
            return
        if op == 'recv25':
            self.fragment += n > 360
            return
        if op.startswith('mbedtls_'):
            self.calls.add(op)
            return
        if op == 'buffer_alloc_calloc':
            self.max_req = max(self.max_req, a*b)
            return
        if op == '_sbrk':
            raise AssertionError('unexpected newlib heap growth')
        if op in ('z_impl_k_thread_create', 'k_thread_create'):
            assert d == self.s['put_worker'] | 1 and n == 10240
            self.base, self.sz = b, n
            self.saved = (u.reg_read(UC_ARM_REG_SP), u.reg_read(UC_ARM_REG_LR), a)
            u.mem_write(b, b'\xaa'*n)
            u.reg_write(UC_ARM_REG_SP, b+n-128)
            u.reg_write(UC_ARM_REG_LR, self.s['worker_done'] | 1)
            u.reg_write(UC_ARM_REG_PC, d)
            return
        if op == 'worker_done':
            sp, lr, ret = self.saved
            u.reg_write(UC_ARM_REG_SP, sp)
            u.reg_write(UC_ARM_REG_LR, lr)
        elif op == 'z_impl_k_thread_stack_space_get':
            fill = bytes(u.mem_read(self.base, self.sz))
            self.spare = self.sz - len(fill.lstrip(b'\xaa')) - 4
            assert self.spare >= 1024
            u.mem_write(b, pack(1023 if self.case == 'stack_guard' else self.spare))
        elif op in ('z_impl_k_thread_join', 'se_trng_init', 'se_trng_deinit'):
            pass
        elif op == 'se_trng_process':
            val = bytes(8) if self.case == 'rng' else os.urandom(8)
            u.mem_write(a, val[:4])
            u.mem_write(b, val[4:])
        elif op == 'utc':
            ret = int(time.time()) + {'expired': 259200, 'future': -259200}.get(self.case, 0)
            if self.case == 'no_time':
                ret = 0
        elif op in ('z_impl_k_uptime_ticks', 'z_impl_k_uptime_get', 'sys_clock_tick_get', 'z_tick_get'):
            self.tick += 1
            ret = self.tick
            u.reg_write(R[1], 0)
        elif op == 'z_impl_k_sleep':
            self.waits += 1
            self.tick += 100000 if self.case == 'timeout' else 1
        elif op == 'source':
            b -= self.offset
            assert b == self.source and 0 < d <= 4096 and d <= self.length - b
            if self.case == 'source' and b:
                ret = -1
            else:
                u.mem_write(n, REF[b % 48000:b % 48000+d])
                self.source += d
        elif op == 'begin':
            host = b'changed.invalid' if self.case == 'wrong_host' else b'offline.invalid'
            assert u.mem_read(b, len(host)+1) == host+b'\0' and n == 8443
            assert self.opens == 0
            self.opens += 1
            u.mem_write(d+16, pack(7, 0x9e3779b9 ^ 7, 1, 0, 1, 0, 0, 0))
            if self.case == 'open':
                ret = -1
        elif op == 'exchange':
            ret = self.exchange(b, n, d)
        elif op == 'finish':
            self.finishes += 1
            self.aborted = n
            if self.case == 'guard':
                u.mem_write(self.s['arena'], bytes(4))
            if not n:
                assert b == self.inbound and not self.queue
            if self.case == 'finish':
                ret = -1
        else:
            if op == 'aes_cypher':
                self.bulk += n == 1024
            return super().hook(u, pc, size, op)
        u.reg_write(R[0], ret & 0xffffffff)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def exchange(self, req, slots, ans):
        q = self.words_at(req, 15)
        pair, ver, run, gen, ident, seq, op, ack, off, n, win, remote, ip, port, code = q
        assert (pair, ver, run, gen, ident, seq, win, remote, ip, port, code) == (
            0x6177876c, 209, 7, 0x9e3779b9 ^ 7, 1, self.seq+1, 1, 0, 0, 0, 0)
        self.attempts += 1
        if self.case == 'timeout' or self.attempts % 13 == 1:
            return -11
        if self.case == 'disconnect' and self.source > 4096:
            return -5
        self.seq = seq
        assert self.ack <= ack <= min(self.ack+360, self.ack+len(self.down))
        del self.down[:ack-self.ack]
        self.ack = ack
        if n:
            assert op == 99 and off == self.taken and 0 < n <= self.credit and slots % 64 == 0
            frames = bytes(self.u.mem_read(slots, 5120))
            stream = bytearray()
            for k in range(10):
                frame = frames[k*512:(k+1)*512]
                count = min(n-len(stream), 480)
                assert struct.unpack_from('<4BIIHH', frame) == (
                    0xac, 1, 105, 0, gen, off+len(stream), ident, count)
                assert struct.unpack_from('<IIBBHHH', frame, 496) == (
                    0x46313003, off+1, 10, k, binascii.crc_hqx(frame[496:506], 65535),
                    0, binascii.crc_hqx(frame[:16+count], 65535))
                stream.extend(frame[16:16+count])
                assert not any(frame[16+count:496])
            assert len(stream) == n
            self.short_write += n < self.requested
            self.taken += n
            self.queue.extend(stream)
            assert len(self.queue) <= 4800
        else:
            assert op == 98 and not slots and off == 0
        # The full case holds a real 4800-byte ciphertext FIFO. No delivery
        # while full on ARM. Only POLL can free that window.
        if self.case == 'full':
            count = 0 if n and len(self.queue) == 4800 else (1024 if n else 2048)
        else:
            count = 4800
        if count and self.queue:
            send(self.peer.stdin, self.queue[:count])
            reply = read(self.peer.stdout)
            del self.queue[:count]
            self.down += reply
            self.inbound += len(reply)
        self.credit = 4800-len(self.queue)
        self.stalls += self.credit == 0
        available = min(len(self.down), 4096)
        rxn = min(360, available)
        if self.case in ('short', 'bare', 'cut_tls', 'incomplete') and self.source == self.length and not available:
            done = 1
        else:
            done = 0
        fields = [*q[:7], self.taken, self.taken-(4800-self.credit), 0, self.credit, ack,
                  rxn, 1, done, 1023 if n else 0, 0, 0, 0, 0, 0, 0, 0, remote, available, 0]
        if self.case == 'stale':
            fields[3] ^= 1
        if self.case == 'credit':
            fields[10] += 1
        if self.case == 'bad_ack':
            fields[11] += 1
        if self.case == 'bad_bits':
            fields[15] = 0
        self.u.mem_write(ans, pack(*fields) + bytes(self.down[:rxn]))
        return 0

    def boundaries(self):
        target = BASE+0x6200
        prefix = b'PUT\nhttps://offline.invalid/'
        sized = prefix + b'a'*(3071-len(prefix)) + b'\n'
        spec = prefix + b'path\n'
        invalid = [b'POST\nhttps://offline.invalid/\n', b'PUT\nhttp://offline.invalid/\n',
                   sized+b'X', spec+b'Host: a\r\n', spec+b'x: a\r\nX: b\r\n',
                   spec+b'connection: keep-alive\r\n', spec+b'Transfer-Encoding: chunked\r\n',
                   spec+b'X-Test: ok\n', spec+b'X: ok\r\n\r\n', spec+b'X-Device-Test: z\r\n',
                   spec+b'X: z\r\n folded\r\n', spec+b'X:\x01\r\n']
        for name in (b'a@b', b'127.0.0.1', b'a..b', b'a:-1', b'a:0', b'a:65536',
                     b'-bad', b'bad-', b'a'*64, b'bad#fragment', b'bad\\host', b'bad host'):
            invalid.append(b'PUT\nhttps://'+name+b'/\n')
        for s in [sized, spec, *invalid]:
            self.u.mem_write(SPEC, s+b'\0')
            assert self.call('p4_make_put', target, SPEC, 0xffffffff) == (-1 if s in invalid else 0)
        head = b'HTTP/1.1 200 OK\r\n'
        bad = [b'HTTP/1.1 20 OK\r\n\r\n', b'HTTP/1.0 200 OK\r\n\r\n',
               b'HTTP/1.1 100 Continue\r\n\r\n', b'HTTP/1.1 204 OK\r\nContent-Length: 1\r\n\r\n',
               head+b'Content-Length: 6145\r\n\r\n', head+b'Content-Length: -1\r\n\r\n',
               head+b'Content-Length: 1\r\nContent-Length: 1\r\n\r\nx',
               head+b'Content-Length: 1\r\n\r\nxy', head+b'Content-Encoding: gzip\r\n\r\n',
               head+b'X: a\r\n folded\r\n\r\n', head+b'X: \0\r\n\r\n', head+b'X: 1\n\n',
               head+b'X: '+b'1'*1022+b'\r\n\r\n', head+(b'X: '+b'x'*1000+b'\r\n')*9+b'\r\n']
        chunk = head+b'Transfer-Encoding: chunked\r\n\r\n'
        bad += [chunk+v for v in (b'1801\r\n', b'1;x\r\n', b'0\r\nX: 1\r\n\r\n', b'1\r\nx!\r\n')]
        for v in bad:
            self.u.mem_write(target, pack(OUTPUT, 6144)+bytes(1100))
            self.u.mem_write(BASE+0xb000, v)
            assert self.call('p4_parse_reply', target, BASE+0xb000, len(v)) == -1
        self.u.mem_write(target, pack(OUTPUT, 6144)+bytes(1100))
        v = chunk+b'1\r\nx\r\n0\r\n\r\n'
        for i, c in enumerate(v):
            self.u.mem_write(SPEC, bytes([c]))
            assert self.call('p4_parse_reply', target, SPEC, 1) == int(i == len(v)-1)
        assert self.u.mem_read(OUTPUT, 1) == b'x'
        print('ARM HTTP PASS requests=%d responses=%d including bytewise chunked' %
              (len(invalid)+2, len(bad)+1), flush=True)

    def test(self, case):
        u = self.u
        self.case = self.fail = case
        self.length = TOTAL if case == 'full' else 8193
        self.tick = self.attempts = self.ack = self.taken = self.seq = self.waits = 0
        self.stalls = self.source = self.opens = self.finishes = self.bulk = self.max_req = 0
        self.aborted = self.inbound = 0
        self.calls = set()
        self.offset = 37 if case == 'offset' else 0
        self.short_write = self.fragment = 0
        self.queue = bytearray()
        self.down = bytearray()
        self.credit = 4800
        algo = 'ECDSA' if case == 'ecdsa' else 'RSA'
        send(self.peer.stdin, json.dumps([algo, case, self.length]).encode())
        der = self.roots['ECDSA' if case == 'wrong_ca' else algo]
        u.mem_write(ROOT_CA, der)
        spec = SPEC_BYTES
        if case == 'wrong_host':
            spec = spec.replace(b'offline', b'changed')
        if case == 'header':
            spec += b'cONtent-Length: 1\r\n'
        u.mem_write(SPEC, spec+b'\0')
        u.mem_write(CLIENT, pack(self.s['p4_l25_transport'], PORT, ROOT_CA, len(der),
                                 self.s['utc'] | 1, 0, 180000) + bytes(28))
        u.mem_write(PORT, pack(0, *[self.s[n] | 1 for n in ('begin','exchange','finish')])+bytes(32))
        u.mem_write(RECORD, pack(0, self.s['source'] | 1, self.length+self.offset)+bytes(32))
        part = RECORD
        if case in ('full', 'offset'):
            # ARM p4_work layout for this SDK. Verify both generated outputs,
            # including the original part_read pointer, before using them.
            work = BASE + 0x6200
            u.mem_write(work, bytes(8192))
            u.mem_write(work+6916, pack(SPEC))
            u.mem_write(SPEC, bytes(3073))
            doc = json.dumps(dict(uploadedBytes=self.offset, contiguousUploadedBytes=self.offset,
                pendingParts=[dict(partNumber=2 if self.offset else 1, offset=self.offset, length=self.length,
                                   url='https://offline.invalid:8443/object%2Fpart',
                                   headers={'Content-Type':'application/octet-stream','X-Test':'demo'})])).encode()
            u.mem_write(OUTPUT, doc)
            assert self.call('p4_json_document', OUTPUT, len(doc), RESULT) == 0
            assert self.call('put_spec', work, *self.words_at(RESULT, 2), RECORD) == 0
            assert u.mem_read(SPEC, len(spec)+1) == spec+b'\0'
            part = work+7844
            assert self.words_at(part, 3) == (work, self.s['part_read'] | 1, self.length)
            assert self.call('part_read', work, self.length, OUTPUT, 1) == -1003
        u.mem_write(OUTPUT-1, b'X'*6147)
        u.mem_write(RESULT, b'X'*8)
        rc = self.call('p4_tls_request', CLIENT, SPEC, 0, part, self.length, OUTPUT, 6144, RESULT, RESULT+4)
        send(self.peer.stdin, b'')
        proof = json.loads(read(self.peer.stdout))
        submitted, accepted, flags, peak, headers, spare = self.words_at(CLIENT+28, 6)
        size, status = self.words_at(RESULT, 2)
        assert u.mem_read(OUTPUT-1, 1) == b'X' and u.mem_read(OUTPUT+6145, 1) == b'X'
        assert self.opens == self.finishes
        for symbol in ('job', 'put_stack', 'arena', 'link25', 'blocks', 'counters', 'owned'):
            assert not any(u.mem_read(self.s[symbol], self.sizes[symbol])), symbol
        policy = self.call('request_error', rc & 0xffffffff, status, 1)
        assert policy == (rc if rc else (-1001 if status in (403, 503) else 0))
        summary = dict(case=case, policy=policy, short_write=self.short_write, fragment=self.fragment, rc=rc, status=status, accepted=accepted, submitted=submitted,
                       flags=flags, payload_peak=peak, headers=headers, heap_bound=peak+32*(headers+1) if peak else 0,
                       max_req=self.max_req, stack_spare=spare, wire_up=self.taken, wire_down=self.inbound,
                       exchanges=self.seq, waits=self.waits, zero_credit=self.stalls, bulk=self.bulk,
                       opens=self.opens, abort=self.aborted, **proof)
        print(json.dumps(summary, sort_keys=True), flush=True)
        assert spare >= 1024 or case == 'stack_guard'
        assert rc == CASES[case], case
        if not rc:
            expected = {'empty': (204, b''), 'early': (403, b''), 'deny': (503, b'bad'),
                        'chunked': (200, b'abcde'), 'close': (200, b'ok'),
                        'large': (200, bytes(range(256))*24)}.get(case, (201, b'ok'))
            assert flags == 0 and proof['handshake'] and proof['checked'] and proof['sni'] and proof['sent']
            assert self.opens == 1 and not self.aborted and self.waits
            assert status == expected[0] and accepted == (200 <= status < 300)
            assert size == len(expected[1]) and u.mem_read(OUTPUT, size+1) == expected[1]+b'\0'
            assert self.source == submitted == proof['decrypted'] == (0 if case == 'early' else self.length)
            assert {'mbedtls_ssl_handshake', 'mbedtls_ssl_read', 'mbedtls_ssl_write',
                    'mbedtls_ssl_close_notify', 'mbedtls_x509_crt_verify_restartable'} <= self.calls
            if case == 'full':
                assert self.short_write and self.fragment and self.stalls and self.bulk >= 3312 and proof['closed']
                assert proof['digest'] == '51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869'
        else:
            assert not size and not status and not accepted and not any(u.mem_read(OUTPUT, 6145))
            if case in ('expired', 'future', 'wrong_host', 'wrong_ca'):
                assert not self.source and not proof['checked'] and flags not in (0, 0xffffffff)
            if case in ('disconnect', 'source'):
                assert submitted == 4096 and self.aborted
            if case == 'timeout':
                assert self.waits and self.aborted


CASES = dict(good=0, full=0, offset=0, ecdsa=0, chunked=0, large=0, empty=0, close=0, early=0, deny=0,
             early2xx=-1004, header=-1004, wrong_host=-1005, wrong_ca=-1005, expired=-1005,
             future=-1005, no_time=-1005, rng=-1007, dma=-1007, oom=-1007, guard=-1007, timeout=-1006, disconnect=-1002,
             source=-1003, open=-1002, finish=-1002, short=-1002, incomplete=-1002,
             cut_tls=-1002, bare=-1002, tag=-1002, conflict=-1004, overflow=-1004, record16k=-1004,
             stale=-1002, credit=-1002, bad_bits=-1002, bad_ack=-1002, stack_guard=-1007, recovery=0)


def main():
    if not __debug__:
        raise SystemExit('assertions required')
    sys.addaudithook(deny_network)
    path = Path(sys.argv[1])/'zephyr/zephyr.elf'
    print('ELF SHA256', hashlib.sha256(path.read_bytes()).hexdigest(), flush=True)
    cases = sys.argv[2:] or list(CASES)
    with subprocess.Popen([sys.executable, '-B', Path(__file__).with_name('peer.py')],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        try:
            device = Device(path, peer)
            device.boundaries()
            for case in cases:
                device.test(case)
            send(peer.stdin, b'')
            assert peer.wait(timeout=10) == 0
        finally:
            if peer.poll() is None:
                peer.kill()
    print('PASS', len(cases), 'ARM PUT cases, separate MemoryBIO peer, sockets disabled')


if __name__ == '__main__':
    main()

