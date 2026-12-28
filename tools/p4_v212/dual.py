"""Optional read-only UMA ELF input. Only s212_* functions, no SDK endpoints."""
from pathlib import Path
import hashlib
import struct
import subprocess
import sys
import offline as ats
from peer import deny_network, read, send

ARCHIVE = ats.ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.12'
DIGEST = '4ccbda65b34dc3b9abb9d409329dda993bed8aae7bc48fb3f157c5230f166244'
IO, STREAM, LINK, REQ, DATA, ANS, STOP = (0x81000000+x for x in
    (0x1000, 0x2000, 0x6000, 0x7000, 0x8000, 0xa000, 0xff000))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Dual(ats.Device):
    def __init__(self, path, peer, uma):
        super().__init__(path, peer)
        v = self.v = ats.Uc(ats.UC_ARCH_ARM, ats.UC_MODE_THUMB)
        for start in (0x7e040000, 0x80300000, 0x81000000):
            v.mem_map(start, 0x100000)
        with uma.open('rb') as f:
            elf = ats.ELFFile(f)
            self.fn = {s.name: s['st_value'] | 1 for s in elf.get_section_by_name('.symtab').iter_symbols()}
            for seg in elf.iter_segments():
                if seg['p_type'] == 'PT_LOAD' and seg['p_filesz']:
                    v.mem_write(seg['p_vaddr'], seg.data())
        callbacks = []
        for i, name in enumerate(('tx', 'rx', 'close', 'ms')):
            addr = IO+64+i*8
            callbacks.append(addr | 1)
            v.mem_write(addr, b'\x70\x47')
            v.hook_add(ats.UC_HOOK_CODE, self.callback, name, begin=addr, end=addr)
        v.mem_write(IO, ats.pack(0, *callbacks))
        self.epoch = 0

    def callback(self, v, pc, size, name):
        p, n = [v.reg_read(r) for r in ats.R[1:3]]
        if name == 'ms':
            rc = self.attempts
        elif name == 'close':
            self.closes += 1
            rc = 0
        elif name == 'tx':
            if self.case == 'disconnect' and self.source > 4096:
                rc = -7
            elif self.case == 'full' and 18 <= self.attempts <= 41:
                rc = -1
            else:
                rc = min(n, 1337)
                send(self.peer.stdin, v.mem_read(p, rc))
                reply = read(self.peer.stdout)
                self.down.extend(reply)
                self.inbound += len(reply)
                self.sent += rc
        else:
            assert name == 'rx'
            rc = min(n, len(self.down), 229) or -1
            if rc > 0:
                v.mem_write(p, bytes(self.down[:rc]))
                del self.down[:rc]
        v.reg_write(ats.R[0], rc & 0xffffffff)
        v.reg_write(ats.UC_ARM_REG_PC, v.reg_read(ats.UC_ARM_REG_LR))

    def invoke(self, name, *args):
        v = self.v
        sp = STOP-4096
        v.reg_write(ats.UC_ARM_REG_SP, sp)
        v.reg_write(ats.UC_ARM_REG_LR, STOP | 1)
        for r, val in zip(ats.R, args):
            v.reg_write(r, val)
        if len(args) > 4:
            v.mem_write(sp, ats.pack(*args[4:]))
        v.emu_start(self.fn[name], STOP, count=2000000)
        assert v.reg_read(ats.UC_ARM_REG_PC) == STOP and v.reg_read(ats.UC_ARM_REG_SP) == sp
        return v.reg_read(ats.R[0])

    def hook(self, u, pc, size, op):
        if op == 'begin':
            self.closes = self.sent = self.replays = 0
            self.epoch += 1
            run = 2*self.epoch+1
            self.win = 2 if self.case in ('full', 'large') else 1
            assert not self.invoke('s212_open', STREAM, IO)
            assert not self.invoke('s212_bind', LINK, STREAM, run, 1, self.win, 0)
            super().hook(u, pc, size, op)
            u.mem_write(ats.PORT+16, ats.pack(run, 0x9e3779b9 ^ run, 1, 0, self.win, 0, 0, 0))
            return
        if op == 'finish':
            ack, abort = [u.reg_read(r) for r in ats.R[1:3]]
            assert not self.invoke('s212_finish', LINK, ack, abort)
            gen, taken, sent, got, confirmed, credit, active = struct.unpack('<7I', self.v.mem_read(STREAM, 28))
            assert self.closes == 1 and not active and gen == self.epoch
            assert not any(self.v.mem_read(STREAM+76, 9600+4096))
            if not abort:
                assert self.sent == sent == taken == self.taken and confirmed == got == ack == self.inbound
            print('UMA', self.case, 'win', self.win, 'sent', sent, 'ack', confirmed,
                  'cached replies', self.replays, 'closed', self.closes, flush=True)
        super().hook(u, pc, size, op)

    def exchange(self, req, slots, ans):
        self.attempts += 1
        if self.attempts % 19 == 1:
            return -11
        v = self.v
        q = self.words_at(req, 15)
        assert q[5] == self.seq+1 and q[10] == self.win
        v.mem_write(REQ, bytes(self.u.mem_read(req, 60)))
        if slots:
            v.mem_write(DATA, bytes(self.u.mem_read(slots, 5120)))
            self.short_write += q[9] < self.requested
        args = (LINK, REQ, DATA if slots else 0, ANS)
        if self.invoke('s212_exchange', *args):
            assert self.case == 'disconnect'
            return -5
        a = bytes(v.mem_read(ANS, 464))
        if self.seq % 29 == 0:
            previous = (self.sent, self.inbound, len(self.down))
            assert not self.invoke('s212_exchange', *args)
            assert a == v.mem_read(ANS, 464) and previous == (self.sent, self.inbound, len(self.down))
            self.replays += 1
        self.taken += q[9]
        self.seq += 1
        self.stalls += struct.unpack_from('<I', a, 40)[0] == 0
        self.u.mem_write(ans, a)
        return 0


def main():
    if not __debug__:
        raise SystemExit('assertions required')
    sys.addaudithook(deny_network)
    path = ARCHIVE/'arm/zephyr/zephyr.elf'
    uma = ARCHIVE/'uma/app.elf'
    assert digest(uma) == DIGEST
    print('ATS', digest(path), 'UMA', DIGEST, flush=True)
    with subprocess.Popen([sys.executable, '-B', Path(__file__).with_name('peer.py')],
                          cwd=ats.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        try:
            d = Dual(path, peer, uma)
            for case in ('good', 'offset', 'large', 'wrong_host', 'disconnect', 'recovery', 'full'):
                d.test(case)
            send(peer.stdin, b'')
            assert peer.wait(timeout=10) == 0
        finally:
            if peer.poll() is None:
                peer.kill()
    assert digest(uma) == DIGEST
    print('PASS 7 dual ARM cases. Physical SPI, TCP and board NOT_RUN.')


if __name__ == '__main__':
    main()
