"""Offline checks for the two local reader builds. Requires pyelftools and Unicorn."""
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0


SDK = Path(__file__).resolve().parents[2] / "TAG_ZS3085E_241230"
OUTPUT = SDK / "application/bt_watch_no_psram/outdir"
BOARD = "ats3085e_dev_watch_ext_nor"
GPIO_SRC, RUN_SYSTEM, CARELESS, RUN_IN_NOR = 3, 1, 2, 1  # leopard/soc_sleep.h
GPIO_BASE = 0x40068000
PENDING_B = GPIO_BASE + 0x244
TP = 1 << (50 - 32)


def symbols(elf):
    return {s.name: s for s in elf.get_section_by_name(".symtab").iter_symbols()}


def contents(elf, symbol):
    section = elf.get_section(symbol["st_shndx"])
    offset = symbol["st_value"] - section["sh_addr"]
    return section.data()[offset:offset + symbol["st_size"]]


def check_gpio(elf, syms):
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.mem_map(GPIO_BASE, 4096)
    cpu.mem_map(0x2ff60000, 0x10000)
    code = elf.get_section_by_name("_SRAM_CODE_SECTION_NAME")
    cpu.mem_write(code["sh_addr"], code.data())
    cb, prep, link = struct.unpack("<III", contents(elf, syms["reader_wake"]))
    assert (cb, prep, link) == (syms["reader_gpio_wake"]["st_value"],
                                syms["reader_wake_prepare"]["st_value"], 0)
    writes = []
    cpu.hook_add(UC_HOOK_MEM_WRITE, lambda uc, op, addr, size, val, ctx:
                 writes.append((addr, size, val)))

    def call(func, src):
        stop = 0x2ff60000
        cpu.reg_write(UC_ARM_REG_R0, src)
        cpu.reg_write(UC_ARM_REG_LR, stop | 1)
        cpu.emu_start(func, stop, count=64)
        assert cpu.reg_read(UC_ARM_REG_PC) == stop
        return cpu.reg_read(UC_ARM_REG_R0)

    assert call(prep, GPIO_SRC) == RUN_IN_NOR and not writes
    for label, src, pending, result in [
        ("touch", GPIO_SRC, TP, RUN_SYSTEM),
        ("idle", GPIO_SRC, 0, CARELESS),
        ("other", GPIO_SRC, 1, CARELESS),
        ("simultaneous", GPIO_SRC, 0xffffffff, RUN_SYSTEM),
        ("non-GPIO", 0, TP, CARELESS),
    ]:
        # Inspect actual W1C writes. Unicorn itself treats MMIO as ordinary RAM.
        cpu.mem_write(PENDING_B, struct.pack("<I", pending))
        writes.clear()
        assert call(cb, src) == result, label
        assert writes == ([(PENDING_B, 4, TP)] if result == RUN_SYSTEM else []), label
        print(label, "rc", result, "W1C", writes)


def main():
    if not __debug__:
        raise RuntimeError("Run without -O to enable checks")
    with (OUTPUT / (BOARD + "_r14") / "zephyr/zephyr.elf").open("rb") as a, \
         (OUTPUT / (BOARD + "_r15") / "zephyr/zephyr.elf").open("rb") as b:
        old, new = ELFFile(a), ELFFile(b)
        before, after = symbols(old), symbols(new)
        for name in ("sensor_manager_enable", "__service_entry_sensor_service",
                     "sensor_hal_init", "sensor_dev_list", "stk8321_task", "qma6100_task",
                     "sensor_algo_init", "sensor_heap_mem", "sensor_heap", "alg_ram",
                     "hr_algo_init", "sensorsrv_stack_area", "sleep_fn", "heart_main_ui_proc",
                     "sport_main_ui_proc", "compass_ui_proc", "health_bp_ui_proc", "gps_ui_proc"):
            assert name in before and name not in after, name
        for name in ("tp_work_q_stack", "standby_thread_stack", "sys_work_q_stack",
                     "user_workq_stack", "btsrv_stack_area", "uisrv_stack_area",
                     "meidasrv_stack_area", "z_main_stack", "share_stack_area", "bat_work_stack"):
            assert before[name]["st_size"] == after[name]["st_size"], name
        table = contents(new, after["backup_regs_gpio"])
        assert table == contents(old, before["backup_regs_gpio"])
        pins = [(addr - GPIO_BASE) // 4 for addr, in struct.iter_unpack("<I", table)]
        assert not set(pins).intersection({18, 19, 54, 55, 56, 74})
        print("GPIO high-Z table unchanged", pins)
        icons = contents(old, before["pic_grp_ids"])
        assert contents(new, after["pic_grp_ids"]) == icons[:40] + icons[52:]
        assert after["s_main_scenes"]["st_size"] * 8 == before["s_main_scenes"]["st_size"] * 6
        check_gpio(new, after)
        for name in ("_image_ram_end", "_flash_used"):
            print(name, "saved bytes", before[name]["st_value"] - after[name]["st_value"])
        print("Reader ELF checks PASS")


if __name__ == "__main__":
    main()
