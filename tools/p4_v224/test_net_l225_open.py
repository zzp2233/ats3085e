"""Linked one-shot TCP diagnostic replay using the existing two-ELF SPI model."""
import argparse
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'p4_v223'))
from offline_open_wait import WaitProbe
from offline_open_trace import CAP, CANCEL, IDLE, OPEN, R, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_HOOK_CODE
from model217 import CLOSE, v7
import offline_open_trace


class Receiver(offline_open_trace.Receiver):
    trace_buffer = 0x81051000

    def hook(self, cpu, addr, size, name):
        arg = cpu.reg_read(v7.R)
        if name == 'malloc' and arg in (96, 112):
            assert not self.trace_allocated
            self.trace_allocated = True
            cpu.reg_write(v7.R, self.trace_buffer)
        elif name == 'free' and arg == self.trace_buffer:
            assert self.trace_allocated
            self.trace_allocated = False
        else:
            return super().hook(cpu, addr, size, name)
        cpu.reg_write(v7.PC, cpu.reg_read(v7.LR))

    trace_allocated = False


class ConnectOnly(WaitProbe):
    def __init__(self, *args):
        original = offline_open_trace.Receiver
        try:
            offline_open_trace.Receiver = Receiver
            super().__init__(*args)
        finally:
            offline_open_trace.Receiver = original
        self.priority = 80
        self.changes = []
        self.fail_restore = False
        for name in ('OsaGetTaskInfo', 'OsaTaskChangePriority', 'um_hw_timer_tick_get'):
            if name not in self.peer.sym:
                continue
            addr = self.peer.sym[name] & ~1
            self.peer.cpu.hook_add(UC_HOOK_CODE, self.sdk, name, begin=addr, end=addr)

    def sdk(self, cpu, pc, size, name):
        if name == 'OsaGetTaskInfo':
            dst = cpu.reg_read(v7.R + 1)
            cpu.mem_write(dst, struct.pack('<9I', 0, self.priority, 0, 0, 0, 0, 0, 4096, 0))
            rc = 0
        elif name == 'OsaTaskChangePriority':
            wanted, dst = (cpu.reg_read(v7.R+i) for i in (1, 2))
            cpu.mem_write(dst, bytes((self.priority,)))
            self.changes.append(wanted)
            rc = int(self.fail_restore and wanted == 80)
            if not rc:
                self.priority = wanted
        else:
            rc = self.peer.tick * 5000
        cpu.reg_write(v7.R, rc)
        cpu.reg_write(v7.PC, cpu.reg_read(v7.LR))

    def bus(self, cpu, pc, size, name):
        if name == 'p4_v217_block':
            op = cpu.mem_read(cpu.reg_read(R[0]) + 2, 1)[0]
            assert op in (CAP, OPEN, IDLE, CANCEL, CLOSE), f'data path opcode {op}'
            if op == CLOSE:
                # Same two-slot bridge as HostProbe, adding the no-payload close opcode.
                tx, rx = (cpu.reg_read(reg) for reg in R[:2])
                data = bytes(cpu.mem_read(tx, 512))
                _, _, _, _, _, seq, slot, length = struct.unpack_from('<4BIIHH', data)
                assert (seq, slot, length) == (2, 2, 60)
                self.frames.append((op, slot, seq, bool(self.peer.queued), self.peer.sockets))
                cpu.mem_write(rx, self.miso)
                rc = 0
                if self.first is None:
                    self.first = data
                else:
                    assert self.first == data
                    rc, self.miso = self.peer.pair(self.first, data)
                    assert rc == (-217 if self.fail_restore else 0)
                    self.first = None
                cpu.reg_write(R[0], rc & 0xffffffff)
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
                return
        return super().bus(cpu, pc, size, name)


def check(ats, uma, case, p1):
    probe = ConnectOnly(ats, uma, 2, case)
    rc = probe.call('p4_l225_connect_only', int(p1))
    if case == 'success':
        assert rc == 0 and probe.opens_at == [0, 300, 400]
        assert probe.peer.sockets == probe.peer.lookups == probe.peer.closes == 1
        assert [op for op, *_ in probe.frames].count(CLOSE) == 2
    else:
        assert rc != 0
    frames = list(probe.frames)
    assert probe.call('p4_l225_connect_only', int(p1)) != 0 and probe.frames == frames
    probe.peer.call('stop217')
    if probe.peer.queued:
        probe.peer.worker()
    assert not probe.peer.call('uma217_active') and not probe.peer.call('uma217_dns_busy')
    assert probe.peer.sockets == probe.peer.closes and probe.peer.allocs == probe.peer.frees
    assert not probe.peer.trace_allocated and probe.priority == 80
    assert probe.changes == ([79, 80] if p1 and probe.opens_at else [])
    print(f'PASS P{int(p1)} {case} rc={rc} frames={len(frames)} OPEN={probe.opens_at} sockets={probe.peer.sockets}')


def check_failed_restore(ats, uma):
    probe = ConnectOnly(ats, uma, 2, 'success')
    probe.fail_restore = True
    rc = probe.call('p4_l225_connect_only', 1)
    assert rc != 0 and probe.changes == [79, 80] and probe.priority == 79
    assert probe.peer.sockets == probe.peer.closes == 1 and not probe.peer.trace_allocated
    wire_frames = list(probe.frames)
    assert probe.call('p4_l225_connect_only', 0) != 0 and probe.frames == wire_frames
    print(f'PASS P1 restore failure reported and duplicate blocked rc={rc}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ats', type=Path)
    parser.add_argument('uma', type=Path)
    args = parser.parse_args()
    for p1 in (False, True):
        for scenario in ('success', 'timeout', 'lost', 'bad_pending', 'no_ready'):
            check(args.ats.resolve(), args.uma.resolve(), scenario, p1)
    check_failed_restore(args.ats.resolve(), args.uma.resolve())
