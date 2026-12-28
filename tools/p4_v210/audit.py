"""Read-only checks on the installed L26 pair, previous daily builds and receipts."""
import csv
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile
import zlib

from elftools.elf.elffile import ELFFile
from bench import ROOT, OUT, TRACE, A, U, PIN, board, digest, need
from manifest import freeze

V7 = board.UMA_ROOT
BUILD = ROOT/'.local/t210'
ATS = BUILD/'a1'
UMA = BUILD/'u1/tmp'
DAILY = V7/'.local/v210/daily01/tmp'
PRIOR = ROOT/'.local/t209'
TOOLS = ROOT/'tools/p4_v210'


def check_uma():
    image = UMA/'image'
    app = (image/'app.bin').read_bytes()
    candidate = OUT/U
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
    print('V7 ELF -> app.bin -> installed ZIP', len(app), digest(app))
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
    for name in ('wire.h', 'slave210.inc'):
        need((TOOLS/name).read_bytes() == (V7/'tools/p4_v210'/name).read_bytes(), name)
    need((UMA/'pair210.h').read_bytes() == (TOOLS/'pair210.h').read_bytes(), 'pair header')
    for inventory, base in [('diag.sha256', V7/'tools/p4_v210'), ('sources.sha256', V7)]:
        lines = (UMA/inventory).read_text('utf8').splitlines()
        for row in lines:
            h, name = row.split('  ', 1)
            need(digest((base/name).read_bytes()) == h, name)
        print('V7', inventory, len(lines), 'matching sources')


def isolation():
    current = (DAILY/'image/app.bin').read_bytes()
    need(current == (PRIOR/'ud3/tmp/image/app.bin').read_bytes() and b'P4V210' not in current
         and b'P4R10 RX precheck=32 full=512 slots=10 unpack=4' in current, 'R10')
    print('V7 R10 daily byte-identical to ud3', len(current), digest(current))
    prev = (PRIOR/'ad3/zephyr/zephyr.bin').read_bytes()
    now = (BUILD/'ad4/zephyr/zephyr.bin').read_bytes()
    need(len(prev) == len(now) and b'P4V210' not in now and b'p4spibench' not in now, 'daily ATS')
    cache = (BUILD/'ad4/CMakeCache.txt').read_text('utf8')
    need('P4_SPI_BENCH:BOOL=OFF' in cache and 'P4_W52_TRIM:BOOL=ON' in cache, 'daily ATS profile')
    with (BUILD/'ad4/zephyr/zephyr.elf').open('rb') as f:
        section = ELFFile(f).get_section_by_name('rodata')
        start = section['sh_addr']-0x10000000
        end = start+section['sh_size']
        need(section.data() == now[start:end] and prev[:start] == now[:start] and prev[end:] == now[end:], 'non-rodata drift')
    print('ATS W52 daily', len(now), digest(now), 'rodata bytes different from ad3', sum(x != y for x, y in zip(prev, now)))
    with (OUT.parent/'V2.0.9/logs/L25_05/cases.csv').open(encoding='utf-8-sig', newline='') as f:
        old = {row['id']: row for row in csv.DictReader(f)}
    for i in ('29', '44'):
        print('L25 baseline', i, *[old[i][k] for k in ('A_CASE_r','name','A_TIME_proof','A_SPI_ready','A_SPI_dma','A_WAIT_credit')])


def receipts():
    for p, h in PIN.items():
        need(digest(p.read_bytes()) == h, p.name)
        print('pinned', h, p.relative_to(ROOT))
    data = (TRACE/'ATS3085E/COM4.log').read_bytes()
    board.verify_ats_log(data, '1.00_2612272204')
    writes = re.findall(rb'(erase|write) start ([\da-fA-F]+), size ([\da-fA-F]+)', data)
    for op in (b'erase', b'write'):
        spans = [(int(a,16),int(n,16)) for k,a,n in writes if op == k]
        top = max(a+n for a,n in spans)
        need(top <= 0xbe0000, 'UDISK')
        print('ATS observed', op.decode(), len(spans), 'highest exclusive', hex(top))
    download = (TRACE/'UMA503/adownload.log').read_bytes()
    cmds = re.findall(rb'processing command \[((?:flash |erase|fuse)[^\]]*)\]', download)
    need(cmds == [b'flash app app.bin'], 'V7 receipt')
    print('V7 observed flash app app.bin only')
    for p in (OUT/'evidence/paired-golden.txt', OUT/'evidence/wire-recheck.txt'):
        for row in p.read_text().splitlines():
            tag, sha, text = row.split()
            data = bytes.fromhex(text)
            need(len(data) == 512 and digest(data) == sha, tag)
    need((OUT/'evidence/paired-golden.txt').read_bytes() == (OUT/'evidence/wire-recheck.txt').read_bytes(), 'golden')
    print('CAP FETCH REPLY DATA 512 B golden frames identical')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    freeze(check=True)
    receipts()
    check_uma()
    isolation()
    print('PASS offline evidence only')
