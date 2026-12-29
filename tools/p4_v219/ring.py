"""Couple both ARM images at each READY edge, including every packed reply."""
import argparse
from binascii import crc_hqx
import json
from pathlib import Path
import struct
import tempfile

import compare
from compare import Trial, OfflinePeer, FullWritePeer, b, m, check_inputs, check_peer

v = m.v7


class RingPeer(OfflinePeer):
    running = suspended = False
    error = runs = resumes = 0
    inject = ''

    def __init__(self, elf, *, approve=True):
        super().__init__(elf, approve=approve)
        pc = self.sym['boundary219'] & ~1
        self.cpu.hook_add(v.unicorn.UC_HOOK_CODE, self.hook, 'boundary219', begin=pc, end=pc)

    def hook(self, c, addr, size, name):
        if not self.running:
            return super().hook(c, addr, size, name)
        x, y = c.reg_read(v.R), c.reg_read(v.R+1)
        k = 0
        if name == 'p4_file10_prepare_ring':
            self.runs += 1
            self.slot = 0
            self.token = bytes(c.mem_read(x,512))
            raw = bytearray(b'\xa5'*1152)
            raw[64:1088:2] = self.token
            raw[65:1088:2] = bytes(512)
            c.mem_write(self.sym['p4_packed_tx'],bytes(raw))
            c.mem_write(self.sym['p4_packed_rx'],b'\x5a'*11520)
            if self.inject == 'prepare':
                k = -215
        elif name == 'ld_cache_clean':
            base = self.sym['p4_packed_tx']
            if base <= x < base + 1152:
                assert x == base + 64 + 256 and y == 768
            else:
                assert self.sym['ld_tx'] <= x < self.sym['ld_tx']+640, (hex(x), y)
        elif name == 'boundary219':
            if self.timeout or x != self.slot:
                k = -231
                self.tick += 60
            if self.inject == 'boundary':
                k = -203
        elif name == 'ld_ready_publish':
            if self.inject == 'ready':
                k = -222
            else:
                self.edges += 1
                self.suspended = True
                self.miso = bytes(c.mem_read(self.sym['p4_packed_tx']+64,1024)[::2])
                assert self.miso[:128] == self.token[:128] and self.miso[510:] == self.token[510:]
                self.index = struct.unpack_from('<I', self.miso,140)[0]
                assert self.index in range(5)
                c.emu_stop()
        elif name == 'p4_file10_resume_pair':
            self.resumes += 1
            if self.inject == 'resume':
                k = -215
            else:
                self.edges += 1
        else:
            return super().hook(c, addr, size, name)
        c.reg_write(v.R, k & v.MASK)
        c.reg_write(v.PC, c.reg_read(v.LR))

    def start(self, pair):
        assert not self.running and not self.suspended
        self.call('tick217')
        self.cpu.mem_write(self.sym['lc_rx1']+64, pair[0])
        self.cpu.mem_write(self.sym['ld_rx']+64, pair[1])
        self.running = True
        self.cpu.reg_write(v.SP, 0x810f0000)
        self.cpu.reg_write(v.LR, v.END | 1)
        self.advance(self.sym['lc_pair_finish'])

    def advance(self, pc, timeout=False):
        self.timeout = timeout
        self.suspended = False
        self.cpu.emu_start(pc | 1, v.END, count=2500000)
        if not self.suspended:
            assert self.cpu.reg_read(v.PC) == v.END and not self.scratch
            self.running = False
            self.error = struct.unpack('<i',struct.pack('<I',self.cpu.reg_read(v.R)))[0]
            if self.error:
                self.call('stop217')
            else:
                self.call('lc_pair_clear')

    def consume(self, raw):
        assert self.suspended
        base = self.sym['p4_packed_rx'] + 1152*self.slot
        slot = bytearray(self.cpu.mem_read(base,1152))
        slot[64:1088:2] = raw
        if self.inject == 'guard':
            slot[0] ^= 1
        self.cpu.mem_write(base,bytes(slot))
        self.slot = (self.slot+1)%10


class FullRingPeer(RingPeer, FullWritePeer):
    pass


