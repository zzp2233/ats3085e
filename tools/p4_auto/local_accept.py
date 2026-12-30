"""Read protected restore evidence and exercise local admission offline."""

import argparse
import hashlib
import json
import os
import re
import struct
import sys
import time
from pathlib import Path

if __package__:
    from .model import canonical, is_sha, require
else:
    from model import canonical, is_sha, require

sys.path.append(str(Path(__file__).resolve().parents[1]))
from ats3085e_bench import ADFU_BANNER, DEVICE_CRC, WRITE_TERMINAL, verify_flash_uart

SIZE = 3393986
AUDIO_SHA = '60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631'
ENTRY = struct.Struct('<4s16s32sIII32s32s32s')
HEAD = struct.Struct('<I32s')
CRC_OFFSETS = {0x1000, 0x4000, 0x24000, 0x1db000, 0x1eb000, 0x200000, 0x400000, 0xa40000}
UMA_MARKERS = (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready')
ACTIVITY = re.compile(rb'P4 FILE (?:begin|result)|P4 STAGE |SPI HTTPS NET DNS begin|PUT_UNCONFIRMED|V218 H START')
SPI_FAULT = re.compile(rb'RX RECOVERY begin|task suspended|SPI11 (?:FAIL|STOP)|SPI BOOT SYNC FAIL')
STEPS = ('ats_ready', 'uma_ready', 'protected_precheck', 'msc_exited', 'recording_readable', 'new_sync_armed')


class Evidence:
    def __init__(self, root, manifest_name='SHA256SUMS.txt'):
        self.root = root.resolve(strict=True)
        self.pins = {}
        manifest = (self.root / manifest_name).resolve(strict=True)
        require(self.root in manifest.parents, 'checksum manifest points outside archive')
        for line in manifest.read_text(encoding='utf-8-sig').splitlines():
            sha256, name = line.split('  ', 1)
            require(is_sha(sha256) and name not in self.pins, 'invalid checksum manifest')
            self.pins[name] = sha256

    def read(self, name):
        require(name in self.pins, 'missing pinned evidence: ' + name)
        path = (self.root / name).resolve(strict=True)
        require(self.root in path.parents, 'evidence path outside archive: ' + name)
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == self.pins[name], 'evidence digest changed: ' + name)
        return data

    def obj(self, name):
        return json.loads(self.read(name).decode('utf-8-sig'))


def crc8(data):
    # NVSR CRC-8 as in p4_v220/board_state.py, kept independent of serial imports.
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8c if crc & 1 else 0)
    return crc


def effective_values(data):
    require(len(data) == 8192, 'NVRAM snapshot size')
    banks = [bank for bank in (data[:4096], data[4096:]) if bank[:5] == b'NVSR' + bytes((255,))]
    require(len(banks) == 1, 'ambiguous active NVRAM bank')
    bank = banks[0]
    require(bank[5] == crc8(bank[6:16]) and bank[6] == 1 and bank[9:12] == bytes((16, 0, 16)), 'NVRAM header')
    values = {}
    position = 16
    while position < len(bank) and bank[position] != 255:
        magic, state, crc, hashed, _, name_size, size = struct.unpack_from('<6BH', bank, position)
        end = position + 8 + name_size + size
        require(magic == 0x49 and state in (0xff, 0x5a) and name_size and end <= len(bank), 'NVRAM item geometry')
        if state == 0xff:
            key = bank[position + 8:position + 8 + name_size]
            require(key[-1:] == bytes(1) and key[:-1] not in values and hashed == ((sum(key) & 255) ^ 0xa5)
                    and crc == crc8(bank[position + 3:end]), 'NVRAM item integrity')
            values[key[:-1]] = bank[position + 8 + name_size:end]
        position = (end + 15) // 16 * 16
    require(all(byte == 255 for byte in bank[position:]), 'unexpected NVRAM tail')
    return values


