"""Verify a local L26 build. No flashing, serial access or network."""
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
from build import APP, BOARD, ROOT
import json
m=json.loads(Path(__file__).with_name("manifest.json").read_text())
boot=("P4V210 BOOT A pair="+m["pair"]+" build="+m["A"]+" v=210 plan=1 !").encode()

GCC = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])/'bin'
SENSORS = '__init_sys_init_sensor_heap_init0 sensor_sleep_init _sensor_service_main_loop sensor_heap_mem sensorsrv_stack_area sensor_dev_list sensor_algo_init sensor_hal_init stk8321_task qma6100_task __service_entry_sensor_service'.split()


def package(target):
    stage = target / "_firmware"
    source = stage / "bin_orig"
    firmware, = stage.glob("*.fw")
    data = firmware.read_bytes()
    assert data[:8] == b"ACTTEST0" and struct.unpack_from("<I", data, 20)[0] == len(data)
    expected = {"upgrade.fw", "acttest.ap", "atttest.bin", "att_adfu.bin", "config.txt",
                "config.xml", "resource.zip", "SutPatch.bin", "fonts.bin"}
    for i in range(data[12]):
        name, start, size, crc = struct.unpack_from("<12s4xII4xI", data, 32 + 32 * i)
        name = name.rstrip(b"\0").decode()
        expected.remove(name)
        payload = data[start:start + size]
        assert len(payload) == size and zlib.crc32(payload) == crc, name
        folder = source if name == "fonts.bin" else source / "ATT"
        assert payload == (folder / name).read_bytes(), name
    assert not expected, expected

    parts = ET.parse(stage / "firmware.xml").findall("./partitions/partition")
    disk, = (p for p in parts if p.findtext("name") == "udisk")
    limit = int(disk.findtext("address"), 16)
    assert limit == 0xbe0000
    assert all(disk.findtext(f"enable_{k}") == "false" for k in ("dfu", "raw", "ota"))
    maker = (source / "fw_maker.cfg").read_text()
    product = (source / "product.ini").read_text()
    writes = [(n, int(a, 16)) for n, a in re.findall(r'^WFILE="([^"]+)",(0x[\da-f]+);', maker, re.M)]
    direct = [(n, int(a, 16)) for a, n in re.findall(r"^swrite (0x[\da-f]+) 0 (\S+)$", product, re.M)]
    assert len(writes) == maker.count("WFILE=") and len(direct) == product.count("swrite ")
    assert set(direct) == set(writes) | {("fonts.bin", 0x400000)}
    assert re.findall(r"^serase .+$", product, re.M) == ["serase 0x0 16384 0"]
    assert "udisk.bin" not in maker + product and ("app.bin", 0x24000) in writes
    for name, addr in direct:
        part, = (p for p in parts if p.findtext("file_name") == name
                 and int(p.findtext("file_address"), 16) == addr)
        end = int(part.findtext("address"), 16) + int(part.findtext("size"), 16)
        assert addr + (source / name).stat().st_size <= min(limit, end), name

    packed = (source / "app.bin").read_bytes()
    linked = (target / "zephyr/zephyr.bin").read_bytes()
    assert boot in packed
    assert linked[64:] == packed[64:len(linked)] and len(linked) <= len(packed) <= len(linked) + 512
    raw, = stage.glob("*_raw.bin")
    with raw.open("rb") as f:
        f.seek(0x24000)
        assert f.read(len(packed)) == packed
    assert writes==[('mbrec.bin',0),('param.bin',0x1000),('recovery.bin',0x4000),('app.bin',0x24000),
                    ('sdfs.bin',0x1db000),('nvram.bin',0x1eb000),('res.bin',0x200000),('sdfs_k.bin',0xa40000)]
    assert len(writes)==8 and data[12]==9
    assert packed[:8]==b'ACTHHTCA' and len(linked)==512+struct.unpack_from('<I',packed,24)[0]
    assert not any(packed[len(linked):])
    assert sum(struct.unpack('<128I',packed[:512])) & 0xffffffff == 0xffffffff
    checksum=struct.unpack_from('<I',packed,28)[0]
    assert (sum(struct.unpack('<%dI'%((len(linked)-512)//4),linked[512:]))+checksum)&0xffffffff==0xffffffff
    assert (stage/'bin/ksdfs.bin').stat().st_size==128
    print('ELF BIN header and image checksums, ATF nine members, eight WFILE PASS')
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

    ptr=lookup(symbols['shell_cmd_app']['st_value'],'app')[0]
    assert lookup(ptr,'p4spibench')[1:]==(symbols['p210_command']['st_value'],2,0)
    assert read(symbols['shell_diag_cmds']['st_value']+20,20)==bytes(20)
    assert struct.unpack('<I',read(symbols['uart_acts_config_0']['st_value']+16,4))[0]==2000000
    print('PASS UART0 2000000 app p4spibench mandatory=2 optional=0')

def audit(target):
    z = target/'zephyr'
    cache = (target/'CMakeCache.txt').read_text('utf8')
    db=json.loads((target/'compile_commands.json').read_text('utf8'))
    commands_db='\n'.join(x['command'].replace('\\','/') for x in db)
    config = set((z/'.config').read_text('utf8').splitlines())
    link = (z/'zephyr.map').read_text('utf8','replace')
    assert 'CMAKE_HOME_DIRECTORY:INTERNAL='+APP.as_posix() in cache
    assert 'CACHED_BOARD:STRING='+BOARD in cache
    for flag in ('P4_SPI_BENCH:BOOL=ON','P4_LOCAL_UPLOAD:BOOL=OFF','P4_READER:BOOL=OFF',
                 'P4_W52_TRIM:BOOL=OFF','EPD_UTF8_TRIAL:BOOL=OFF'):
        assert flag in cache, flag
    assert not list(target.rglob('p4_local_key.h'))
    for bad in ('p4_local_key.h','P4_DEVICE_KEY_FILE:', 'P4_BUNDLE_DIR:', 'P4_LOCAL_DEVICE_KEY=1',
                'p4_upload.c.obj','p4_fixture.c','system_app_shell.c.obj','epd_se0390nqz02_shell.c.obj',
                'tools/p4_v208/bench.c.obj','P4_READER=1','tools/p4_v209/','test_identity.h','tools/p4_v206/'):
        assert bad not in cache+commands_db+link,bad
    for opt in ('P4_TLS_BENCH P4_W52_TRIM SPI_ACTS SE DMA LONG_FILE_NAME SOC_NO_PSRAM SYS_WAKELOCK TASK_WDT '
                'EPD_W52_READER EPD_SE0368NQW52 GPIO BLUETOOTH BT_BAS AUDIO DVFS POWER_SUPPLY '
                'ACTS_BATTERY_SUPPORT_CHARGER_NTC USB_MASS_STORAGE FILE_SYSTEM RTC_ACTS '
                'STACK_SENTINEL INIT_STACKS THREAD_STACK_INFO SHELL_BACKEND_SERIAL').split():
        assert 'CONFIG_'+opt+'=y' in config,opt
    for opt in ('FS_FATFS_MOUNT_MKFS FS_FATFS_MKFS AES_ACTS CACHE_MANAGEMENT INPUT_DEV_ACTS_TP_KEY '
                'LVGL UI_MANAGER EPD_PDF_SHELF_BOOT CFG_DRV').split():
        assert 'CONFIG_'+opt+'=y' not in config,opt
    for line in (APP/'p4_watch_sensors_off.conf').read_text().splitlines():
        if line.endswith('=n'): assert line[:-1]+'y' not in config
    for token in ['CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC=32000000','CONFIG_PSRAM_SIZE=0',
                  'CONFIG_UART_SHELL_ON_DEV_NAME="UART_0"','CONFIG_UART_CONSOLE_ON_DEV_NAME="UART_0"']:
        assert token in config
    assert (ROOT/'tools/p4_v210/host.c').as_posix() in commands_db
    assert 'SPI_LINK_BOOT_SYNC=1' in commands_db and 'P4_SPI_BENCH=1' in commands_db
    for unit in ['crypto' ,'arena','session']:
        assert (ROOT/('tools/p4_v208/'+unit+'.c')).as_posix() in commands_db
    assert (APP/'src/main/system_app_main.c').as_posix() in commands_db
    assert (ROOT/'TAG_ZS3085E_241230/zephyr/drivers/se/aes.c').as_posix() in commands_db
    for unit in ('host','crypto','arena','session','aes','gcm','ssl_cli','ssl_srv','ssl_msg','ssl_tls'):
        rules=[x['command'].replace('\\','/') for x in db if x['output'].startswith('CMakeFiles/app.dir/') and x['file'].endswith('/'+unit+'.c')]
        assert len(rules)==(2 if unit=='aes' else 1),unit
        for rule in rules:
            assert '-Os' in rule and '-fstack-usage' in rule
            if 'drivers/se/aes.c' in rule: assert 'CONFIG_AES_DMA=1' in rule
            else: assert 'tls208.h' in rule and 'MBEDTLS_CONFIG_FILE' in rule
            if unit.startswith('ssl_'): assert 'limits208.h' in rule
        files=list(target.rglob(unit+'.c.su'))
        assert len(files)==len(rules) and all(f.stat().st_size for f in files)
    print('PASS fresh CMake, GNU Make, .config, TLS scope, stack usage and exclusion checks')
    blob = (z/'zephyr.bin').read_bytes()
    for marker in [boot,boot.replace(b'BOOT',b'READY'),b'l24.invalid',b'p4spibench',b'P4V210 BEGIN A',b'P4V210 END A',b'rawRef',b'tlsRef']:
        assert marker in blob,marker
    for marker in [b'p4tlsbench',b'p4tcpbench',b'P4V209',b'wanForward',b'p4large35.m4a',b'P4V208', b'p4upload',b'p4local',b'https://',b'PUT /',b'Authorization:',b'SPI_LINK_BOOT_SYNC',
                   b'BEGIN PRIVATE KEY',b'private key: ',b'dhkey: ',b'V2.0.7 W52']:
        assert marker not in blob
    for url in re.findall(rb'http://[ -~]+',blob):
        assert url.startswith((b'http://www.idpf.org/',b'http://ns.adobe.com/',b'http://www.w3.org/'))
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        dest=Path(tmp)/'copy.bin'
        subprocess.run([GCC/'arm-none-eabi-objcopy.exe','--gap-fill','0xff','--output-target=binary',
                        '--remove-section=.comment','--remove-section=COMMON','--remove-section=.eh_frame',
                        z/'zephyr.elf',dest],check=True)
        assert dest.read_bytes()==blob
    with (z/'zephyr.elf').open('rb') as f:
        elf=ELFFile(f)
        entries=list(elf.get_section_by_name('.symtab').iter_symbols())
        syms={s.name:s for s in entries}
        commands(elf,syms)
        for name in SENSORS+["p208_nor","mbedtls_pk_parse_key"]+('f_mkfs shell_cmd_epd p4_upload_run p4_sha_se_lock shell_p4local '
                           'shell_p4uploadfile p4_local_spec p4_local_key').split():
            assert name not in syms,name
        for name in ('mbedtls_x509_crt_verify_restartable mbedtls_ssl_get_verify_result mbedtls_platform_gmtime_r '
                     'p208_time se_lock se_trng_process aes_cypher p208_ctr epd_ui_woke epd_reader_shutdown '
                     'bt_manager_init audio_record_create audio_record_read audio_record_start '
                     'bat_charge_NTC_proc usb_mass_storage_init usb_mass_storage_ejected usb_mass_storage_thread').split():
            assert sum(s.name==name for s in entries)==1 and name in link,name
        flash=syms['_flash_used']['st_value']
        end=syms['_image_ram_end']['st_value']
        assert flash==len(blob) and 0x30044000-end>=8192 and end-0x2ff60400>=770329
        share=syms['__share_ram_end']['st_value']
        assert share<=0x2ff1ffff
        print('share_ram end',hex(share),'tail',0x2ff1ffff-share)
        print('Flash',flash,'SRAM',end-0x2ff60400,'end',hex(end),'tail',0x30044000-end)
        sizes=dict(client_pool=49152,peer_pool=49152,product=9728,slots=8352,source=16384,
                   frames=10240,input=1024,output=1024,_k_thread_stack_p210_worker=8192,
                   heap_base=98304,sys_pool_buffer=18432,
                   kheap__system_heap=2560,shell_uart_stack=2048,_k_thread_stack_epd_worker=12288,
                   epd_txt_frame=52272,pdf_work=60000,side=1904)
        for name,size in sizes.items():
            item,=[s for s in entries if s.name==name and s['st_size']==size]
            addr=item['st_value']
            assert 0x2ff60400<=addr<addr+size<=end
            if name in ('input','output','frames'): assert addr%64==0
            print('RAM',name,hex(addr),size)
    asm=subprocess.check_output([GCC/'arm-none-eabi-objdump.exe','-d',z/'zephyr.elf']).decode('utf8','replace')
    caller=''
    edges=set()
    for line in asm.splitlines():
        if line.endswith('>:'): caller=line.split('<')[-1][:-2]
        callee=re.search(r'\b(?:bl(?:\.w)?|b\.w)\s+\w+ <(\w+)>',line)
        if callee: edges.add((caller,callee[1]))
    for name in ('p210_boot spi_acts_spi2_circular_open spi_acts_spi2_circular_transfer spi_acts_spi2_circular_set_rate p210_record p208_ready p208_seed p208_session p208_ctr p208_backend aes_cypher '
                 'mbedtls_ssl_handshake_step mbedtls_ecp_gen_key mbedtls_x509write_crt_der '
                 'mbedtls_ssl_write mbedtls_gcm_update').split():
        paths=sorted(c for c,d in edges if d==name)
        assert paths,name
        print('CALL',','.join(paths),'->',name)
    for caller in ['mbedtls_gcm_update','mbedtls_internal_aes_encrypt']:
        assert (caller,'p208_backend') in edges and (caller,'p208_ctr') in edges
    assert ('p208_ctr','aes_cypher') in edges
    for f in [target/'CMakeCache.txt',target/'compile_commands.json',z/'.config',z/'zephyr.map',z/'zephyr.elf',
              z/'zephyr.bin',target/'_firmware/firmware.xml',target/'_firmware/bin_orig/app.bin',
              target/'_firmware/bin_orig/ATT/upgrade.fw']:
        print(f.relative_to(target),f.stat().st_size,sha256(f.read_bytes()).hexdigest())


if __name__=='__main__':
    if not __debug__: raise SystemExit('Assertions required')
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('path',type=Path)
    target=args.parse_args().path.resolve()
    from manifest import freeze
    freeze(check=True)
    audit(target)
    package(target)
