"""One authorized L151 restore with persistent gates and local-only traffic."""
import argparse
import re
import runpy
import sys
import time

from audit_l149 import ARC, L136, L148, UMA, STAGE, ROOT, SIZE, current_pair, digest, obj, packages, require, valid_values

OUT = ARC / 'V2.0.29/L151'
RAW = OUT / 'tmp'
OLD = L148.with_name('L146')
L64 = ARC / 'V2.0.20/L64'
INFO = obj(L64 / 'build.json')
FW = ROOT / '.local/resync01/w52/_firmware'
ZIP, = (UMA / STAGE / 'V2.0.17/live').glob('*_LIVE_APP_ONLY.zip')
UMA_SHA = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
prior = runpy.run_path(str(L148 / 'tmp/bench_l148.py'))
b, mod = prior['b'], prior['mod']
b.OUT, b.RAW = OUT, RAW
BUSY = re.compile(rb'P4 FILE begin|P4 STAGE |SPI HTTPS NET DNS begin|PUT_UNCONFIRMED|V218 H START')


def locks():
    return {str(path.relative_to(ARC)): digest(path) for path in ARC.glob('V*/L*/*.lock') if path.parent != OUT}


def gate(*expected):
    require({p.name for p in OUT.glob('*.lock')} == set(expected), 'L151 lock already consumed or out of order')
    require(locks() == obj(RAW / 'historical-locks.json'), 'historical locks changed')


def clean(cap):
    require(cap.error is None and not any(BUSY.search(row.data) for row in cap.lines), 'unexpected P4 activity; freeze')


class Capture(b.Capture):
    def send(self, port, command):
        clean(self)
        return super().send(port, command)


def readback(tag, fw, need_fat=False):
    saved = L148 / 'protection/after-shot'
    values = valid_values((saved / 'user.bin').read_bytes())
    folder = OUT / 'protection' / tag
    folder.mkdir(parents=True)
    with Capture() as cap:
        try:
            time.sleep(4)
            clean(cap)
            cap.at(b'AT+CGMM', rb'^UMA503-V7$')
            state = prior['cp'](cap)
            prior['write'](folder / 'cp.json', state)
            require(state['AT+CFUN?'] == '1' and state['AT+CGATT?'] == '1' and
                    state['AT+CEREG?'].replace(' ', '').split(',')[-1] in ('1', '5'), 'LTE not ready')
            mounted = bool(b.prep.bench.actions_usb_devices(b.USB))
            if mounted:
                _, vol = b.volume()
                fat = b.inventory(vol)
                require(fat == obj(L136 / 'tmp/fat-after-ats.json') and len(fat) == 84 and
                        (vol / 'p4large35.m4a').stat().st_size == SIZE, 'original FAT or recording differs')
                prior['write'](folder / 'fat.json', fat)
            require(mounted or not need_fat, 'original FAT not visible before write')
            user = folder / 'user.bin'
            b.check_flash(cap, fw, values[b'P4_RECOVERY_HEAD'], user)
            history = b.journal(cap)
            with (folder / 'journal.bin').open('xb') as stream:
                stream.write(history)
            require(history == (saved / 'journal.bin').read_bytes() and valid_values(user.read_bytes()) == values,
                    'journal or effective NVRAM changed')
            b.measure(cap, folder / 'resources.txt')
            clean(cap)
        finally:
            b.archive_lines(cap, 0, folder / 'uart.tsv')
    b.lock_once(folder / 'verified.pass', f'APP three samples, parameter two pages, NVRAM dual read, chain 169, FAT={mounted}')


def before():
    require((OUT / 'plan.txt').is_file() and not list(OUT.glob('*.lock')), 'L151 not registered or already consumed')
    current_pair()
    packages(False)
    require(obj(OUT.parent / 'L150/original-ledger.json')['request_count'] == 1, 'L150 receipt')
    prior['write'](RAW / 'historical-locks.json', locks())
    prior['write'](RAW / 'plan-R2.json', obj(ARC / 'V2.0.23/L110/tmp/plan-L101.json'))
    mod.check_idle()
    require(mod.usb_state('Port_#0013.Hub_#0001') == 'normal', 'UMA USB startup state')
    readback('before', OLD / 'tmp/w52-release/_firmware', need_fat=True)
    gate()
    b.lock_once(OUT / 'preflight.pass', 'L148 pair receipts, live protected ranges, 84 FAT and 169 chain match')


def ats():
    gate()
    require((OUT / 'preflight.pass').is_file(), 'ATS preflight gate')
    pkg = L64 / INFO['package']
    require(digest(pkg) == INFO['sha256'], 'ATS package')
    b.lock_once(OUT / 'ats-install.once.lock', INFO['sha256'])
    b.run_logged([sys.executable, '-B', ROOT / 'tools/ats3085e_bench.py', 'flash', '--firmware', pkg,
                  '--sha256', INFO['sha256'], '--version', INFO['version'], '--port', 'COM4',
                  '--usb-location', b.USB, '--eject-udisk', '--log-dir', RAW / 'ats-flash'], RAW / 'ats-install.log')
    require(not BUSY.search((RAW / 'ats-flash/COM4.log').read_bytes()), 'P4 activity in ATS boot log')
    b.verify_ats_writes(INFO)
    readback('after-ats', FW)
    gate('ats-install.once.lock')
    b.lock_once(OUT / 'ats-written.pass', INFO['sha256'])