class Ring(Trial):
    def begin(self):
        self.data_blocks = self.reply_frames = self.max_writes = 0
        self.current = None
        super().begin()

    def finish(self, failed):
        if self.board.suspended:
            assert failed
            self.board.advance(self.board.cpu.reg_read(v.PC), timeout=True)
            assert self.board.error == -216
        super().finish(failed)

    def hook(self, cpu, addr, size, name):
        if name == 'p4_v217_grant' and self.board.error:
            cpu.reg_write(b.R[0],(-1)&0xffffffff)
            cpu.reg_write(b.UC_ARM_REG_PC,cpu.reg_read(b.UC_ARM_REG_LR))
            return
        super().hook(cpu, addr, size, name)
        if name == 'p4_v217_grant' and self.board.suspended:
            assert self.hz == 8000000
            self.remaining = 10 if self.board.index == 4 else 1

    def record(self, raw):
        fields = m.words(raw[16:])
        assert fields[5] == self.sequence + 1 and fields[6] == m.ARM
        assert fields[8] == self.accepted and 0 < fields[9] <= min(4800, self.credit)
        assert fields[3] == (fields[2] ^ 0x9e3779b9) and fields[4] == 1
        self.sequence += 1
        self.accepted += fields[9]
        self.counts[m.ARM] += 1
        self.counts[m.FETCH] += 1
        self.current = raw
        self.pieces = []

    def block(self, raw):
        peer = self.board
        if not peer.suspended:
            if not self.arm and raw[2] == m.ARM and self.remaining == 1:
                assert self.hz == 4000000 and self.group == [raw]
                self.remaining = 0
                self.blocks += 1
                self.record(raw)
                peer.start([raw,raw])
                return bytes(512)
            return super().block(raw)
        assert self.hz == 8000000 and self.remaining and not self.park
        self.blocks += 1
        self.data_blocks += 1
        self.remaining -= 1
        wire, index = peer.miso, peer.index
        if index == 4 and self.case == 'bad_token' and self.peer.count and not self.remaining:
            wire = bytes(512)
        if index < 3:
            assert len(self.pieces) == index
            n = 320 if index == 2 else 352
            self.pieces.append(wire[152:152+n])
            if index == 2:
                data = b''.join(self.pieces)
                assert data[:512] == data[512:]
                self.reply_frames += 2
                reply = m.words(data[16:])
                assert reply[7] == self.accepted and reply[8] == len(peer.sink)
                self.credit = reply[10]
                assert 0 <= self.credit == 9600-(reply[7]-reply[8])
                self.peak = max(self.peak,reply[7]-reply[8])
                if self.damage and self.peer.count and not self.mutated:
                    damaged = bytearray(wire)
                    if self.damage == 'cached_bytes':
                        damaged[152+284] ^= 1
                        crc = crc_hqx(data[512:704]+damaged[152:152+288],65535)
                        struct.pack_into('<H',damaged,152+318,crc)
                    else:
                        damaged[152+318] ^= 1
                    struct.pack_into('<H',damaged,472,crc_hqx(damaged[128:472],65535))
                    wire = bytes(damaged)
                    self.mutated = 1
                if self.case == 'bad_crc' and self.peer.count:
                    wire = wire[:472]+bytes([wire[472]^1])+wire[473:]
        peer.consume(raw)
        if self.remaining:
            return wire
        before, calls = len(peer.sink), peer.tx
        peer.tick += 1
        peer.advance(peer.cpu.reg_read(v.PC))
        if index == 4:
            peer.bursts += 1
            self.max_writes = max(self.max_writes,peer.tx-calls)
            if len(peer.sink)>before:
                peer.source += self.peer.feed(bytes(peer.sink[before:]))
                if self.peer.sent and self.case in (*b.LOST_REPLY, 'reply_eof'):
                    peer.eof = True
                if self.break_body and 0 < self.peer.count < len(self.data):
                    peer.fault = 'send'
        elif index == 3 and raw[2] == m.ARM and not peer.error:
            self.record(raw)
        return wire

    def report(self):
        peer = self.board
        arms, polls = self.counts[m.ARM], self.counts[m.POLL]
        assert arms == peer.bursts and self.reply_frames == arms*2
        assert self.counts[m.FETCH] == arms+polls and self.fused == polls
        assert self.accepted == len(peer.sink)
        assert self.data_blocks == 14*arms and not peer.error
        assert self.max_writes <= 8 and self.peak <= 9600
        assert peer.runs == peer.resumes and self.counts[m.CLOSE] == 1 and not self.counts[m.CANCEL]
        assert not peer.live and not peer.scratch and peer.allocs == peer.frees
        pairs = 2*(sum(self.counts.values())-2*arms)-polls+peer.runs
        assert self.blocks == self.data_blocks+2*pairs and self.grants == 5*arms+pairs
        return dict(tls_up=self.accepted, arms=arms, polls=polls, fetch=arms+polls, peak=self.peak,
                    pairs=pairs, packed=self.data_blocks, frames=self.blocks, runs=peer.runs,
                    switches=2*peer.runs, tx_calls=peer.tx, max_writes=self.max_writes,
                    sleeps=self.waits, shift_us=512*self.data_blocks+2048*pairs)


def run(out, args):
    peer = check_peer((args.peer_root or out)/'ring_peer')
    elf = check_inputs(out,'ring')
    assert (compare.ROOT/'tools/p4_v219/ring.h').read_bytes().splitlines() == (
        b.UMA/'tools/p4_v217/ring219.h').read_bytes().splitlines()
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        compare.Trial = Ring
        m.Board = RingPeer if args.mode in ('faults','pressure','smoke') else FullRingPeer
        if args.mode == 'faults':
            compare.faults(elf, ctx, ca, peer, root)
        else:
            case = {'eof':'reply_eof','smoke':'good'}.get(args.mode,'full')
            d = Ring(elf,ctx,ca,case,peer,root,65537 if case=='good' else b.ats.TOTAL)
            d.run(b.CASES[case])
            assert d.proofs == [(0,len(d.data),b.SHA(d.data))]
            print('ring', json.dumps(d.report(),sort_keys=True))
    print('PASS',args.mode,'both ARM programs, synthetic DMA and network')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('mode',choices=('full','eof','pressure','smoke','faults'))
    parser.add_argument('--peer-root',type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    run(args.out.resolve(),args)
