"""Verify a local W52 build. No flashing, serial access or network."""
import argparse
import csv
from hashlib import sha256
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib

from elftools.elf.elffile import ELFFile
from matrix import APP, BOARD, ROOT, OVERLAYS
sys.path.insert(0, str(ROOT/'tools'))
import epd_v193_verify as previous

GCC = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])/'bin'
SENSORS = '__init_sys_init_sensor_heap_init0 sensor_sleep_init _sensor_service_main_loop sensor_heap_mem sensorsrv_stack_area sensor_dev_list sensor_algo_init sensor_hal_init stk8321_task qma6100_task __service_entry_sensor_service'.split()


def package(target):
    previous.verify(target)
    stage = target/'_firmware'
    src = stage/'bin_orig'
    fw, = stage.glob('*.fw')
    data = fw.read_bytes()
    for pos, block in [(8, data[12:512]), (24, data[512:])]:
        assert struct.unpack_from('<I', data, pos)[0] == zlib.crc32(block)
    last = 512
    for i in range(9):
        name, start, size, crc = struct.unpack_from('<12s4xII4xI', data, 32+32*i)
        assert start >= last and start % 512 == 0 and size
        last = start+size
        print('ATF', name.rstrip(b'\0').decode(), start, size, '%08x' % crc)
    xml = stage/'firmware.xml'
    assert xml.read_bytes() == (APP/'boards'/BOARD/'firmware.xml').read_bytes()
    parts = ET.parse(xml).findall('./partitions/partition')
    product = (src/'product.ini').read_text().splitlines()
    assert [s for s in product if s and not s.startswith('swrite ')] == [
        'adfu_switch', 'baudrate = 2000000', 'payload = 32768', 'renew_flash_id 0',
        'sinit 0', 'serase 0x0 16384 0', 'verify_fw', 'clear_history', 'disconnect reboot']
    cfg = src/'config'
    item = ET.parse(cfg/'config.xml').find(".//config[@name='Factory_Settings']")
    assert item.get('cfg_id') == '0x03' and item.find("item[@name='Erase_Entire_Storage']").get('offs') == '2'
    flags = (cfg/'defcfg.bin').read_bytes()[int(item.get('offs'), 0):][:3]
    assert flags[2] == 0
    for name in ['syscfg.bin', 'usrcfg.bin']:
        assert struct.unpack_from('<HH', (cfg/name).read_bytes(), 12) == (16, 0)
    print('Factory Settings', list(flags), 'erase entire storage OFF, no overrides')
    assert not any('udisk' in x.read_text('utf8', 'replace').lower() for x in src.glob('*.cfg'))
    writes = set()
    expected = bytearray(b'\xff'*0x2000000)
    for p in parts:
        name = p.findtext('file_name')
        start = int(p.findtext('address'), 0)
        end = start+int(p.findtext('size'), 0)
        if name == 'app.bin':
            assert (start, end) == (0x24000, 0x1c9000)
        if name == 'udisk.bin':
            assert (start, end) == (0xbe0000, 0x1000000)
        if name and p.findtext('enable_dfu') == 'true':
            length = (src/name).stat().st_size
            assert int(p.findtext('file_address'), 0) == start and 0 < length <= end-start and end <= 0xbe0000
            writes.add('swrite 0x%08x 0 %s' % (start, name))
            print('WRITE', name, hex(start), length, hex(start+length), 'limit', hex(end))
        if p.findtext('enable_raw') == 'true' and p.findtext('storage_id') == '0':
            buf = (stage/'bin'/name).read_bytes()
            if name == 'app.bin':
                # build_firmware.py file_link adds KSDFS before raw export.
                # build.py subsequently repacks app.bin in the staging tree.
                assert 'SYS_SDFS="ksdfs.bin";' in (src/'fw_maker.cfg').read_text()
                assert buf == (src/name).read_bytes()
                buf += (stage/'bin/ksdfs.bin').read_bytes()
                print('RAW app with KSDFS', len(buf), 'end', hex(start+len(buf)))
            assert start+len(buf) <= end <= 0xbe0000
            expected[start:start+len(buf)] = buf
    assert len(writes) == len([s for s in product if s.startswith('swrite ')]) == 9
    assert writes.issubset(product)
    raw, = stage.glob('*_raw.bin')
    assert raw.read_bytes() == expected
    print('PASS RAW', len(expected), 'all bytes; UDISK blank, no DFU/OTA/raw write')
    print('PASS candidate', fw.name, len(data), sha256(data).hexdigest())


