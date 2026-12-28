"""Index local evidence without touching the original manifest, packages or flash receipts."""
import argparse
import difflib
import re
import subprocess
import zipfile
from pathlib import Path

from audit import ATS, UMA, DAILY, TOOLS, V7, BUILD
from bench import PIN, ROOT, OUT, TRACE, digest, need
from review import LOG, review

EV = OUT/'evidence'
L25 = OUT.parent/'V2.0.9/evidence'
INVENTORY = OUT/'DELIVERY.sha256'
PUBLIC = ['bench.py', 'capture.py', 'analyze.py', 'regress.py', 'review.py', 'L26.cmd',
          'BOARD_TEST.md', 'BUILD.md', 'VERIFY.md', 'memory.csv']


def write(path, data):
    need(not LOG.exists() and not (EV/'history/pre-board').exists(), 'L26 evidence sealed')
    if isinstance(data, str):
        data = data.encode('utf8')
    if path.exists() and path.read_bytes() == data:
        return
    need(path not in PIN and OUT in path.resolve().parents, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def sources(side, base):
    old = (L25/(side+'.txt')).read_text('utf-8-sig').splitlines()
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=base).decode().strip()
    need(head == old[0], 'base '+side)
    current, delta = [head], []
    with zipfile.ZipFile(L25/(side+'.zip')) as z:
        for line in old[1:]:
            h, name = line.split('  ', 1)
            before = z.read(name)
            need(digest(before) == h, 'baseline '+name)
            now = (base/name).read_bytes()
            if name.startswith('tools/p4_v209/'):
                need(now == before, 'L25 tool drift '+name)
            if before != now:
                delta.extend(difflib.unified_diff(before.decode().splitlines(True), now.decode().splitlines(True),
                                                   fromfile='a/'+name, tofile='b/'+name))
                current.append(digest(now)+'  '+name)
    if side == 'ATS':
        name = 'tools/p4_v208/tls208.h'
        before = subprocess.check_output(['git','show','HEAD:'+name], cwd=base)
        now = (base/name).read_bytes()
        delta.extend(difflib.unified_diff(before.decode().splitlines(True), now.decode().splitlines(True),
                                          fromfile='a/'+name, tofile='b/'+name))
        current.append(digest(now)+'  '+name)
    write(EV/(side+'-from-L25.patch'), ''.join(delta))
    for p in sorted((base/'tools/p4_v210').iterdir()):
        if p.is_file():
            current.append(digest(p.read_bytes())+'  '+p.relative_to(base).as_posix())
    write(EV/(side+'.txt'), '\n'.join(current)+'\n')
    for line in current[1:]:
        h, name = line.split('  ', 1)
        src = (base/name).read_bytes()
        need(digest(src) == h, 'drift '+name)
        write(EV/'source'/side/name, src)
    print(side, 'L25 baseline checked, unchanged L25 tools, saved', len(current)-1, 'files')


def collect():
    need(not LOG.exists() and not (EV/'history/pre-board').exists(), 'L26 evidence sealed')
    for name in PUBLIC:
        write(OUT/name, (TOOLS/name).read_bytes())
    sources('ATS', ROOT)
    sources('UMA', V7)
    groups = [
        (ATS, ['CMakeCache.txt', 'compile_commands.json', 'zephyr/.config', 'zephyr/zephyr.elf',
               'zephyr/zephyr.map', 'zephyr/zephyr.bin', '_firmware/firmware.xml', '_firmware/bin_orig/fw_maker.cfg',
               '_firmware/bin_orig/product.ini', '_firmware/bin_orig/app.bin', '_firmware/bin_orig/ATT/upgrade.fw']),
        (BUILD, ['a1.log', 'a1.relink', 'a1.pack', 'ad4.log', 'ad4/zephyr/zephyr.bin', 'ad4/zephyr/zephyr.elf',
                 'ad4/zephyr/zephyr.map', 'ad4/zephyr/.config', 'ad4/CMakeCache.txt']),
        (UMA, ['image/app.elf', 'image/app.map', 'image/app.bin', 'image/package.txt', 'image/vendor.zip',
               'image/checked.zip', 'image/inputs.sha256', 'macros.txt', 'sources.sha256', 'diag.sha256',
               'nm.txt', 'asm.txt', 'build.log', 'command.txt', 'demo/obj/demo_spi.su', 'pair210.h']),
        (DAILY, ['image/app.bin', 'image/app.map', 'image/app.elf', 'macros.txt', 'command.txt', 'nm.txt']),
        (ROOT, ['tools/flash_boards.py', 'tools/ats3085e_bench.py', '.local/t209/ad3/zephyr/zephyr.bin',
                '.local/t209/ud3/tmp/image/app.bin']),
        (V7, ['tools/flash503.py', 'tools/p4_r16/release.py']),
    ]
    paths = [base/n for base, names in groups for n in names]
    paths += [p for p in TRACE.rglob('*') if p.is_file()]
    paths += list(ATS.rglob('host.c.su'))+list(ATS.rglob('session.c.su'))
    write(EV/'local.sha256', ''.join(digest(p.read_bytes())+'  '+p.as_posix()+'\n' for p in sorted(paths)))
    for base, name, dest in [(ATS, 'zephyr/.config', 'ATS.config'), (ATS, '_firmware/firmware.xml', 'firmware.xml'),
                             (ATS, '_firmware/bin_orig/product.ini', 'product.ini'),
                             (ATS, '_firmware/bin_orig/fw_maker.cfg', 'fw_maker.cfg'),
                             (UMA, 'image/package.txt', 'V7-package.txt'), (UMA, 'sources.sha256', 'V7-sources.sha256'),
                             (UMA, 'demo/obj/demo_spi.su', 'demo_spi.su'), (DAILY, 'command.txt', 'V7-daily.txt')]:
        write(EV/dest, (base/name).read_bytes())
    for unit in ('host', 'session'):
        p, = ATS.rglob(unit+'.c.su')
        write(EV/p.name, p.read_bytes())
    with zipfile.ZipFile(OUT/'P4_V2_0_V2.0.10_DIAG_UMA503_SPI_APP_ONLY.zip') as z:
        write(EV/'download.json', z.read('download.json'))
    write(INVENTORY, ''.join(digest(p.read_bytes())+'  '+p.relative_to(OUT).as_posix()+'\n'
          for p in sorted(OUT.rglob('*')) if p.is_file() and p != INVENTORY))