def journal_state(log, values):
    anchor = values.get(b'P4_RECOVERY_HEAD', b'')
    require(len(anchor) == HEAD.size, 'missing NVRAM journal anchor')
    count, tail = HEAD.unpack(anchor)
    require(count > 0 and len(log) == count * ENTRY.size, 'journal size disagrees with anchor')
    previous = bytes(32)
    for index, (magic, key, link, phase, *_) in enumerate(ENTRY.iter_unpack(log)):
        require(magic == b'P4R1' and re.fullmatch(rb'[0-9]{14}', key[:14]) and key[14:] == bytes(2)
                and link == previous and phase <= 3, 'journal link or record invalid')
        start = index * ENTRY.size
        previous = hashlib.sha256(log[start:start + ENTRY.size]).digest()
    require(previous == tail, 'journal tail disagrees with independent anchor')
    return count, hashlib.sha256(log).hexdigest()


def protection(evidence, stages):
    baseline, baseline_fat = None, None
    reports = {}
    for stage in stages:
        base = 'protection/' + stage + '/'
        values = effective_values(evidence.read(base + 'user.bin'))
        count, log_sha = journal_state(evidence.read(base + 'journal.bin'), values)
        observed = (count, log_sha, values)
        if baseline is None:
            baseline = observed
        require(observed == baseline, 'protected journal or effective settings changed')
        receipt = evidence.read(base + 'verified.pass')
        match = re.search(rb'APP three samples, parameter two pages, NVRAM twice, chain ([0-9]+); FAT=(True|False)', receipt)
        require(match is not None and int(match[1]) == count, 'protected readback receipt incomplete')
        fat = None
        if base + 'fat.json' in evidence.pins:
            fat = evidence.obj(base + 'fat.json')
            require(fat.get('p4large35.m4a') == AUDIO_SHA and fat.get('p4recov.log') == log_sha,
                    'FAT recording or journal digest mismatch')
            if baseline_fat is None:
                baseline_fat = fat
            require(fat == baseline_fat, 'FAT inventory changed')
        require(fat is not None or (match[2] == b'False' and stage in ('before', 'post-local')), 'missing FAT inventory')
        reports[stage] = {'fat_entries': None if fat is None else len(fat), 'records': count}
    require(baseline_fat is not None, 'missing full FAT inventory')
    return dict(records=count, journal_sha256=log_sha, valid_nvram_keys=len(values), stages=reports,
                recording_sha256=AUDIO_SHA)


def ats_receipt(evidence, version, expected_sha):
    for name in ('ats-install.once.lock', 'ats-written.pass', 'tmp/ats-flash/firmware.sha256'):
        require(evidence.read(name).split()[0].decode('ascii') == expected_sha, 'ATS receipt identity')
    raw = evidence.read('tmp/ats-flash/COM4.log')
    require(verify_flash_uart(raw, version) == 8 and b'EXIT=0' in evidence.read('tmp/ats-install.log'), 'ATS writer receipt')
    writes, startup = raw[ADFU_BANNER.search(raw).end():].split(WRITE_TERMINAL, 1)
    require({int(row[0], 16) for row in DEVICE_CRC.findall(writes)} == CRC_OFFSETS, 'ATS CRC offsets')
    require(b'fs (/NOR:) init success' in startup and b'spi2_rc=0' in startup and not ACTIVITY.search(startup),
            'ATS NOR or SPI startup gate')
    plan = evidence.obj('tmp/plan-R2.json')
    require(plan['flags'] == [True, True, False] and ['sinit', '0'] in plan['commands'], 'ATS protection flags')
    spans = []
    for operation, *arguments in plan['commands']:
        require(operation.strip() in {'adfu_switch', 'baudrate', 'disconnect', 'payload', 'serase', 'sinit',
                                      'swrite', 'verify_fw'}, 'unknown command in ATS plan')
        if operation not in ('serase', 'swrite'):
            continue
        address = int(arguments[0], 0)
        length = plan['write_sizes'][str(address)] if operation == 'swrite' else int(arguments[1], 0)
        if address == 0x400000 and not length:
            length = 6254912  # L64 fonts member omitted from the vendor size field.
        end = address + length
        require(0 <= address < end <= 0xbe0000 and (end <= 0x1ec000 or address >= 0x1f0000), 'ATS protected region')
        chunk = min(length, 0x100000) if operation == 'swrite' else length
        for start in range(address, end, chunk):
            spans.append(['write' if operation == 'swrite' else 'erase', start, min(chunk, end - start)])
    observed = [[op.decode(), int(addr, 16), int(length, 16)] for op, addr, length in
                re.findall(rb'(erase|write) start ([0-9a-fA-F]+), size ([0-9a-fA-F]+)', writes)]
    require(spans and observed == spans == evidence.obj('tmp/ats-write-actual.json'), 'ATS writes differ from plan')
    return dict(version=version, sha256=expected_sha, crc_pairs=8, actual_operations=len(observed), boot='ready')