def uma():
    gate('ats-install.once.lock')
    require((OUT / 'ats-written.pass').read_text().strip() == INFO['sha256'], 'UMA install gate')
    app = mod.validate(ZIP.read_bytes(), UMA_SHA)
    b.lock_once(OUT / 'uma-install.once.lock', UMA_SHA)
    dest = RAW / 'uma-flash'
    dest.mkdir()
    with (dest / 'session.log').open('x', encoding='utf-8') as stream:
        from types import SimpleNamespace
        def note(line):
            print(line, file=stream, flush=True)
        try:
            mod.run(SimpleNamespace(zip=ZIP, sha256=UMA_SHA, at='COM5', log='COM6', tool=mod.TOOL,
                                    check=False), dest, note)
        except BaseException:
            note('EXIT=1')
            raise
        note('EXIT=0')
    mod.check_receipt((dest / 'adownload.log').read_bytes(), 'COM7')
    boot = (dest / 'COM6.log').read_bytes()
    require(all(mark in boot for mark in mod.boot_markers(app)) and not BUSY.search(boot), 'UMA startup gate')
    readback('after-uma', FW)
    gate('ats-install.once.lock', 'uma-install.once.lock')
    b.lock_once(OUT / 'uma-written.pass', UMA_SHA)


def local():
    names = ('ats-install.once.lock', 'uma-install.once.lock')
    gate(*names)
    require((OUT / 'uma-written.pass').read_text().strip() == UMA_SHA, 'local pair gate')
    if b.prep.bench.actions_usb_devices(b.USB):
        dev, _ = b.volume()
        b.eject(dev)
    with Capture() as cap:
        try:
            time.sleep(4)
            clean(cap)
            b.lock_once(OUT / 'local.once.lock', 'COM4 app p4local, one local-only command')
            start = time.perf_counter_ns()
            index = cap.send(4, b'app p4local')
            _, end, _ = cap.wait(4, index, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
            require(b'W52 LOCAL ret=0 PASS' in end.data, 'local transfer failed')
            match, _, _ = cap.wait(4, index, rb'W52 LOCAL tid=([0-9]+) bytes=3393986 .*resent=0 crc32=6abe20cd', 2)
            tid = match[1]
            for port, side in ((4, b'HOST'), (6, b'SLAVE')):
                cap.wait(port, index, rb'SPI BOOT SYNC PASS tid=' + tid + rb'(?:[ ;]|$)', 3)
                cap.wait(port, index, b'SPI PAIR ' + side + b' pairs=360 blocks=7793', 3)
            cap.wait(6, index, b'SPI STREAM DONE tid=' + tid + b' bytes=3393986 crc32=6abe20cd', 3)
            time.sleep(11)
            clean(cap)
            require(not any(re.search(rb'RX RECOVERY begin|task suspended', row.data) for row in cap.lines[index:]),
                    'unexpected SPI recovery')
            prior['write'](OUT / 'local.json', {'tid': int(tid), 'bytes': SIZE, 'crc32': '6abe20cd',
                                               'resent': 0, 'host_seconds': (end.ns-start)/1e9})
        finally:
            b.archive_lines(cap, 0, RAW / 'local-uart.tsv')
    readback('post-local', FW)
    gate(*names, 'local.once.lock')
    b.lock_once(OUT / 'verified.pass', 'L64 and original R10, full local transfer and 169 chain verified')


def read_local_receipt():
    gate('ats-install.once.lock', 'uma-install.once.lock', 'local.once.lock')
    require((OUT / 'uma-written.pass').read_text().strip() == UMA_SHA, 'local pair gate')
    raw = (RAW / 'local-uart.tsv').read_bytes()
    require(not BUSY.search(raw) and not re.search(rb'RX RECOVERY begin|task suspended', raw), 'unexpected UART activity')
    match, = re.findall(rb'(?m)^([0-9]+)	4	W52 LOCAL tid=([0-9]+) bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd$', raw)
    _, tid = match
    require(len(re.findall(rb'(?m)^[0-9]+	4	W52 LOCAL ret=0 PASS$', raw)) == 1, 'ATS local terminal')
    for port, side in ((b'4', b'HOST'), (b'6', b'SLAVE')):
        require(len(re.findall(rb'(?m)^[0-9]+	' + port + rb'	SPI BOOT SYNC PASS tid=' + tid +
                               rb'(?:[ ;]|$)', raw)) == 1, 'paired boot tid')
        require(len(re.findall(rb'(?m)^[0-9]+	' + port + rb'	SPI PAIR ' + side +
                               rb' pairs=360 blocks=7793$', raw)) == 1, 'paired local counts')
    require(len(re.findall(rb'(?m)^[0-9]+	6	SPI STREAM DONE tid=' + tid +
                           rb' bytes=3393986 crc32=6abe20cd(?: |$)', raw)) == 1, 'UMA local terminal')
    prior['write'](OUT / 'local.json', {'tid': int(tid), 'bytes': SIZE, 'crc32': '6abe20cd', 'resent': 0,
                                        'groups': 71, 'credits': 707, 'source': 'original captured UART'})
    readback('post-local', FW)
    gate('ats-install.once.lock', 'uma-install.once.lock', 'local.once.lock')
    b.lock_once(OUT / 'verified.pass', 'L64 and original R10, original local UART full transfer and current 169 chain verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    phases = {'before': before, 'ats': ats, 'uma': uma, 'local': local, 'read-local-receipt': read_local_receipt}
    parser.add_argument('phase', choices=phases)
    phases[parser.parse_args().phase]()
