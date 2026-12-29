"""Keyless W52 integration build and ELF inspection. No packaging or hardware access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from configure import APP, ROOT, OUT, SDK, inputs
from audit import ELFFile, check_tables, tables
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_MCLASS, UC_MODE_THUMB
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_SP

BT = SDK/'framework/bluetooth'
SRC = BT/'bt_manager/ancs_ams/ams_service.c'
HERE = Path(__file__).resolve().parent
ARCHIVE = OUT/'ams'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    paths = [BT/'Kconfig', SRC, HERE/'ams.conf', APP/'src/main/spi_link_file_host.h',
             APP/'src/main/p4_upload.h', ROOT/'tools/p4_v217/spi217.inc']
    return inputs(True)+''.join(f'{sha(p)}  {p.relative_to(ROOT).as_posix()}\n' for p in paths)


def build(out, jobs):
    """Use a dedicated Kconfig fragment on top of the V222 offline profile."""
    out.mkdir(exist_ok=False, parents=True)
    before = sources()
    (out/'inputs.sha256').write_text(before, encoding='utf-8')
    py = Path(sys.executable).parent
    env = {k:v for k,v in os.environ.items() if not k.startswith('P4_')
           and k not in {'OVERLAY_CONFIG','CONF_FILE','EXTRA_CONF_FILE','CMAKE_ARGS'}}
    paths = [py, py/'Scripts', Path(env['GNUARMEMB_TOOLCHAIN_PATH'])/'bin',
             *map(Path,env['PATH'].split(os.pathsep))]
    env.update(ZEPHYR_BASE=str(SDK/'zephyr'), ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',
               PYTHONUTF8='1', SOURCE_DATE_EPOCH='1798452951', CCACHE_DIR=str(out/'ccache'),
               PATH=os.pathsep.join(str(p) for p in paths if not (p/'sh.exe').exists()))
    cmake = py/'Scripts/cmake.exe'
    overlay = ['epd_se0390nqz02.conf','epd_se0368nqw52.conf','epd_v193_w52.conf',
               (HERE/'product.conf').as_posix(), (HERE/'ams.conf').as_posix()]
    flags = ['LOCAL_UPLOAD','W52_TRIM','READER','ATS_TLS','V217','V220_RECOVERY','V222_RESTRICT_SHELL']
    configure = [cmake, '-G', 'MinGW Makefiles', '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
                 '-DUSE_CCACHE=OFF', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP,
                 '-DBOARD=ats3085e_dev_watch_ext_nor', '-DEPD_UTF8_TRIAL=OFF',
                 '-DOVERLAY_CONFIG='+';'.join(overlay), *('-DP4_'+key+'=ON' for key in flags),
                 '-DP4_V217_LIVE=OFF','-B',out,'-DUSER_CACHE_DIR='+str(out/'cache')]
    with (out/'build.log').open('xb') as f:
        for cmd in [configure, [cmake, '--build', out, '-j', str(jobs)]]:
            subprocess.run(cmd, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT, check=True)
    assert before == sources(), 'source changed while building'


def simulate(elf, symbols):
    """Execute the linked AMS reset, then trace only the SDK's existing USB work item."""
    cpu = Uc(UC_ARCH_ARM, UC_MODE_MCLASS | UC_MODE_THUMB)
    cpu.mem_map(0x10000000, 0x200000)
    cpu.mem_map(0x2ff00000, 0x200000)
    cpu.reg_write(UC_ARM_REG_SP, 0x300ff000)

    def load(name):
        start = symbols[name]['st_value'] & ~1
        size = symbols[name]['st_size']
        elf.stream.seek(next(elf.address_offsets(start, size)))
        cpu.mem_write(start, elf.stream.read(size))
        return start | 1

    flags = ['ams_read_pending_flag','ams_write_pending_flag',
             'ams_gatt_subscribe_entity_update','ams_gatt_subscribe_entity_init']
    for name in flags:
        assert symbols[name]['st_size'] == 1
        cpu.mem_write(symbols[name]['st_value'], b'\x01')
    stop = 0x101f0000
    cpu.reg_write(UC_ARM_REG_LR, stop | 1)
    cpu.emu_start(load('ams_service_data_init'), stop, count=64)
    assert cpu.reg_read(UC_ARM_REG_PC) == stop
    for name in flags:
        assert cpu.mem_read(symbols[name]['st_value'], 1) == b'\0'
    # Halt before either hardware-dependent call. Model only USB exit returning.
    stop = symbols['usb_mass_storage_exit']['st_value'] & ~1
    cpu.emu_start(load('switch_to_adfu_work_handler'), stop, count=64)
    assert cpu.reg_read(UC_ARM_REG_PC) == stop
    cpu.reg_write(UC_ARM_REG_R0, 0)
    stop = symbols['sys_pm_reboot']['st_value'] & ~1
    cpu.emu_start(cpu.reg_read(UC_ARM_REG_LR), stop, count=64)
    assert cpu.reg_read(UC_ARM_REG_PC) == stop and cpu.reg_read(UC_ARM_REG_R0) == 0x100
    return dict(ams_cleared=flags, usb_work_item=['usb_mass_storage_exit (modeled)',
                                                'sys_pm_reboot(0x100) (stopped before call)'])


