"""Summarize archived UMA efficiency rounds. The CLI writes JSON to stdout."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct

if __package__:
    from .local_accept import effective_values, journal_state, local_uart
else:
    from local_accept import effective_values, journal_state, local_uart

COMMANDS = {'ats-boot': (4, 'dbg reboot'), 'uma-boot': (5, 'AT+CFUN=1,1'),
            'local': (4, 'app p4local')}
ROUND_INTENTS = ('inventory-ats', 'sdk-enable', 'uma-install')
ORDERED_INTENTS = ('recovery', *COMMANDS)
FAULT = re.compile(rb'(?:SPI11 (?:FAIL before_cleanup|STOP).* ret=|SPI RX RECOVERY begin reason=|SPI PROBE FIRST reason=)(-21[67])\b')
TERMINAL = re.compile(rb'W52 LOCAL ret=(-?[0-9]+) (PASS|FAIL)')


class Reader:
    def __init__(self, root, pins=None):
        self.root = root.resolve()
        self.pins = pins
        self.issues = []

    def read(self, name, optional=False):
        try:
            path = (self.root / name).resolve()
            if not path.is_relative_to(self.root):
                raise ValueError('path outside archive')
            raw = path.read_bytes()
            if self.pins is not None:
                expected = self.pins.get(name)
                if expected != hashlib.sha256(raw).hexdigest():
                    raise ValueError('missing or mismatched archive digest')
            return raw
        except FileNotFoundError:
            if not optional:
                self.issues.append(f'{name}: missing')
        except (ValueError, OSError) as exc:
            self.issues.append(f'{name}: {exc}')
        return None

    def obj(self, name, optional=False):
        raw = self.read(name, optional)
        if raw is not None:
            try:
                item = json.loads(raw)
                if isinstance(item, dict):
                    return item
            except ValueError:
                pass
            self.issues.append(f'{name}: invalid JSON object')
        return None


def scan_board(raw):
    boundaries = {}
    faults = []
    local_errors = []
    terminal = None
    markers = (
        ('ats_reboot', 4, b'dbg reboot'), ('uma_boot_init', 6, b'SPI BOOT RESET INITIAL'),
        ('dma_ready', 6, b'SPI DMA READY'), ('rx_precheck', 6, b'P4R10 RX precheck=32 '),
        ('new_ready', 6, b'SPI BOOT SYNC V2 ready'), ('local_command', 4, b'app p4local'),
    )
    for index, line in enumerate(raw.split(b'\n'), 1):
        if not line:
            continue
        tick, port, msg = line.rstrip(b'\r').split(b'\t', 2)
        tick, port = int(tick), int(port)
        for name, channel, token in markers:
            found = msg == token if channel == 4 else msg.startswith(token)
            if port == channel and found and (channel == 4 or 'ats_reboot' in boundaries):
                if name in boundaries:
                    raise ValueError(f'duplicate board UART marker {name}')
                boundaries[name] = tick
        if port == 6 and (match := FAULT.search(msg)):
            faults.append(event(tick, index, msg, int(match[1])))
        if port == 4 and 'local_command' in boundaries:
            if msg.startswith((b'SPI BOOT SYNC unavailable', b'SPI BOOT SYNC FAIL')):
                match = re.search(rb'ret=(-?[0-9]+)', msg)
                local_errors.append(event(tick, index, msg, int(match[1]) if match else None))
            if match := TERMINAL.fullmatch(msg):
                if terminal is not None:
                    raise ValueError('duplicate local terminal')
                terminal = event(tick, index, msg, int(match[1]))
    first = dict(old_session=None, startup=None, new_session=None, unclassified=None)
    for item in sorted(faults, key=lambda row: row['ns']):
        tick = item['ns']
        ats, boot, ready = (boundaries.get(k) for k in ('ats_reboot','uma_boot_init','new_ready'))
        if ready is not None and tick >= ready:
            window = 'new_session'
        elif boot is not None and tick >= boot:
            window = 'startup'
        elif ats is not None and boot is not None and ats <= tick < boot:
            window = 'old_session'
        else:
            window = 'unclassified'
        if first[window] is None:
            first[window] = item
    candidates = [*local_errors, first['startup'], first['new_session']]
    if terminal is not None and terminal['code'] != 0:
        candidates.append(terminal)
    error = min((row for row in candidates if row), key=lambda row: row['ns'], default=None)
    return boundaries, first, error, terminal


def event(tick, index, message, code):
    return dict(ns=tick, line=index, code=code, message=message.decode('utf-8','replace'),
                evidence='ordered/board-uart.tsv')


def write_receipt(reader, intent):
    if intent is None:
        return dict(status='unconfirmed', auto_start=None)
    session = reader.read('uma-flash/session.log') or b''
    download = reader.read('uma-flash/adownload.log') or b''
    sha = intent.get('sha256')
    exits = re.findall(rb'(?m)^(?:aboot SDK|adownload) rc=(-?[0-9]+)\r?$', session)
    successes = [line for line in download.splitlines() if re.search(rb'"status"\s*:\s*"SUCCEEDED"', line)]
    if not (intent.get('mode') == 'APP_ONLY' and isinstance(sha,str) and re.fullmatch(r'[a-f0-9]{64}',sha)
            and b'SHA256='+sha.encode() in session and exits == [b'0'] and len(successes)==1
            and re.search(rb'"path"\s*:\s*"COM7"', successes[0])
            and download.count(b'processing command [flash app app.bin]')==1
            and download.count(b'program "app" done.')==1 and session.count(b'SUCCEEDED: program "app" done')==1):
        reader.issues.append('APP_ONLY write receipt incomplete or inconsistent')
        return dict(status='unconfirmed',auto_start=None)
    boot = (b'PASS: APP_ONLY download and reboot' in session and b'EXIT=0' in session and
            any(b'USB=normal AT_model=True' in line and b'missing=[]' in line for line in session.splitlines()))
    auto = boot and b'Boot verified via Aboot automatic reboot' in session and b'One AT+CFUN=1,1 reset' not in session
    return dict(status='app-only-complete', auto_start=True if auto else None, boot_verified=boot, sha256=sha)


def protected(reader, recovery):
    before = reader.read('preflash-journal.bin')
    after = reader.read('ordered/after-journal.bin')
    user_before = reader.read('preflash-user.bin')
    user_after = reader.read('ordered/after-user.bin')
    fat_before = reader.obj('preflash-fat.json')
    fat_after = reader.obj('ordered/pre-local-fat.json')
    if any(value is None for value in (before, after, user_before, user_after, fat_before, fat_after)):
        return False
    try:
        values = effective_values(user_before)
        return (before == after and journal_state(before, values)[0] == recovery['records']
                and values == effective_values(user_after)
                and fat_before == fat_after and len(fat_before) == recovery['fat_entries'])
    except (ValueError, KeyError, TypeError, struct.error):
        return False


def summarize_round(folder, stage, pins=None):
    reader = Reader(folder, pins)
    files = {path.relative_to(folder).as_posix() for path in folder.rglob('*') if path.is_file()}
    if not stage and files <= {'ordered/path-check.json'}:
        return dict(round=folder.name, status='not-run', pending=[], intents={},
                    preparation=sorted(files), next='keep-slot-unstarted')
    paths = {name: name for name in ROUND_INTENTS}
    paths.update({name:'ordered/'+name for name in ORDERED_INTENTS})
    intents = {key: value for key,path in paths.items() if (value := reader.obj(path+'.once.json')) is not None}
    result = reader.obj('round-result.json', optional=True) or {}
    recovery = reader.obj('ordered/recovery-report.json') or {}
    write = write_receipt(reader,intents.get('uma-install'))
    try:
        windows, faults, error, terminal = scan_board(reader.read('ordered/board-uart.tsv') or b'')
    except ValueError as exc:
        reader.issues.append(f'board UART: {exc}')
        windows, faults, error, terminal = scan_board(b'')
    times = [intents.get(key,{}).get('time_ns') for key in COMMANDS]
    ordered = (all(type(tick) is int and tick > 0 for tick in times) and times == sorted(set(times))
               and all((intents.get(key,{}).get('port'),intents.get(key,{}).get('command')) == pair
                       for key,pair in COMMANDS.items()))
    ats = reader.obj('ordered/ats-ready.json') or {}
    uma = reader.obj('ordered/uma-ready.json') or {}
    msc = reader.obj('ordered/msc-exit.json') or {}
    order = [windows.get(key) for key in ('ats_reboot','uma_boot_init','new_ready','local_command')]
    ready = (all(x is not None for x in order) and order == sorted(set(order))
             and all(windows['uma_boot_init'] < windows.get(key,-1) < windows['new_ready']
                     for key in ('dma_ready','rx_precheck'))
             and ats.get('nor') is True and ats.get('spi') is True and bool(ats.get('version'))
             and uma.get('usb') == 'normal' and uma.get('model') == 'UMA503-V7'
             and uma.get('rx_dma_boot') is True and msc.get('present') is False)
    if not (ready and ordered):
        reader.issues.append('ordered startup, USB exit or command evidence incomplete')
    confirmations = {
        'inventory-ats': bool(reader.obj('preflash.pass.json', optional=True)),
        'sdk-enable': write['status']=='app-only-complete',
        'uma-install': write['status']=='app-only-complete',
        'ats-boot': 'ats_reboot' in windows and ats.get('spi') is True,
        'uma-boot': 'new_ready' in windows and uma.get('rx_dma_boot') is True,
        'local': terminal is not None,
        'recovery': recovery.get('decision') in ('accepted','freeze'),
    }
    pending = [key for key, confirmed in confirmations.items() if key in intents and not confirmed]
    if confirmations['uma-install'] and not write.get('boot_verified'):
        pending.append('uma-startup')
    local = None
    if terminal and terminal['code'] == 0 and b' PASS' in terminal['message'].encode():
        raw = reader.read('ordered/local-uart.tsv')
        if raw is not None:
            try:
                local = local_uart(raw,allow_sha_fallback=True)
                local['sha_engine'] = 'hardware' if local['hardware_sha_check'] else 'software-fallback'
                if (local != result.get('local') or local != recovery.get('local') or
                        terminal['ns'] - windows['local_command'] != local['uart_echo_to_pass_ns']):
                    reader.issues.append('local receipts disagree')
            except (ValueError, KeyError, TypeError) as exc:
                reader.issues.append(f'local UART: {exc}')
    protection = protected(reader,recovery) if local else None
    if local and not protection:
        reader.issues.append('protected readback absent or inconsistent')
    failed = error is not None or recovery.get('decision') == 'freeze' or result.get('decision') == 'freeze'
    accepted = (not failed and local and protection and not pending and not reader.issues
                and write['auto_start'] is True and result.get('downloader_auto_start') is True
                and result.get('round') == folder.name and result.get('decision') == recovery.get('decision') == 'accepted'
                and faults['unclassified'] is None and (not faults['old_session'] or faults['old_session']['code']==-216))
    next_step = 'review-recorded-round' if accepted else 'preserve-intents-review-original-receipts'
    if pending:
        next_step = 'freeze-review-unconfirmed-intents'
    return dict(round=folder.name,status='accepted' if accepted else 'failed' if failed else 'evidence-incomplete',
                recorded_stage=recovery.get('stage') or stage,recorded_reason=recovery.get('reason'),
                failure_reason=error['message'] if error else recovery.get('reason'),first_error=error,
                spi_first=faults,windows_ns=windows,intents=intents,write=write,local=local,local_terminal=terminal,
                protected_readback=protection,pending=pending,issues=reader.issues,
                next=next_step)


def summarize(archive: Path) -> dict:
    """Read the archive once per input file and retain every planned round."""
    reader = Reader(archive)
    top_pins = read_pins(reader, 'SHA256SUMS.txt')
    reader.pins = top_pins
    report = reader.obj('REPORT.json') or {}
    evidence_pins = read_pins(reader, 'EVIDENCE_SHA256SUMS.txt')
    reader.pins = evidence_pins
    group_intent = reader.obj('tmp/oneclick.once.json') or {}
    if group_intent.get('archive') != archive.name or group_intent.get('mode') != 'run':
        reader.issues.append('group intent identity missing or inconsistent')
    stages = {}
    for index,line in enumerate((reader.read('tmp/progress.jsonl',optional=True) or b'').splitlines(),1):
        try:
            entry = json.loads(line)
            if not isinstance(entry.get('round'),str) or not isinstance(entry.get('stage'),str):
                raise ValueError('missing round or stage')
            stages[entry['round']] = entry['stage']
        except (ValueError, AttributeError):
            reader.issues.append(f'progress row {index}: malformed')
    root = reader.root / 'tmp'
    if root.resolve() != root:
        raise ValueError('linked archive tmp directory')
    planned = report.get('rounds_required')
    if type(planned) is not int or not 1 <= planned <= 1000:
        reader.issues.append('planned round count missing or invalid')
        planned = None
    names = set(stages)
    if root.is_dir():
        names.update(path.name for path in root.iterdir() if path.is_dir())
    numbers = set(range(1,(planned or 0)+1))
    numbers.update(int(name[1:]) for name in names if re.fullmatch(r'R[1-9][0-9]*',name))
    rounds = []
    for number in sorted(numbers):
        name = f'R{number}'
        folder = root / name
        if folder.resolve() != folder:
            rounds.append(dict(round=name,status='evidence-incomplete',issues=['linked round directory']))
        else:
            prefix = f'tmp/{name}/'
            pins = {path[len(prefix):]: sha for path,sha in evidence_pins.items() if path.startswith(prefix)}
            rounds.append(summarize_round(folder, stages.get(name), pins))
    tids = {}
    for row in rounds:
        if row['status'] == 'accepted':
            tids.setdefault(row['local']['tid'], []).append(row)
    for matches in tids.values():
        if len(matches) > 1:
            for row in matches:
                row.update(status='evidence-incomplete', next='review-duplicate-local-transaction')
                row['issues'].append('local transaction reused across rounds')
    accepted = sum(row['status']=='accepted' for row in rounds)
    passed = (bool(rounds) and accepted==planned==len(rounds) and report.get('exit_code')==0
              and report.get('decision')=='accepted' and not reader.issues)
    return dict(archive=archive.name,planned=planned,accepted=accepted,status='accepted' if passed else 'review',
                recorded_exit_code=report.get('exit_code'),recorded_stage=report.get('stage'),
                recorded_reason=report.get('reason'),issues=reader.issues,rounds=rounds,
                group_intent={key:group_intent[key] for key in ('archive','mode') if key in group_intent},
                next='review-archive-handoff' if passed else 'preserve-original-actions-and-review-stop-point')


def read_pins(reader, name):
    raw = reader.read(name)
    pins = {}
    for index, line in enumerate((raw or b'').splitlines(), 1):
        try:
            sha, path = line.decode('utf-8-sig').split(maxsplit=1)
            if path in pins or not re.fullmatch(r'[a-f0-9]{64}', sha):
                raise ValueError('invalid or duplicate digest')
            pins[path] = sha
        except ValueError:
            reader.issues.append(f'{name}: invalid row {index}')
    if not pins:
        reader.issues.append(f'{name}: missing digest entries')
    return pins


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    args = parser.parse_args(argv)
    if not args.archive.is_dir():
        parser.error('archive directory required')
    try:
        data = summarize(args.archive)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(data,indent=2,sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
