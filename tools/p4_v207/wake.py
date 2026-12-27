"""Execute the W52 wake decision and allocator in isolation, without MMIO."""
from pathlib import Path
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0


def main(build):
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    for base in (0x10000000, 0x2ff00000):
        cpu.mem_map(base, 0x200000)
    with (build/'zephyr/zephyr.elf').open('rb') as fp:
        elf = ELFFile(fp)
        for seg in elf.iter_segments():
            if seg['p_type'] == 'PT_LOAD' and seg['p_filesz']:
                cpu.mem_write(seg['p_vaddr'], seg.data())
        sym = {s.name: s['st_value'] for s in elf.get_section_by_name('.symtab').iter_symbols()}

    def call(name, *args):
        for i, arg in enumerate(args):
            cpu.reg_write(UC_ARM_REG_R0+i, arg)
        cpu.reg_write(UC_ARM_REG_SP, 0x300f0000)
        cpu.reg_write(UC_ARM_REG_LR, 0x300f0001)
        cpu.emu_start(sym[name], 0x300f0000, count=50000)
        assert cpu.reg_read(UC_ARM_REG_PC) == 0x300f0000
        return cpu.reg_read(UC_ARM_REG_R0)

    irq = []
    for i in range(15):
        src, bit = struct.unpack('<HH', cpu.mem_read(sym['wk_msg']+12*i, 4))
        assert src == i
        irq.append(bit)
    assert irq[3] == 37
    cpu.mem_write(0x30080000, struct.pack('<15H', *irq))
    # No peripheral callbacks in this fixture. NVIC and GPIO W1C are unmapped.
    for sources, disabled, expected in [
            ([0], [], 0), ([1], [], 1), ([2], [], 2), ([3], [], 3), ([5], [], 5),
            ([2, 3], [], 3), ([1, 3], [], 3), ([3, 5], [], 3),
            ([0, 1, 2, 3], [], 0), ([1, 2, 3], [3], 1), ([2, 3], [3], 2)]:
        mask = sum(1 << i for i in sources if i not in disabled)
        pending = sum(1 << irq[i] for i in sources)
        cpu.mem_write(sym['g_sleep_wksrc_en'], struct.pack('<H', mask))
        for i in range(2):
            cpu.mem_write(sym['wk_pd'+str(i)], struct.pack('<I', (pending >> (32*i)) & 0xffffffff))
        assert call('check_wk_run_sram_nor', 0x30080000, 0x30080100, 0x30080200) == 1
        call('sys_sleep_check_wksrc')
        assert call('sys_s3_wksrc_get') == expected
        assert b''.join(cpu.mem_read(sym['wk_pd'+str(i)], 4) for i in range(2)) == struct.pack('<Q', pending)
        print('PASS sources', sources, 'disabled', disabled, 'selected', expected)
    # Same sys_heap engine and buffer size as sys_mem_pool, no competing users.
    heap, base, size = 0x30080000, sym['sys_pool_buffer'], 18432
    for extra in [768, 480]:
        cpu.mem_write(heap, bytes(64))
        call('sys_heap_init', heap, base, size)
        alloc = lambda n: call('sys_heap_alloc', heap, n)
        job, temp = alloc(8528), alloc(extra)
        assert base <= job < job+8528 <= temp < temp+extra <= base+size
        assert not (job % 4 or temp % 4)
        assert not alloc(size)
        for ptr in (temp, job):
            call('sys_heap_free', heap, ptr)
        assert alloc(8528) == job
        print('PASS pool', size, 'job', job-base, 'temp', temp-base, 'extra', extra, 'end', temp+extra-base)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    main(Path(sys.argv[1]))
