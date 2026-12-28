"""Read-only checks on the installed L27 pair, previous daily builds and receipts."""
import csv
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile
import zlib

from elftools.elf.elffile import ELFFile
from bench import PIN,ROOT,OUT,A,U,need,digest,packages
from binding import freeze
from manifest import T as TOOLS,U as V7

BUILD=ROOT/'.local/t211'
ATS=BUILD/'a1'
UMA=V7/'.local/v211/u1/tmp'
DAILY=V7/'.local/v211/daily/tmp'
PRIOR=ROOT/'.local/t209'

def check_uma():
    image = UMA/'image'
    app = (image/'app.bin').read_bytes()
    candidate = UMA.parent/U
    need(packages.validate(candidate.read_bytes(),PIN[U])==app,'V7 whitelist')
    fw,=(ATS/'_firmware').glob('*.fw')
    need(digest(fw.read_bytes())==PIN[A],'ATS package')
    packages.verify_atf(fw.read_bytes())
    need(digest((TOOLS/'manifest.json').read_bytes())==PIN['manifest.json'],'manifest')
    for file in (candidate,fw):
        try:
            damaged=file.read_bytes()[:-1]+bytes([file.read_bytes()[-1]^1])
            if file==fw:packages.verify_atf(damaged)
            else:packages.validate(damaged,PIN[U])
        except ValueError:print('REJECT corrupt',file.name)
        else:raise ValueError('accepted corruption')
    need(candidate.read_bytes() == (image/'checked.zip').read_bytes(), 'candidate')
    with zipfile.ZipFile(candidate) as z, zipfile.ZipFile(image/'vendor.zip') as vendor:
        need(z.namelist() == vendor.namelist() and not z.testzip(), 'vendor members')
        for item in z.namelist():
            if item != 'download.json':
                need(z.read(item) == vendor.read(item), 'vendor payload '+item)
        need(app == z.read('app.bin') == (UMA/'copy.bin').read_bytes(), 'vendor app.bin')
        plan = json.loads(z.read('download.json'))
        need([x['group'] for x in plan] == ['0']*8+['7'], 'download groups')
        need([x['command'] for x in plan] == ['require']*3+['progress']+['call']*2+['partition']*2+['flash'],
             'commands')
        need(plan[-1] == dict(group='7', command='flash', image='app.bin', partition='app', weight=573440),
             'only app')
        part = z.read('partition.bin')
        need(int.from_bytes(part[952:956], 'little') == len(app) and
             int.from_bytes(part[-4:], 'little') == zlib.crc32(part[:-4]), 'V7 partition size/CRC')
        print('V7 payloads match vendor; download.json =', json.dumps(plan))
    cc = V7/'startup/app_release/app_tools/cross_tools/gcc-arm-none-eabi/bin/arm-none-eabi-objcopy.exe'
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)/'rebuilt.bin'
        subprocess.run([cc, '-O', 'binary', image/'app.elf', dest], check=True)
        need(dest.read_bytes() == app, 'V7 ELF differs')
    print('V7 ELF -> app.bin -> APP_ONLY ZIP', len(app), digest(app))
    with (image/'app.elf').open('rb') as f:
        elf = ELFFile(f)
        sym = {s.name: (s['st_value'], s['st_size']) for s in elf.get_section_by_name('.symtab').iter_symbols()}
    for k, start, capacity in [('ram', 0x7e040800, 32768), ('flash', 0x8037a000, 524288)]:
        end = sym['__'+k+'_end'][0]
        need(sym['__'+k+'_start'][0] == start and start < end <= start+capacity, k)
        print('V7', k, hex(start), hex(end), 'used', end-start, 'free', start+capacity-end)
    ranges = []
    for name in 'ld_rx ld_tx lc_rx1 lc_tx1 lc_rx_desc lc_tx_desc p4_packed_rx p4_packed_tx p4_packed_tx_desc'.split():
        addr, n = sym[name]
        need(addr % 64 == 0 and n > 0 and 0x7e040800 <= addr < addr+n <= sym['__ram_end'][0], name)
        need(all(addr+n <= low or addr >= high for low, high in ranges), name+' overlap')
        ranges.append((addr, addr+n))
        print('V7 DMA', name, hex(addr), n)
    need(not set('client209 server209 pump209 connect209 onenet_bootstrap_start spi_https_open sl_file_receive'.split()) & sym.keys(),
         'unexpected V7 symbol')
    need(all(marker not in app for marker in (b'https://', b'P4V209', b'BEGIN PRIVATE KEY', b'Authorization:')),
         'V7 marker')
    for name in ('wire.h', 'slave211.inc','pair211.h'):
        need((TOOLS/name).read_bytes() == (V7/'tools/p4_v211'/name).read_bytes(), name)
    deps=(UMA/'demo/obj/demo_spi.d').read_text().replace(chr(92),'/').lower()
    for name in ('wire.h','slave211.inc','pair211.h'):
        need((V7/'tools/p4_v211'/name).as_posix().lower() in deps,'V7 dependency '+name)
    for inventory, base in [('sources.sha256', V7)]:
        lines = (UMA/inventory).read_text('utf8').splitlines()
        for row in lines:
            h, name = row.split('  ', 1)
            need(digest((base/name).read_bytes()) == h, name)
        print('V7', inventory, len(lines), 'matching sources')


