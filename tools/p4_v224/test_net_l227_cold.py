"""Replay the actual L225 R3 cold ATS entry with a modeled device binding."""
import hashlib
from pathlib import Path
import unittest

from test_net_l225_open import ConnectOnly, R, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_HOOK_CODE

ROOT = Path(__file__).resolve().parents[2]
L225 = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.24/L225'
ATS = L225 / 'tmp/ats-r3/zephyr/zephyr.elf'
UMA = L225 / 'tmp/uma-p01/image/app.elf'


class ColdEntry(ConnectOnly):
    def __init__(self, paired):
        super().__init__(ATS, UMA, 2, 'success')
        self.seen = []
        self.log = []
        self.start_returns = []
        self.u.mem_write(self.s['sfile_pair_mode'], bytes((paired,)))
        for name in ('device_get_binding', 'sys_wake_lock', 'spi_acts_spi2_circular_open',
                     'p4_v217_bus_begin', 'p4_v217_block'):
            # The linked ELF has two local symbols named device_get_binding.
            # This is the veneer called from p4_v217_bus_begin in the pinned R3.
            addr = 0x100b4416 if name == 'device_get_binding' else self.s[name]
            self.u.hook_add(UC_HOOK_CODE, self.observe, name, begin=addr, end=addr)
        # First instruction in open217 after the linked p4_v217_start call.
        self.u.hook_add(UC_HOOK_CODE, self.observe_return, begin=0x10008946, end=0x10008946)

    def bus(self, cpu, pc, size, name):
        if name in ('p4_v217_allowed', 'p4_v217_bus_begin'):
            return  # Let the deployed instructions execute.
        return super().bus(cpu, pc, size, name)

    def hook(self, cpu, pc, size, name):
        if name == 'printk':
            ptr = cpu.reg_read(R[0])
            fmt = bytes(cpu.mem_read(ptr, 100)).split(b'\0', 1)[0]
            if fmt.startswith(b'L225 ATS run='):
                from unicorn.arm_const import UC_ARM_REG_SP
                args = [cpu.reg_read(r) for r in R[1:]]
                args.extend(self.words_at(cpu.reg_read(UC_ARM_REG_SP), 1))
                self.log.append(tuple(args))
        return super().hook(cpu, pc, size, name)

    def observe(self, cpu, pc, size, name):
        self.seen.append(name)
        if name == 'device_get_binding':
            cpu.reg_write(R[0], 0x20008000)
        elif name == 'sys_wake_lock':
            # Control case stops at the first platform call past the pairing gate.
            cpu.reg_write(R[0], 0xfffffff0)
        elif name == 'p4_v217_bus_begin':
            return
        else:
            raise AssertionError('unexpected downstream call: ' + name)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def observe_return(self, cpu, pc, size, _):
        self.start_returns.append(cpu.reg_read(R[0]) - 2**32)


class R3ColdGate(unittest.TestCase):
    def test_pinned_cold_and_paired_control(self):
        for path, digest in ((ATS, 'd322da62c4327348d6e7c3a46b60492af8139ccf9aa3d400897655ab894cb41e'),
                             (UMA, 'b5fa972f7443193ec679cb4fc0057e151d20a8a4ca2d02b4974b5b4fdd68164b')):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        for paired in (False, True):
            with self.subTest(paired=paired):
                probe = ColdEntry(paired)
                self.assertEqual(bytes(probe.u.mem_read(probe.s['s_ready_faulted'], 1)), b'\0')
                self.assertEqual(probe.call('p4_l225_connect_only', 0), -5)
                calls = ['p4_v217_bus_begin', 'device_get_binding']
                if paired:
                    calls.append('sys_wake_lock')
                self.assertEqual(probe.seen, calls)
                self.assertEqual(probe.start_returns, [-16 if paired else -67])
                self.assertEqual(probe.log, [(0, 0xfffffffb, 0, 0)])
                self.assertEqual((probe.frames, probe.opens_at), ([], []))
                self.assertEqual((probe.peer.lookups, probe.peer.sockets), (0, 0))
                print(f'R3 paired={paired} calls={probe.seen} start={probe.start_returns} '
                      f'ATS={probe.log} frames=0 lookups=0 sockets=0')
