"""Check production Cortex-M4 CRC code against independent Python references."""
from pathlib import Path
import argparse
import binascii
import json
import random
import subprocess
import zlib

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main'
GCC = Path('C:/Actions/ZEPHYR_SDK/1.10/gcc-arm-none-eabi-9-2020-q2-update-win32/bin/arm-none-eabi-gcc.exe')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--build-dir', type=Path, required=True)
    args = parser.parse_args()
    out = args.build_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = out / 'crc.c'
    source.write_text('''#include <stdint.h>
#include "spi_link_block.h"
#include "spi_link_file_protocol.h"
#include "spi_link_file_batch_crc.h"
uint32_t crc16(const uint8_t *p, unsigned int n) { return swap_crc(p, n); }
uint32_t crc32(uint32_t crc, const uint8_t *p, unsigned int n) { return sfile_crc32(crc, p, n); }
uint64_t crc_pair(uint32_t crc, const uint8_t *p, unsigned int n, uint16_t frame)
{
    sfile10_data_checksums(p, n, &frame, &crc, 0);
    return ((uint64_t)crc << 16) | frame;
}
static struct sfile10_crc_cache cached_tables;
void *memcpy(void *dest, const void *src, unsigned int n)
{
    uint8_t *out = dest;
    const uint8_t *in = src;
    while(n--) *out++ = *in++;
    return dest;
}
uint64_t crc_pair_cached(uint32_t crc, const uint8_t *p, unsigned int n, uint16_t frame)
{
    static unsigned int ready;
    if(!ready) {
        sfile10_crc_cache_init(&cached_tables);
        ready = 1;
    }
    sfile10_data_checksums(p, n, &frame, &crc, &cached_tables);
    return ((uint64_t)crc << 16) | frame;
}
''', encoding='utf-8')
    elf_path = out / 'crc.elf'
    subprocess.run([str(GCC), '-mcpu=cortex-m4', '-mthumb', '-Os', '-Wall', '-Wextra',
                    '-Werror', '-nostdlib', '-Wl,-e,crc16', '-Wl,-Ttext=0x100000',
                    '-I', str(MAIN), str(source), '-o', str(elf_path)], check=True)
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(0x100000, 0x20000)
    uc.mem_map(0x20000000, 0x10000)
    with elf_path.open('rb') as f:
        elf = ELFFile(f)
        for section in elf.iter_sections():
            if section['sh_flags'] & 2 and section['sh_type'] != 'SHT_NOBITS':
                uc.mem_write(section['sh_addr'], section.data())
        symbols = {s.name: s['st_value'] for s in elf.get_section_by_name('.symtab').iter_symbols()}
    calls = 0

    def call(name, data, offset=0, crc=0xffffffff, frame=0xffff):
        nonlocal calls
        address = 0x20000100 + offset
        uc.mem_write(address, data)
        values = [address, len(data)] if name == 'crc16' else [crc, address, len(data), frame]
        for reg, value in zip([UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3], values):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, 0x2000f000)
        uc.reg_write(UC_ARM_REG_LR, 0x110001)
        uc.emu_start(symbols[name] | 1, 0x110000, count=2000000)
        assert uc.reg_read(UC_ARM_REG_PC) == 0x110000, 'CRC did not return'
        calls += 1
        result = uc.reg_read(UC_ARM_REG_R0)
        return result | (uc.reg_read(UC_ARM_REG_R1) << 32) if name.startswith('crc_pair') else result

    assert call('crc16', b'123456789') == 0x29b1
    assert call('crc32', b'123456789') ^ 0xffffffff == 0xcbf43926
    rng = random.Random(3085503)
    # All single-byte values, every frame-sized length, all four alignments,
    # non-default incremental state, and lengths around word/frame boundaries.
    cases = [bytes([i]) for i in range(256)]
    cases += [bytes(rng.randrange(256) for _ in range(n)) for n in range(513)]
    cases += [bytes([v]) * n for v in [0, 255] for n in [0, 16, 479, 480, 496, 510, 512, 1025]]
    cases += [bytes(rng.randrange(256) for _ in range(n)) for n in [513, 1023, 1024, 4097]]
    for data in cases:
        for offset in range(4):
            assert call('crc16', data, offset) == binascii.crc_hqx(data, 0xffff)
            initial = rng.getrandbits(32)
            expected = zlib.crc32(data, initial ^ 0xffffffff) ^ 0xffffffff
            assert call('crc32', data, offset, initial) == expected
            frame = rng.getrandbits(16)
            expected_pair = (expected << 16) | binascii.crc_hqx(data, frame)
            assert call('crc_pair', data, offset, initial, frame) == expected_pair
            assert call('crc_pair_cached', data, offset, initial, frame) == expected_pair
    data = bytes(rng.randrange(256) for _ in range(1025))
    for split in range(1026):
        partial = call('crc32', data[:split], split % 4)
        result = call('crc32', data[split:], (split + 1) % 4, partial)
        assert result ^ 0xffffffff == zlib.crc32(data)
    # Exact payload/continuation convention of the user's 3000-DATA benchmark.
    state = 0xffffffff
    reference = 0
    for index in range(3000):
        data = bytes((index ^ (index >> 8) ^ (i * 29)) & 255 for i in range(480))
        state = call('crc32', data, index % 4, state)
        reference = zlib.crc32(data, reference)
    assert state ^ 0xffffffff == reference == 0x7eb2f066
    report = dict(result='PASS', arm_calls=calls, payload_cases=len(cases),
                  split_positions=1026, benchmark_crc32=f'{reference:08x}', optimization='-Os')
    (out / 'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
