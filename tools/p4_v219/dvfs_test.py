"""Run the V219 SPI wrapper against simulated clock, vote, READY and transfer callbacks."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.local/epd_testlib'))
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP, UC_ARM_REG_R0
from elftools.elf.elffile import ELFFile

HARNESS = r'''
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <errno.h>
struct p4_work;
struct p4_io;
struct p4_record;
struct device { int n; };
struct spi_config { unsigned frequency, operation; };
static struct device dev;
static struct { unsigned pre_max, post_max; } s_ready_diag;
static unsigned fault, lock, vote, releases, consumed, calls, clocks, waits;
#define SFILE_HTTPS_HZ 4000000
#define SPI_OP_MODE_MASTER 1
#define SPI_MODE_CPOL 2
#define SPI_MODE_CPHA 4
#define SPI_WORD_SET(n) ((n) << 8)
#define CONFIG_SPI_2_NAME "SPI2"
#define FULL_WAKE_LOCK 1
#define DVFS_LEVEL_HIGH_PERFORMANCE 4
#define sfile_pair_mode 1
#define s_ready_faulted 0
#define device_get_binding(name) (fault == 1 ? NULL : &dev)
#define sys_wake_lock(n) (fault == 2 ? -2 : (lock++, 0))
#define sys_wake_unlock(n) ((void)--lock)
#define dvfs_set_level(level, name) (fault == 3 ? -3 : (vote++, 0))
#define dvfs_unset_level(level, name) (vote--, releases++, fault == 11 ? -11 : 0)
#define soc_freq_get_cpu_freq() (vote ? 186666666u : 32000000u)
#define swap_ready_begin() (fault == 4 ? -4 : 0)
#define swap_ready_boot_probe() (fault == 5 ? -5 : 0)
#define swap_ready_end(rc) ((rc) ? (rc) : fault == 10 ? -10 : 0)
#define swap_ready_consume() consumed++
#define swap_ready_wait_timeout(ptr, ms) (*(ptr) = ++waits * 30, fault == 7 ? -7 : 0)
#define spi_acts_spi2_circular_open(d,c) (fault == 6 ? -6 : 0)
#define spi_acts_spi2_circular_transfer(d,t,r) (fault == 8 ? -8 : 0)
#define spi_acts_spi2_circular_close(d) (fault == 9 ? -9 : 0)
#define spi_acts_spi2_circular_set_rate(d,h) 0
#define sfile10_read_clock(h,r,g) 0
#define k_cycle_get_32() (clocks += 320)
#define k_cyc_to_us_floor32(n) ((n)/32)
#define printk(...) (++calls)
#include "spi217.inc"
int verify(unsigned scenario)
{
    fault = scenario;
    int rc = p4_v217_bus_begin();
    if (fault >= 1 && fault <= 6) {
        if (!rc) return 1;
    } else {
        if (rc || !lock || !vote) return 2;
        rc = p4_v217_grant();
        if (!rc) rc = p4_v217_grant();
        if (!rc) rc = p4_v217_block(NULL, NULL);
        if (calls) return 3;
        if (p4_v217_bus_end(rc) != -(int)fault) return 4;
        if (speed219.before != 32000000 || speed219.enter != 186666666) return 5;
        if (fault == 7) {
            if (consumed || speed219.grants != 1 || speed219.blocks) return 6;
        } else if (consumed != 2 || speed219.grants != 2 || speed219.sum != 90 ||
                   speed219.peak != 60 || speed219.spi != 10 || speed219.blocks != 1) return 7;
    }
    if (lock) return 8;
    if (vote) return 9;
    if (releases != (fault == 0 || fault > 3)) return 10;
    if (calls != 2*releases) return 11;
    return 0;
}
'''


def test():
    gcc = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH']) / 'bin/arm-none-eabi-gcc.exe'
    with tempfile.TemporaryDirectory(dir=ROOT/'.local/v219') as tmp:
        tmp = Path(tmp)
        for stub in ('dvfs.h', 'soc.h', 'p4_upload.h'):
            (tmp/stub).touch()
        elf = tmp/'harness.elf'
        subprocess.run([gcc, '-x', 'c', '-', '-I', tmp, '-I', ROOT/'tools/p4_v217',
                        '-DP4_V219_DVFS=1', '-mthumb', '-mcpu=cortex-m33', '-Os',
                        '-ffunction-sections', '-fdata-sections', '-nostdlib',
                        '-Wl,--gc-sections,-e,verify,-Ttext=0x10000', '-lc', '-o', elf],
                       input=HARNESS.encode(), check=True)
        with elf.open('rb') as f:
            linked = ELFFile(f)
            for scenario in range(12):
                u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
                u.mem_map(0x10000, 0x100000)
                for seg in linked.iter_segments():
                    if seg['p_type'] == 'PT_LOAD' and seg['p_filesz']:
                        u.mem_write(seg['p_vaddr'], seg.data())
                u.reg_write(UC_ARM_REG_SP, 0x100000)
                u.reg_write(UC_ARM_REG_LR, 0xf0001)
                u.reg_write(UC_ARM_REG_R0, scenario)
                u.emu_start(linked['e_entry'] | 1, 0xf0000, count=100000)
                result = u.reg_read(UC_ARM_REG_R0)
                assert u.reg_read(UC_ARM_REG_PC) == 0xf0000 and not result, (scenario, result)
                print('PASS DVFS scenario', scenario)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    test()