def verify(strict_worktree=False):
    review()
    for p, h in PIN.items():
        need(digest(p.read_bytes()) == h, 'original '+p.name)
    for inv, base in [(INVENTORY, OUT), (EV/'local.sha256', ROOT)]:
        entries = set()
        for row in inv.read_text('utf8').splitlines():
            h, name = row.split('  ', 1)
            path = base/name
            need(name not in entries and digest(path.read_bytes()) == h, 'hash '+name)
            entries.add(name)
        if inv == INVENTORY:
            need(entries == {p.relative_to(OUT).as_posix() for p in OUT.rglob('*') if p.is_file()
                             and p != INVENTORY}, 'inventory coverage')
        print(inv.name, len(entries), 'SHA256 PASS')
    history = EV/'history/pre-board'
    old = history/'DELIVERY.sha256'
    need(digest(old.read_bytes()) == '2954e575d7da520f8282f0ee40521f0356fe1d331e5dccb8325424315e058535',
         'prior delivery index')
    for line in old.read_text('utf8').splitlines():
        h, name = line.split('  ', 1)
        saved = history/name if (history/name).is_file() else OUT/name
        need(digest(saved.read_bytes()) == h, 'prior evidence '+name)
    drift = []
    for side, base in [('ATS', ROOT), ('UMA', V7)]:
        snapshot = EV/'source'/side
        index = (EV/(side+'.txt')).read_text('utf8').splitlines()
        need(index[0] == (L25/(side+'.txt')).read_text('utf-8-sig').splitlines()[0], side+' base')
        paths = set()
        for line in index[1:]:
            h, name = line.split('  ', 1)
            need(name not in paths and h == digest((snapshot/name).read_bytes()), 'source '+name)
            paths.add(name)
            if not (base/name).is_file() or digest((base/name).read_bytes()) != h:
                drift.append(side+'/'+name)
        need(paths == {p.relative_to(snapshot).as_posix() for p in snapshot.rglob('*') if p.is_file()},
             side+' source coverage')
    print('Pre-board history and both source indexes PASS')
    for name in drift:
        print('WORKTREE DIFFERS from installed source:', name)
    need(not (strict_worktree and drift), 'current trees differ from archived sources')
    for name in PUBLIC:
        need((OUT/name).read_bytes() == (TOOLS/name).read_bytes(), name)
    count = 0
    for name in ['BOARD_TEST.md','BUILD.md','VERIFY.md']:
        for link in re.findall(r'\]\(([^)]+)\)', (OUT/name).read_text('utf8')):
            need((OUT/(link[8:] if link.startswith('file:///') else link)).exists(), 'broken link '+link)
            count += 1
    print(count, 'links PASS; original FW, ZIP, manifest, initial SHA and receipts unchanged')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--collect', action='store_true')
    p.add_argument('--strict-worktree', action='store_true', help='also require live sources to match')
    args = p.parse_args()
    if args.collect:
        if LOG.exists() or (EV/'history/pre-board').exists():
            print('L26 sealed. --collect is verification only.')
        else:
            for path, h in PIN.items():
                need(digest(path.read_bytes()) == h, 'pinned '+path.name)
            collect()
    verify(args.strict_worktree)