def uma_receipt(evidence, expected_sha):
    require(evidence.read('uma-install.once.lock').strip().decode('ascii') == expected_sha, 'UMA intent identity')
    session = evidence.read('tmp/uma-flash/session.log')
    require(any(line.endswith(b'APP_ONLY.zip SHA256=' + expected_sha.encode()) for line in session.splitlines()),
            'UMA package receipt identity')
    raw = evidence.read('tmp/uma-flash/adownload.log')
    operations = [line.split(b'processing command [', 1)[1] for line in raw.splitlines() if b'processing command [' in line]
    writes = [operation for operation in operations if operation.lower().startswith((b'flash ', b'erase', b'fuse'))]
    require(writes == [b'flash app app.bin]'] and b'program "app" done.' in raw and b'all finished. total time:' in raw
            and b'adownload rc=0' in session and b'"SUCCEEDED"' in raw and b'"FAILED"' not in raw,
            'UMA APP_ONLY completion uncertain')
    boot = evidence.read('tmp/uma-flash/COM6.log')
    ready = (b'Boot verified via ' in session and b'PASS: APP_ONLY download and reboot' in session and b'EXIT=0' in session
             and any(b'USB=normal AT_model=True' in line and b'missing=[]' in line for line in session.splitlines())
             and all(marker in boot for marker in UMA_MARKERS) and not ACTIVITY.search(boot) and not SPI_FAULT.search(boot))
    state = evidence.obj('freeze-state.json') if 'freeze-state.json' in evidence.pins else {}
    rom_only = state.get('uma_rom', 0) > 0 and state.get('uma_normal') == 0
    return dict(sha256=expected_sha, write='app-only-complete', boot='ready' if ready and not rom_only else 'pending',
                observed_usb='rom-only' if rom_only else ('normal' if ready else 'unconfirmed'))