def commands(elf, symbols):
    def read(addr, size):
        elf.stream.seek(next(elf.address_offsets(addr, size)))
        return elf.stream.read(size)

    def lookup(addr, key):
        tag, ptr = struct.unpack('<II', read(addr, 8))
        assert tag == 0
        for i in range(128):
            n, _, sub, handler, argc, opt = struct.unpack('<4I2B2x', read(ptr+20*i, 20))
            if not n:
                break
            if read(n, len(key)+1) == key.encode()+b'\0':
                return sub, handler, argc, opt
        raise LookupError(key)

    for root, key, fn, argc in [('app', 'p4local', 'shell_p4local', 1),
                               ('app', 'p4uploadfile', 'shell_p4uploadfile', 0),
                               ('epd', 'status', 'cmd_status', 1), ('epd', 'init', 'cmd_init', 1),
                               ('dbg', 'kheap', 'shell_cmd_khead_dump', 0),
                               ('dbg', 'show_stack', 'shell_show_stack', 0)]:
        ptr = lookup(symbols['shell_cmd_'+root]['st_value'], root)[0]
        assert lookup(ptr, key)[1:] == (symbols[fn]['st_value'], argc, 0)
        print('PASS shell', root, key, fn, argc)


def audit(target, label):
    z = target/'zephyr'
    cache = (target/'CMakeCache.txt').read_text('utf8')
    ninja = (target/'build.ninja').read_text('utf8')
    config = set((z/'.config').read_text('utf8').splitlines())
    link = (z/'zephyr.map').read_text('utf8', 'replace')
    assert 'CMAKE_HOME_DIRECTORY:INTERNAL='+APP.as_posix() in cache
    assert 'CACHED_BOARD:STRING='+BOARD in cache
    assert (APP/'src/main/system_app_main.c').as_posix() in ninja.replace('$:', ':')
    assert '-Os' in ninja
    if label == 'w52':
        for token in ['P4_W52_TRIM:BOOL=ON', 'P4_READER:BOOL=ON', 'P4_LOCAL_UPLOAD:BOOL=ON',
                      'P4_R14_DIAG:BOOL=OFF', 'P4_R15_TRIM:BOOL=OFF', 'EPD_UTF8_TRIAL:BOOL=OFF',
                      'OVERLAY_CONFIG:UNINITIALIZED='+OVERLAYS]:
            assert token in cache, token
        for unit in ['system_app_shell.c', 'p4_upload.c']:
            rule = ninja.split('/'+unit+'.obj:', 1)[1].split('\n\n')[0]
            for flag in ['P4_FILE10_DATA_HZ=8000000u', 'P4_FILE10_PACKED_REAL=1', 'P4_FILE10_PUT=1',
                         'P4_LOCAL_DEVICE_KEY=1', 'P4_READER=1', 'SPI_LINK_BOOT_SYNC=1']:
                assert '-D'+flag in rule, flag
            assert not re.search(r'-DP4_(R14_DIAG|R15_TRIM|LOCAL_FAULT_TEST)=1', rule)
        for opt in ('P4_W52_TRIM SENSOR I2C GPIO BT_BAS BLUETOOTH AUDIO POWER_SUPPLY DMA '
                    'ACTS_BATTERY_SUPPORT_CHARGER_NTC USB_MASS_STORAGE RTC_ACTS').split():
            assert 'CONFIG_'+opt+'=y' in config, opt
        for line in (APP/'p4_watch_sensors_off.conf').read_text().splitlines()+['CONFIG_LVGL=n','CONFIG_UI_MANAGER=n']:
            if line.endswith('=n'):
                assert line[:-1]+'y' not in config
        assert b'P4_V2_0 V2.0.7 W52' in (z/'zephyr.bin').read_bytes()
    with (z/'zephyr.elf').open('rb') as f:
        elf = ELFFile(f)
        entries = list(elf.get_section_by_name('.symtab').iter_symbols())
        syms = {s.name: s for s in entries}
        size = lambda k: syms[k]['st_size'] if k in syms else 0
        sections = {s.name: s['sh_size'] for s in elf.iter_sections()}
        if label == 'w52':
            commands(elf, syms)
            for symbol in ('p4_upload_run p4_sha_se_lock spi_acts_spi2_circular_transfer '
                           'epd_ui_woke audio_record_create audio_record_start audio_record_read '
                           'bat_charge_NTC_proc spi_acts_config_2 p4_local_read').split():
                assert symbol in syms and symbol in link, symbol
            assert not any(n.startswith(('p206_', 'mbedtls_', 'p4_r14_', 'reader_gpio_wake')) for n in syms)
            assert size('p4_local_spec') == 3073
        assert ('shell_p4local' in syms) == (label == 'w52')
        assert ('shell_p4uploadfile' in syms) == (label != 'standard')
        if label in ('base', 'original', 'trim', 'w52'):
            for name in SENSORS:
                assert (name in syms) == (label in ('base', 'original')), name
            assert size('epd_txt_frame') == 52272 and size('pdf_work') == 60000
            assert 'CONFIG_SENSOR_HR_HX3605=y' not in config
            f.seek(next(elf.address_offsets(syms['backup_regs_gpio']['st_value'], 24)))
            assert struct.unpack('<6I', f.read(24)) == tuple(0x40068000+4*n for n in (25, 50, 57, 58, 51, 52))
            for seg in ('FUNC', 'DATA', 'BSS'):
                assert ('_SENSOR_'+seg+'_SECTION_NAME' in sections) == (label in ('base','original'))
            print(label, 'sensor services and init table checked, sleep GPIO 25 50 57 58 51 52')
        if label == 'standard':
            assert not {'CONFIG_EPD_SPI3=y', 'CONFIG_P4_W52_TRIM=y','CONFIG_P4_R15_TRIM=y'} & config
        for n in ('_image_ram_end', '_flash_used'):
            assert int(re.search(r'(0x\w+)\s+'+n+r' =', link)[1], 16) == syms[n]['st_value']
        flash = syms['_flash_used']['st_value']
        ram = syms['_image_ram_end']['st_value']
        stacks = sorted((s.name, s['st_size']) for s in entries if s['st_info']['type']=='STT_OBJECT'
                        and 'stack' in s.name and s['st_size'] >= 256)
        job = 0
        if 'shell_p4uploadfile' in syms:
            asm = subprocess.check_output([GCC/'arm-none-eabi-objdump.exe', '-d',
                                           '--disassemble=shell_p4uploadfile', z/'zephyr.elf']).decode()
            job = int(re.search(r'movw\s+r1, #(8\d{3})[^\n]*\n(?:[^\n]*\n)?[^\n]*<k_heap_alloc>', asm)[1])
        binfile = z/'zephyr.bin'
        assert binfile.stat().st_size == flash
        with tempfile.TemporaryDirectory(dir=target) as tmp:
            dest = Path(tmp)/'check.bin'
            subprocess.run([GCC/'arm-none-eabi-objcopy.exe', '--gap-fill', '0xff', '--output-target=binary',
                            '--remove-section=.comment', '--remove-section=COMMON', '--remove-section=.eh_frame',
                            z/'zephyr.elf', dest], check=True)
            assert dest.read_bytes() == binfile.read_bytes()
        for path in [target/'CMakeCache.txt', target/'build.ninja', z/'.config', z/'zephyr.map', z/'zephyr.elf', binfile]:
            print(label, path.name, path.stat().st_size, sha256(path.read_bytes()).hexdigest())
        return dict(profile=label, flash=flash, flash_free=0x1e0000-flash, app_free_unpacked=0x1a5000-flash,
                    sram=ram-0x2ff60400, end=hex(ram), tail=0x30044000-ram, bss=sections['bss'],
                    noinit=sections['noinit'], share=sections['_SHARE_RAM_BSS_SECTION_NAME'],
                    spi_cache=sections['_SRAM_SLEEP_SHUTDOWN_SECTION_NAME'], newlib=size('heap_base'),
                    pool=size('sys_pool_buffer'), kernel=size('kheap__system_heap'), shell=size('shell_uart_stack'),
                    worker=size('_k_thread_stack_epd_worker'), sensors=size('sensor_heap_mem'),
                    service=size('sensorsrv_stack_area'), job=job, spec=size('p4_local_spec'),
                    sensor_code=sections.get('_SENSOR_FUNC_SECTION_NAME', 0),
                    sensor_data=sections.get('_SENSOR_DATA_SECTION_NAME', 0),
                    sensor_bss=sections.get('_SENSOR_BSS_SECTION_NAME', 0),
                    stacks=' '.join('%s=%d'%s for s in stacks))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--matrix', type=Path)
    parser.add_argument('--base', type=Path)
    parser.add_argument('--replay', action='store_true')
    args = parser.parse_args()
    target = args.output/'w52'
    targets = {'w52': target}
    if args.base:
        targets['base'] = args.base
    if args.matrix:
        targets.update(original=args.output/'w52-original', trim=args.matrix/'trim',
                       legacy=args.output/'legacy', normal=args.output/'normal', standard=args.matrix/'standard',
                       r14=args.matrix/(BOARD+'_r14'), r15=args.matrix/(BOARD+'_r15'))
    rows = [audit(folder, name) for name, folder in targets.items()]
    package(target)
    with (args.output/'memory.csv').open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    if args.replay:
        for script, opts in [('wake', []), ('reader', []), ('reader', ['--smoke']), ('transfer', [])]:
            subprocess.run([sys.executable, '-B', Path(__file__).with_name(script+'.py'), target, *opts], check=True)
