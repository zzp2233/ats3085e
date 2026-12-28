"""V2.0.16 dual ARM. Only RAM, pipes and ephemeral offline certificates."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
OLD = HERE.parent/'p4_v212'
sys.dont_write_bytecode = True
sys.path[:0] = [str(OLD), str(UMA/'tools/p4_v216')]
from peer import deny_network, read, send
sys.addaudithook(deny_network)
import offline as ats
import model216 as m

HOST, BUF, OTHER = ats.BASE+0xd000, ats.BASE+0x2000, ats.PORT+64
digest = lambda data: hashlib.sha256(data).hexdigest()


def inputs(elf):
    for path in (elf, m.ELF, HERE/'wire.h', Path(m.__file__), OLD/'peer.py', OLD/'offline.py'):
        print('SHA256', digest(path.read_bytes()), path, flush=True)
    for name in ('p4_v209/wire.h', 'p4_v216/wire.h'):
        assert (HERE.parent/name).read_bytes() == (UMA/'tools'/name).read_bytes()
    manifest = m.ELF.parents[1]/'inputs.sha256'
    verified = set()
    for line in manifest.read_text('utf8').splitlines():
        h, name = line.split('  ')
        assert digest((UMA/name).read_bytes()) == h, name
        verified.add(name)
    assert {'tools/p4_v216/owner216.c', 'tools/p4_v216/wire.h'} <= verified
    print('SHA256', digest(manifest.read_bytes()), manifest, flush=True)
    for name in ('port.c', 'port.h', 'wire.h'):
        assert (HERE/name).stat().st_mtime <= elf.stat().st_mtime
    print('matched both wire headers and UMA build inputs')


class ObservedBoard(m.Board):
    """Count SDK entry even if socket() fails to return a descriptor."""
    socket_calls = 0
    close_failures = 0

    def hook(self, cpu, addr, size, name):
        if name == 'socket':
            self.socket_calls += 1
        super().hook(cpu, addr, size, name)
        if name == 'closesocket' and cpu.reg_read(m.v7.R):
            self.close_failures += 1


class Pair(ats.Device):
    def __init__(self, path, peer):
        super().__init__(path, peer)
        self.board = ObservedBoard(approve=False)
        self.previous = 0
        self.u.mem_write(HOST, b'offline.invalid\0')
        for name, addr in zip('open216 send216 recv216 pending216 close216 probe216'.split(),
                              self.words('p4_v216_transport', 6)):
            assert self.s[name] | 1 == addr
            if name in ('open216', 'close216'):
                self.u.hook_add(ats.UC_HOOK_CODE, self.hook, name, begin=addr-1, end=addr-1)

    def prepare(self, case, raw=False, source=b'', window=2):
        self.raw = raw
        self.case = self.fail = case
        self.win = window
        self.source = self.tick = self.attempts = self.waits = self.opens = self.finishes = 0
        self.stalls = self.fragment = self.short_write = self.seq = self.taken = self.inbound = 0
        self.aborted = self.rx_peak = self.tx_peak = self.replays = 0
        self.counts = Counter()
        self.sent_bytes = bytearray()
        self.cancel = False
        b = self.board
        assert not b.live
        b.reset(source)
        b.fault = case if case in ('connect', 'so_error', 'oom', 'setup', 'recv', 'send') else ''
        b.waits = 200 if case == 'open_timeout' else 2
        self.initial = b.sockets
        self.bind(ats.PORT)

    def bind(self, addr, enabled=1):
        self.u.mem_write(addr, ats.pack(enabled, self.win, self.s['exchange'] | 1,
                                       self.s['finish'] | 1, 0, 0, 0))

    def call(self, name, *args):
        if name == 'p4_tls_request':
            # Override the V212 fixture's stub port before entering real ARM code.
            self.bind(ats.PORT)
            self.u.mem_write(ats.CLIENT, ats.pack(self.s['p4_v216_transport'], ats.PORT))
        return super().call(name, *args)

    def hook(self, u, pc, size, op):
        if op == 'open216':
            self.opens += 1
            return
        if op == 'close216':
            self.finishes += 1
            self.aborted = u.reg_read(ats.R[1])
            return
        if op == 'exchange':
            req, slots, ans = [u.reg_read(r) for r in ats.R[:3]]
            rc = self.transfer(req, slots, ans)
        elif op == 'finish':  # cancellation predicate in the local channel
            rc = int(self.cancel)
        else:
            return super().hook(u, pc, size, op)
        u.reg_write(ats.R[0], rc & 0xffffffff)
        u.reg_write(ats.UC_ARM_REG_PC, u.reg_read(ats.UC_ARM_REG_LR))

    def transfer(self, req, slots, ans):
        b = self.board
        q = bytes(self.u.mem_read(req, 60))
        _, _, run, gen, ident, seq, op, ack, off, n, win, remote, ip, port, code = struct.unpack('<15I', q)
        assert not (remote or ip or port) and win == self.win and ident == 1
        assert q == m.request(run, op, seq, ack, off, n, win)
        assert bool(slots) == (op == m.ARM)
        self.counts[op] += 1
        if op == m.CAP:
            assert run > self.previous and not seq and not ack
            self.previous = run
        assert run == self.previous
        if op == m.OPEN:
            assert seq == 1
            self.seq = 1
        data = None
        if op in (m.ARM, m.POLL):
            assert seq == self.seq+1
            self.seq = seq
            if self.case == 'full':
                b.pause = 18 <= seq <= 43
            if self.case == 'disconnect' and self.source > 4096:
                b.fault = 'send'
            if slots:
                assert off == self.taken and slots % 64 == 0
                data = bytes(self.u.mem_read(slots, 5120))
                self.short_write += n < self.requested
                self.sent_bytes.extend(b''.join(data[i+16:i+496] for i in range(0,5120,512))[:n])
                self.taken += n
                if self.case == 'bad_slot':
                    data = data[:16]+bytes([data[16]^1])+data[17:]
        elif op == m.FETCH:
            assert self.seq == seq and not ack
        elif op == m.CLOSE:
            assert seq == self.seq+1 and ack == b.pos
        before = len(b.sink)
        if self.case == 'lost' and op == m.ARM and self.source:
            b.rand.seed(0)  # first body submission must include a positive SDK send
        rc, reply = b.exchange(q, data)
        if not self.raw and len(b.sink) > before:
            send(self.peer.stdin, b.sink[before:])
            b.source += read(self.peer.stdout)
        self.inbound = len(b.source)
        if rc:
            return rc
        fields = m.words(reply)
        if op in (m.ARM, m.POLL):
            assert fields[7] == self.taken and fields[8] == len(b.sink)
            assert fields[11] == ack
            assert reply[104:104+fields[12]] == b.source[ack:ack+fields[12]]
            assert not any(reply[104+fields[12]:])
            self.stalls += not fields[10]
            self.tx_peak = max(self.tx_peak, fields[7]-fields[8])
            self.rx_peak = max(self.rx_peak, fields[24])
            if seq % 53 == 2:
                counts = b.tx, b.rx, b.pos
                assert b.exchange(q, data) == (0, reply)
                assert counts == (b.tx, b.rx, b.pos)
                self.replays += 1
        # Corrupt only at the emulated link boundary. A negative reply after
        # submission must not become a second ARM, even if numerically -EAGAIN.
        if self.case == 'lost' and op == m.ARM and self.source:
            assert len(b.sink) > before and b.status().taken == self.taken
            self.lost_seq = seq
            return -11
        if self.case == 'lost_close' and op == m.CLOSE:
            return -11
        if self.case == 'lost_cancel' and op == m.CANCEL and self.counts[op] == 1:
            return -11
        index = None
        if op == m.CAP and self.case == 'wrong_cap':
            index = 9
        if op == m.OPEN and fields[13] and self.case == 'wrong_window':
            index = 10
        if op == m.FETCH and self.case == 'bad_fetch':
            index = 3
        if op in (m.ARM, m.POLL, m.FETCH):
            index = {'bad_ack': 11, 'stale': 3, 'credit': 10, 'bad_bits': 15}.get(self.case, index)
        if index is not None:
            reply = bytearray(reply)
            reply[index*4] ^= 1
        self.u.mem_write(ans, bytes(reply))
        return 0

    def check_end(self, reconcile, success=False, confirmed=True):
        b = self.board
        run, pending, released = self.words_at(ats.PORT+16, 3)
        assert run == self.previous and pending == reconcile and released == confirmed
        assert b.sockets-self.initial <= 1 and b.sockets == b.closes
        assert b.close_failures == int(not confirmed)
        assert not b.live and b.allocs == b.frees
        for sym in ('bridge', 'claimed', 'link25'):
            assert not any(self.u.mem_read(self.s[sym], self.sizes[sym])), sym
        if success:
            assert self.sent_bytes == b.sink and b.pos == len(b.source)
            assert self.counts[m.CLOSE] == 1 and not self.counts[m.CANCEL]
            assert self.counts[m.FETCH] == self.counts[m.ARM]+self.counts[m.POLL]
        print('PAIR', json.dumps(dict(case=self.case, run=run, reconcile=pending, released=released,
            tx_peak=self.tx_peak, rx_peak=self.rx_peak, heap=b.peak, live=b.live, sockets=b.sockets-self.initial,
            sdk_tx=b.tx, sdk_rx=b.rx, short=b.shorts, again=b.again, replays=self.replays,
            ops=self.counts, up=len(b.sink), down=b.pos, up_sha=digest(b.sink),
            down_sha=digest(b.source[:b.pos]))), flush=True)

    def tls(self, case):
        self.prepare(case, window=2 if case in ('full', 'large') else 1)
        ats.CASES.update(lost=-1002, lost_close=-1002)
        self.test(case)
        success = not ats.CASES[case]
        self.check_end(True, success)
        if case == 'lost':
            assert self.words_at(ats.CLIENT+28, 1) == (0,) and self.aborted and self.counts[m.CANCEL] == 1
            assert self.seq == self.lost_seq
        if case == 'lost_close':
            assert self.counts[m.CLOSE] == self.counts[m.CANCEL] == 1
        if case == 'full':
            assert self.tx_peak == 9600 and self.replays and self.board.shorts

    def io(self, name, *args, channel=ats.PORT):
        # Many short calls. Bound ARM instructions without a timer thread per read.
        u = self.u
        sp, stop = self.stack+8192-32, 0x101f0000
        u.reg_write(ats.UC_ARM_REG_SP, sp)
        u.reg_write(ats.UC_ARM_REG_LR, stop | 1)
        for r, v in zip(ats.R, (channel, *args)):
            u.reg_write(r, v)
        u.emu_start(self.s[name+'216'] | 1, stop, count=2000000)
        assert u.reg_read(ats.UC_ARM_REG_PC) == stop and u.reg_read(ats.UC_ARM_REG_SP) == sp
        return struct.unpack('<i', ats.pack(u.reg_read(ats.R[0])))[0]

    def raw_cases(self):
        b = self.board
        self.prepare('disabled', True)
        self.bind(ats.PORT, 0)
        assert self.io('open', HOST, 8443) < 0 and not self.counts
        self.bind(ats.PORT)
        assert self.io('open', HOST+1, 8443) < 0 and self.io('open', HOST, 443) < 0 and not self.counts
        print('PASS disabled and rejected host/port, zero exchanges')
        neg = ('no_target', 'wrong_cap', 'connect', 'so_error', 'oom', 'setup', 'open_timeout', 'wrong_window')
        for case in neg:
            self.prepare(case, True)
            assert self.io('open', HOST, 8443) < 0
            assert self.io('send', BUF, 1) < 0 and not self.counts[m.ARM]
            assert self.io('close', 1) == 0
            self.check_end(False)
            if case in ('no_target', 'wrong_cap'):
                assert self.counts == {m.CAP: 1} and not b.sockets
            if case == 'no_target':
                b.cpu.mem_write(b.sym['loopback216'], ats.pack(1))

        faults = ('bad_slot', 'bad_fetch', 'send', 'recv', 'cancel', 'lost_cancel',
                  'idle_timeout', 'drain_timeout', 'empty', 'fin', 'close_error')
        for case in faults:
            self.prepare(case, True, b'xyz' if case == 'fin' else b'')
            assert self.board is b and self.io('open', HOST, 8443) == 0
            assert b.sockets == self.initial + 1
            if case == 'empty':
                print('PASS same UMA instance reopened after drain timeout and successful close', self.previous)
                assert self.io('close', 0) == 0
                self.check_end(False, True)
                continue
            if case == 'fin':
                b.eof = True
                received = bytearray()
                for _ in range(50):
                    rc = self.io('recv', BUF, 1)
                    if not rc:
                        break
                    assert rc in (1, -11)
                    if rc == 1:
                        received.extend(self.u.mem_read(BUF, 1))
                assert received == b.source and rc == 0 and self.io('probe') == 2
                assert self.io('close', 0) == 0
                self.check_end(False, True)
                continue
            b.pause = case == 'drain_timeout'
            rc = self.io('send', BUF, 481)
            if case in ('bad_slot', 'bad_fetch', 'send', 'recv'):
                assert rc < 0 and rc != -11 and self.io('send', BUF, 481) < 0
            else:
                assert rc == 481
            if case == 'idle_timeout':
                b.tick += 3001
                assert b.call('uma216_tick', self.previous) < 0 and not b.live
                assert self.io('probe') < 0
            if case == 'cancel':
                self.cancel = True
                assert self.io('pending') < 0
                self.cancel = False
                assert self.io('recv', BUF, 1) < 0
            if case == 'close_error':
                b.fault = 'close'
            if case in ('drain_timeout', 'close_error'):
                assert self.io('close', 0) < 0
            else:
                assert self.io('close', 1) == 0
            assert self.counts[m.ARM] == 1 and self.counts[m.CANCEL] == (2 if case in ('lost_cancel', 'close_error') else 1)
            self.check_end(True, confirmed=case != 'close_error')
        self.check_isolation()
        # A separate Unicorn instance for subsequent tests. Keep the ATS ELF
        # and its run counter alive. Never reset the failed UMA in place.
        self.board = ObservedBoard()
        assert self.board.cpu is not b.cpu
        blocked = self.previous
        self.duplex()
        assert self.previous == blocked+1 and self.board.sockets == 1
        print('PASS fresh UMA emulator, same ATS, duplex run', self.previous)
        return 3 + len(neg) + len(faults)

    def check_isolation(self):
        b, failed = self.board, self.previous
        assert self.case == 'close_error' and self.counts[m.CLOSE] == 1
        assert b.fault == 'close' and b.closes == self.initial+1
        b.fault = ''  # remove the injection without changing UMA owner state
        before = b.socket_calls, b.connects, b.closes, b.allocs
        # Preserve the failed handle's receipt. ATS must stop at CAP on a
        # different handle, even though the next generation is valid.
        self.bind(OTHER)
        self.counts.clear()
        assert self.io('open', HOST, 8443, channel=OTHER) < 0
        assert self.io('close', 1, channel=OTHER) == 0
        assert self.previous == failed+1 and self.counts == {m.CAP: 1}
        assert self.words_at(OTHER+16, 3) == (failed+1, 0, 1)
        # Independently exercise OPEN at the UMA boundary, which compliant
        # ATS code cannot reach after a negative capability check.
        cap = b.control(failed+1, m.CAP, win=self.win)
        assert cap[13] == 0 and not cap[25]
        rc, answer = b.exchange(m.request(failed+1, m.OPEN, 1, win=self.win))
        assert rc < 0 and not answer
        # A later CANCEL must not clear the failed generation's receipt.
        cancel_rc, answer = b.exchange(m.request(failed+1, m.CANCEL, win=self.win))
        assert cancel_rc < 0 and not answer
        assert b.control(failed+1, m.CAP, win=self.win)[13] == 0
        receipt = b.control(failed, m.CANCEL, win=self.win)
        assert receipt[22] == 1 and receipt[25] == -11
        assert before == (b.socket_calls, b.connects, b.closes, b.allocs) and not b.live
        assert self.words_at(ats.PORT+16, 3) == (failed, 1, 0)
        print('PASS same UMA isolated', json.dumps(dict(failed_run=failed, next_run=failed+1,
              reconcile=1, released=0, cap_ready=cap[13], ats_open_calls=self.counts[m.OPEN],
              direct_open_rc=rc, later_cancel_rc=cancel_rc,
              socket_calls_before=before[0], socket_calls_after=b.socket_calls,
              close_calls=b.closes, close_failures=b.close_failures, stamp=receipt[22], error=receipt[25])), flush=True)

    def duplex(self):
        tx, rx = [random.Random(seed).randbytes(ats.TOTAL) for seed in (503, 3085)]
        self.prepare('duplex', True, rx)
        b = self.board
        assert not self.io('open', HOST, 8443)
        self.bind(OTHER)
        assert self.io('open', HOST, 8443, channel=OTHER) < 0
        assert self.io('close', 1, channel=OTHER) < 0
        assert b.exchange(m.request(self.previous-1, m.CANCEL))[0] < 0 and b.live
        b.eof = True
        dst = bytearray()
        off = blocked = 0
        for turn in range(30000):
            b.pause = turn < 30 or turn % 101 < 4
            if off < len(tx):
                part = tx[off:off+8192]
                self.u.mem_write(BUF, part)
                rc = self.io('send', BUF, len(part))
                assert rc == -11 or 0 < rc <= min(len(part), 4800)
                blocked += rc == -11
                off += max(0, rc)
            if turn < 30:
                continue
            rc = self.io('recv', BUF, 37 if turn % 7 == 0 else 1024)
            if not rc:
                break
            assert rc == -11 or 0 < rc <= 360
            if rc > 0:
                dst.extend(self.u.mem_read(BUF, rc))
        assert rc == 0 and off == len(tx) and dst == rx and tx == b.sink
        assert self.tx_peak == 9600 and self.rx_peak == 4096 and blocked and self.short_write
        assert self.io('probe') == 2 and self.io('close', 0) == 0
        assert self.io('send', BUF, 1) < 0 and self.io('close', 1) < 0
        self.check_end(True, True)
        print('DUPLEX matched both directions', len(tx), digest(tx), digest(rx),
              'zero credit', self.stalls, 'blocked', blocked, 'partial', self.short_write)


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('elf', type=Path)
    parser.add_argument('cases', nargs='*')
    args = parser.parse_args()
    inputs(args.elf)
    cases = args.cases or ['raw', 'good', 'offset', 'large', 'wrong_ca', 'expired', 'ecdsa',
                           'disconnect', 'source', 'lost', 'lost_close', 'bad_ack', 'credit',
                           'bad_bits', 'stale', 'tag', 'recovery', 'full']
    scratch = ROOT/'.local/t216'
    env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch))
    with subprocess.Popen([sys.executable, '-B', OLD/'peer.py'], env=env, cwd=scratch,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        try:
            pair = Pair(args.elf, peer)
            count = 0
            if 'raw' in cases:
                count += pair.raw_cases()
            else:
                pair.board = ObservedBoard()
            for case in cases:
                if case != 'raw':
                    pair.tls(case)
                    count += 1
            send(peer.stdin, b'')
            assert peer.wait(timeout=10) == 0
        finally:
            if peer.poll() is None:
                peer.kill()
    print('PASS', count, 'failed 0, dual ARM logical bridge, SDK imports and MemoryBIO, no sockets')


if __name__ == '__main__':
    main()