def local_uart(data, *, allow_sha_fallback=False):
    require(not ACTIVITY.search(data) and not SPI_FAULT.search(data), 'business activity or SPI fault in local window')
    rows = []
    lines = data.split(b'\n')
    for number, line in enumerate(lines, 1):
        if number == len(lines) and not line:
            break
        if number < len(lines) and line.endswith(b'\r'):
            line = line[:-1]
        fields = line.split(b'\t', 2)
        require(len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit(),
                f'invalid UART TSV row {number}')
        tick, port, payload = fields
        rows.append((int(tick), int(port), payload))
    require(all(a[0] <= b[0] for a, b in zip(rows, rows[1:])), 'UART timestamps out of order')

    def one(port, pattern):
        matches = [(tick, match) for tick, source, payload in rows if source == port
                   and (match := re.fullmatch(pattern, payload))]
        require(len(matches) == 1, 'missing or duplicate UART evidence: ' + pattern.decode('ascii'))
        return matches[0]

    command, _ = one(4, rb'app p4local')
    hardware = not allow_sha_fallback or b'P4SHA VERIFY stage=local engine=fallback rc=0 ' not in data
    engine = b'hw' if hardware else b'fallback'
    sha_read, _ = one(4, rb'P4SHA VERIFY stage=local engine=' + engine + rb' rc=0 .*bytes=3393986 .*read_rc=0 .*')
    if not hardware:
        error, _ = one(4, rb'P4SHA ERROR stage=local engine=hw rc=-116 .*')
        timeout, _ = one(4, rb'P4SHA TIMEOUT stage=local .*')
        stop, _ = one(4, rb'P4SHA STOP stage=local rc=0 confirmed=1 .*')
        require(command < error < timeout < stop < sha_read, 'invalid SHA fallback sequence')
    completion, match = one(4, rb'W52 LOCAL tid=([0-9]+) bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd')
    tid = match[1]
    host_sync, _ = one(4, rb'SPI BOOT SYNC PASS tid=' + tid)
    peer_sync, _ = one(6, rb'SPI BOOT SYNC PASS tid=' + tid + rb'(?:;.*)?')
    stream, _ = one(6, rb'SPI STREAM DONE tid=' + tid + rb' bytes=3393986 crc32=6abe20cd writes=[0-9]+')
    release, _ = one(4, rb'SPI11 DMA close blocks=7793 stop=0/0 .*')
    host_pair, _ = one(4, rb'SPI PAIR HOST pairs=360 blocks=7793')
    peer_pair, _ = one(6, rb'SPI PAIR SLAVE pairs=360 blocks=7793')
    terminal, _ = one(4, rb'W52 LOCAL ret=0 PASS')
    require(command < sha_read < min(host_sync, peer_sync) <= max(host_sync, peer_sync) < stream <= release <=
            host_pair <= completion <= terminal and stream <= peer_pair, 'local transfer order or sync freshness')
    return dict(tid=int(tid), bytes=SIZE, crc32='6abe20cd', resent=0, uart_echo_to_pass_ns=terminal-command,
                post_terminal_ns=rows[-1][0]-terminal, hardware_sha_check=hardware)


def archived_status(evidence, version, ats_sha, uma_sha):
    ats = ats_receipt(evidence, version, ats_sha)
    uma = uma_receipt(evidence, uma_sha)
    stages = ('before', 'after-ats')
    if uma['boot'] != 'ready':
        return dict(mode='archive', decision='freeze', ats=ats, uma=uma, protection=protection(evidence, stages),
                    local='pending', next='verify original application startup before accepting the pair')
    stages += ('after-uma',)
    require(evidence.read('uma-written.pass').strip().decode('ascii') == uma_sha, 'UMA completion receipt missing')
    if 'local.once.lock' not in evidence.pins:
        return dict(mode='archive', decision='local-pending', ats=ats, uma=uma,
                    protection=protection(evidence, stages), local='pending')
    require(b'app p4local' in evidence.read('local.once.lock'), 'local intent mismatch')
    require(b'MSC absent' in evidence.read('msc-exit.pass'), 'safe MSC exit missing')
    report = local_uart(evidence.read('tmp/local-uart.tsv'))
    summary = evidence.obj('local.json')
    require(all(summary[key] == report[key] for key in ('tid', 'bytes', 'crc32', 'resent')), 'local summary disagrees with UART')
    protected = protection(evidence, (*stages, 'post-local'))
    after = evidence.read('protection/post-local/uart.tsv')
    require(b'UMA503-V7' in after and not ACTIVITY.search(after) and not SPI_FAULT.search(after), 'final idle observation missing')
    cp = evidence.obj('protection/post-local/cp.json')
    require(cp.get('AT+CFUN?') == '1' and cp.get('AT+CGATT?') == '1' and
            cp.get('AT+CEREG?', '').replace(' ', '').split(',')[-1] in ('1', '5'), 'final idle LTE evidence missing')
    limitations = ['startup order follows separate ATS/UMA phase receipts']
    if protected['stages']['post-local']['fat_entries'] is None:
        limitations.append('post-local FAT inventory unavailable')
    return dict(mode='archive', decision='accepted-historical', ats=ats, uma=uma, protection=protected,
                local=report, limitations=limitations)