def isolation():
    current = (DAILY/'image/app.bin').read_bytes()
    need(current == (PRIOR/'ud3/tmp/image/app.bin').read_bytes() and b'P4V211' not in current
         and b'P4R10 RX precheck=32 full=512 slots=10 unpack=4' in current, 'R10')
    print('V7 R10 daily byte-identical to ud3', len(current), digest(current))
    prev = (ROOT/'.local/t210/ad4/zephyr/zephyr.bin').read_bytes()
    now = (BUILD/'ad1/zephyr/zephyr.bin').read_bytes()
    need(len(prev) == len(now) and b'P4V211' not in now and b'p4pipebench' not in now, 'daily ATS')
    cache = (BUILD/'ad1/CMakeCache.txt').read_text('utf8')
    need('P4_SPI_BENCH:BOOL=OFF' in cache and 'P4_W52_TRIM:BOOL=ON' in cache, 'daily ATS profile')
    with (BUILD/'ad1/zephyr/zephyr.elf').open('rb') as f:
        section = ELFFile(f).get_section_by_name('rodata')
        start = section['sh_addr']-0x10000000
        end = start+section['sh_size']
        need(section.data() == now[start:end] and prev[:start] == now[:start] and prev[end:] == now[end:], 'non-rodata drift')
    print('ATS W52 daily', len(now), digest(now), 'rodata bytes different from L26 ad4', sum(x != y for x, y in zip(prev, now)))
    need(digest((TOOLS/'build211.h').read_bytes())==digest((ATS/'build211.h').read_bytes()),'build id')
    need('P4_PIPE_BENCH:BOOL=OFF' in cache,'daily isolation')
    need('P4_PIPE_BENCH:BOOL=ON' in (ATS/'CMakeCache.txt').read_text(),'L27')
    for name in ['a1','ad1']:
        db=json.loads((BUILD/name/'compile_commands.json').read_bytes())
        print(name, len(db),'compile commands')
        need(any('p4_v211' in r['file'] for r in db)==(name=='a1'),name)
    for opts in [['P4_SPI_BENCH'],['P4_TLS_BENCH'],['P4_TCP_BENCH'],['P4_LOCAL_UPLOAD'],['P4_READER'],['P4_R14_DIAG'],['P4_R15_TRIM'],['P4_W52_TRIM']]:
        with tempfile.TemporaryDirectory(dir=BUILD) as d:
            import sys
            from manifest import APP
            exe=Path(sys.executable).parent/'Scripts/cmake.exe'
            result=subprocess.run([exe,'-S',APP,'-B',d,'-G','MinGW Makefiles',
                '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
                '-DBOARD=ats3085e_dev_watch_ext_nor','-DP4_PIPE_BENCH=ON','-D'+opts[0]+'=ON'],
                stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            need(result.returncode and (b'L27 requires' in result.stdout or b'L24 requires' in result.stdout),opts[0])
            print('REJECT mixed',opts[0])

if __name__=='__main__':
    if not __debug__:raise SystemExit('assertions required')
    freeze(check=True)
    check_uma()
    isolation()
    print('L27 offline package, memory and isolation PASS')
