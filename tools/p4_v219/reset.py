"""Trace original UMA R10 FILE10 engine reset calls under simulated idle MMIO."""
import argparse
from pathlib import Path
import re
import struct

from compare import m, check_peer

v7 = m.v7
APBC, SSP, RX, TX = 0xd401504c, 0xd401c000, 0xd4000078, 0xd4000074
END = 0x810f1000


class Reset:
    def __init__(self, elf):
        self.cpu = v7.unicorn.Uc(v7.unicorn.UC_ARCH_ARM, v7.unicorn.UC_MODE_THUMB)
        for base in (0x7e040000, 0x80300000, 0x81000000, 0xd4000000):
            self.cpu.mem_map(base, 0x100000)
        with elf.open('rb') as file:
            image = v7.ELFFile(file)
            self.sym = {s.name:s['st_value'] for s in image.get_section_by_name('.symtab').iter_symbols()}
            for segment in image.iter_segments():
                if segment['p_type'] == 'PT_LOAD' and segment['p_filesz']:
                    self.cpu.mem_write(segment['p_vaddr'], segment.data())
        self.sleep = []
        self.fault = ''
        for name in ('OsaTaskSleep OsaGetTicks ld_maps_owned ld_alias_conflict ld_cache_clean '
                     'ld_cache_invalidate lc_arm lc_load p4_pack_boundary lc_stop_ack').split():
            addr = self.sym[name] & ~1
            self.cpu.hook_add(v7.unicorn.UC_HOOK_CODE, self.hook, name, begin=addr, end=addr)
        self.write(APBC, 3)
        self.write(SSP+0x14, 64)
        self.write(RX, 8)
        self.write(TX, 8)

    def write(self, address, word):
        self.cpu.mem_write(address, struct.pack('<I', word))

    def hook(self, cpu, address, size, name):
        value = 0
        if name == 'OsaTaskSleep':
            tick, reserved = [cpu.reg_read(v7.R+i) for i in range(2)]
            assert tick == 1 and not reserved
            state, = struct.unpack('<I', cpu.mem_read(APBC, 4))
            self.sleep.append((state, tick))
            if self.fault == 'assert' and state == 7:
                self.write(APBC, 3)
            if self.fault == 'release' and state == 3:
                self.write(APBC, 7)
        elif name == 'OsaGetTicks':
            value = len(self.sleep)
        elif name == 'ld_maps_owned':
            value = int(self.fault != 'mapping')
        elif name == 'ld_alias_conflict':
            value = int(self.fault == 'alias')
        cpu.reg_write(v7.R, value)
        cpu.reg_write(v7.PC, cpu.reg_read(v7.LR))

    def call(self, name):
        self.cpu.reg_write(v7.R, 0x81028000)
        self.cpu.reg_write(v7.SP, 0x810e0000)
        self.cpu.reg_write(v7.LR, END | 1)
        self.cpu.emu_start(self.sym[name] | 1, END, count=2000000)
        assert self.cpu.reg_read(v7.PC) == END
        return struct.unpack('<i', struct.pack('<I', self.cpu.reg_read(v7.R)))[0]


def verify(elf):
    board = Reset(elf)
    for name in ('p4_file10_prepare_ring', 'p4_file10_resume_pair'):
        board.sleep.clear()
        assert board.call(name) == 0
        assert board.sleep == [(7,1),(3,1)]
        print('PASS', name, 'APBC and requested ticks', board.sleep)
    for fault, expected, calls in [('mapping',-203,0), ('alias',-203,0), ('running',-204,0),
                                   ('clock',-240,0), ('assert',-213,1), ('release',-203,2),
                                   ('fifo',-237,2)]:
        board = Reset(elf)
        board.fault = fault
        if fault == 'running':
            board.write(TX, 1 << 31)
        elif fault == 'clock':
            board.write(APBC, 2)
        elif fault == 'fifo':
            board.write(SSP+0x14, 0)
        assert board.call('lc_reset_ssp') == expected and len(board.sleep) == calls
        print('PASS', fault, expected, 'sleep calls', calls)
    print('PASS real reset routine, simulated idle DMA and OSA, wall time not modeled')


def counts():
    root = Path(__file__).resolve().parents[2]/'artifacts/board_test/V2/P4_V2_0/V2.0.19'
    log = (root/'L66/performance.tsv').read_text(encoding='utf-8-sig')
    fields = dict((k, int(v)) for k,v in re.findall(r'(\w+)=(\d+)', log))
    batches, rest = divmod(fields['blocks']-2*fields['grants'], 8)
    assert batches == 834 and rest == 0
    pairs = fields['grants']-batches
    raw_us = pairs*2048 + batches*5120
    print('L66', 'grants', fields['grants'], 'PAIR',pairs, 'FILE10', batches,
          'reset_calls',2*batches, 'sleep_calls',4*batches,
          'nominal_us',4*batches*5000, 'observed_READY_us',fields['sum'],
          'SPI_us',fields['spi'], 'shift_us',raw_us)
    print('READY_us per ARM, including other grants', fields['sum']/batches)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('peer', type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    verify(check_peer(args.peer))
    counts()