def service_code(out):
    """Compare all public service functions before garbage collection by the linker."""
    obj, = (out/'CMakeFiles/app.dir').rglob('ams_service.c.obj')
    with obj.open('rb') as f:
        elf = ELFFile(f)
        result = {}
        for s in elf.get_section_by_name('.symtab').iter_symbols():
            index = s['st_shndx']
            if (s['st_info']['bind'] == 'STB_GLOBAL' and s['st_info']['type'] == 'STT_FUNC'
                    and isinstance(index, int)):
                code = elf.get_section(index)
                assert code.name == '.text.'+s.name and code.data_size >= s['st_size'] > 0
                result[s.name] = hashlib.sha256(code.data()).hexdigest()
    assert len(result) == 8
    return result


def review(out):
    product = out.name == 'product'
    assert (out/'inputs.sha256').read_text('utf-8') == (sources() if product else inputs())
    cache = set((out/'CMakeCache.txt').read_text('utf-8').splitlines())
    assert 'CMAKE_HOME_DIRECTORY:INTERNAL='+APP.as_posix() in cache
    assert {'P4_V217_LIVE:BOOL=OFF','P4_V220_RECOVERY:BOOL=ON','P4_W52_TRIM:BOOL=ON',
            'P4_V222_RESTRICT_SHELL:BOOL='+('ON' if product else 'OFF')} <= cache
    commands = {Path(r['file']).resolve():r['command'] for r in
                json.loads((out/'compile_commands.json').read_text('utf-8'))}
    assert SRC in commands
    for file in (SRC, APP/'src/main/system_app_shell.c', APP/'src/main/p4_upload.c'):
        assert ('-DP4_V222_RESTRICT_SHELL=1' in commands[file]) == product
    z = out/'zephyr'
    config = set((z/'.config').read_text('utf-8').splitlines())
    assert {'CONFIG_BT_ANCS_AMS=y','CONFIG_BT_BAS=y','CONFIG_CONNECT_ANCSAMS_AFTER_ENC=y',
            'CONFIG_AUDIO=y','CONFIG_EPD_W52_READER=y','CONFIG_CARD_READER_APP=y',
            'CONFIG_USB_MASS_STORAGE=y','CONFIG_MASS_STORAGE_SWITCH_TO_ADFU=y',
            'CONFIG_STACK_SENTINEL=y','CONFIG_THREAD_STACK_INFO=y'} <= config
    for opt in ('BT_AMS_SHELL','SHELL_DBG','DEVMEM_SHELL','HCI_DATA_LOG'):
        assert ('CONFIG_'+opt+'=y' in config) == (not product), opt
    path = z/'zephyr.elf'
    with path.open('rb') as f:
        elf = ELFFile(f)
        sym = {s.name:s for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
        t = tables(elf, sym)
        check_tables(t, sym, product, False)
        debug = {'shell_cmd_amp','cmd_write_remote_cmd','cmd_write_entity_attr','cmd_read_entity_attr',
                 'cmd_write_entity_update','cmd_show_info'}
        if product:
            assert set(t['roots']) == {'app','clear','epd','help','resize','shell'}
            assert not debug & sym.keys()
        else:
            assert {'amp','dbg','devmem'} <= t['roots'].keys() and debug <= sym.keys()
        required = {'bt_manager_init','bt_manager_ble_ancs_ams_handle','ams_service_data_init',
                    'ble_ancs_ams_init','ble_ancs_ams_event_handle','ble_ancs_ams_discover_work_callback',
                    'config_ams_entity_update_notifications','config_ams_remote_cmd_notifications',
                    'ams_write_entity_update','ble_ancs_ams_notifications','ble_ancs_ams_notify_playback_pos',
                    'configure_ancs_notifications','ancs_service_data_init','usb_mass_storage_init',
                    'audio_record_create','p4_upload_run','p4_v217_upload','p4_tls_request','epd_native_pdf'}
        assert required <= sym.keys(), required - sym.keys()
        code = service_code(out)
        discarded = sorted(code.keys()-sym.keys())
        expected = ['ams_read_entity_attr','ams_show_info','ams_write_entity_attr','ams_write_remote_command']
        assert discarded == (expected if product else [])
        assert 'ble_get_ams_status' not in sym
        assert 'p4_local_key' not in sym
        assert sym['shell_uart_stack']['st_size'] == (4096 if product else 2048)
        trace = simulate(elf, sym)
    memory = {}
    for region, used, size, unit in re.findall(
            r'^\s*(FLASH|SRAM|SHARE_RAM):\s+(\d+) B\s+(\d+) (B|KB)\s+',
            (out/'build.log').read_text('utf-8', errors='replace'), re.M):
        memory[region] = int(size)*(1024 if unit == 'KB' else 1) - int(used)
    assert len(memory) == 3 and min(memory.values()) > 0
    return dict(scope='keyless_offline_only', elf=sha(path), config=sha(z/'.config'), memory_free_B=memory,
                commands={name:sorted(entries) for name,entries in t.items()},
                retained=sorted(required), service_sections=code, discarded=discarded, trace=trace)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ARCHIVE)
    parser.add_argument('--jobs', type=int, default=6)
    parser.add_argument('action', choices=['build','audit'])
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    dest = args.out.resolve()
    if args.action == 'build':
        build(dest/'product', args.jobs)
    else:
        results = {name:review(dest/name) for name in ('default','product')}
        assert results['default']['service_sections'] == results['product']['service_sections']
        with (dest/'review.json').open('x',encoding='utf-8') as f:
            json.dump(results, f, indent=2)
            f.write('\n')
        for name, result in results.items():
            print('PASS',name,result['commands']['roots'],result['memory_free_B'])