def persist_once(path, data):
    with path.open('x', encoding='ascii') as stream:
        stream.write(canonical(data))
        stream.flush()
        os.fsync(stream.fileno())


def simulate_once(workspace, fixture, dispatch=None):
    """Exercise one-shot dispatch using a synthetic fixture and test callback."""
    require(fixture.get('mode') == 'simulation' and fixture.get('authorized') is True, 'simulation release missing')
    require(fixture.get('stages') == list(STEPS), 'ordered startup, protection, MSC and sync gates incomplete')
    require(is_sha(fixture.get('evidence_sha256')), 'simulation gate evidence digest missing')
    workspace = workspace.resolve(strict=True)
    known = {'simulated-local.once.json', 'simulated-local.result.json'}
    require(workspace.is_dir() and all(path.name in known for path in workspace.iterdir()),
            'use an empty dedicated simulation output directory')
    require(not (workspace / 'simulated-local.result.json').exists() or
            (workspace / 'simulated-local.once.json').is_file(), 'orphan simulation result')
    try:
        persist_once(workspace / 'simulated-local.once.json', dict(mode='simulation', action='app p4local',
                                                                  evidence_sha256=fixture['evidence_sha256']))
    except FileExistsError as exc:
        raise ValueError('existing local intent: reconcile original evidence') from exc
    start = time.monotonic_ns()
    if dispatch is not None:
        dispatch('app p4local')
    outcome = dict(mode='simulation', decision='simulated-once', elapsed_ns=time.monotonic_ns()-start)
    persist_once(workspace / 'simulated-local.result.json', outcome)
    return outcome


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__, prog='p4_auto local')
    subs = parser.add_subparsers(dest='mode')
    subs.add_parser('plan', help='show acceptance steps')
    for name in ('status', 'replay'):
        sub = subs.add_parser(name, help='verify archived evidence')
        sub.add_argument('--archive', required=True, type=Path)
        sub.add_argument('--ats-version', required=True)
        sub.add_argument('--ats-sha', required=True)
        sub.add_argument('--uma-sha', required=True)
    sim = subs.add_parser('simulate', help='exercise synthetic once-only state')
    sim.add_argument('--fixture', required=True, type=Path)
    sim.add_argument('--workspace', required=True, type=Path)
    subs.add_parser('live', help='report the hardware execution gate')
    try:
        args = parser.parse_args(argv or ['plan'])
    except SystemExit as exc:
        return int(exc.code)
    try:
        if args.mode == 'live':
            print(canonical(dict(mode='live', decision='blocked', reason='hardware dispatch is unavailable in L185')), end='')
            return 3
        if args.mode == 'plan':
            result = dict(mode='plan', ordered_steps=list(STEPS), next='replay original evidence', live_available=False)
        elif args.mode == 'simulate':
            result = simulate_once(args.workspace, json.loads(args.fixture.read_text(encoding='utf-8-sig')))
        else:
            require(is_sha(args.ats_sha) and is_sha(args.uma_sha), 'pin both package digests')
            result = archived_status(Evidence(args.archive), args.ats_version, args.ats_sha, args.uma_sha)
        print(canonical(result), end='')
        return 0 if args.mode != 'status' or result['decision'] == 'accepted-historical' else 3
    except (OSError, ValueError, RuntimeError, KeyError, struct.error, IndexError, TypeError, AttributeError) as exc:
        print(canonical(dict(decision='invalid-evidence-or-gate', reason=str(exc))), end='')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
