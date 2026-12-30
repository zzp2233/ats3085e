"""Serial APP_ONLY restore rounds with receipts and explicit continuation."""
import argparse
import json
import msvcrt
import sys
import time
from pathlib import Path

import startup_recovery as recovery
from uma_restore_round import PACKAGE, UMA, audit, board, prepare, verify_reference, writer


def load(path):
    return json.loads(path.read_bytes())


def write_receipt(folder, uma):
    intent = load(folder / 'uma-install.once.json')
    audit.require(intent['sha256'] == board.UMA_SHA and intent['mode'] == 'APP_ONLY', 'APP_ONLY intent identity')
    flash = folder / 'uma-flash'
    session = (flash / 'session.log').read_bytes()
    sdk = (folder/'sdk-enable.once.json').is_file()
    key = b'aboot SDK rc=0' if sdk else b'adownload rc=0'
    audit.require(session.splitlines().count(key) == 1, 'original downloader exit missing or ambiguous')
    uma.check_receipt((flash / 'adownload.log').read_bytes(), 'COM7')
    return (b'PASS: APP_ONLY download and reboot' in session and b'EXIT=0' in session
            and b'One AT+CFUN=1,1 reset' not in session and b'Boot verified via AT recovery' not in session)


def replay_round(folder, uma):
    report = load(folder / 'round-result.json')
    auto = write_receipt(folder, uma)
    ordered = folder / 'ordered'
    result = load(ordered / 'recovery-report.json')
    local = recovery.replay_transfer((ordered / 'local-uart.tsv').read_bytes())
    audit.require(result['decision'] == report['decision'] == 'accepted' and result['local'] == local
                  and report['local'] == local and report['downloader_auto_start'] == auto, 'round receipt mismatch')
    audit.require(result['records'] == 199 and result['fat_entries'] == 96, 'protected counts differ')
    audit.require((ordered / 'after-journal.bin').read_bytes() == (folder / 'preflash-journal.bin').read_bytes() and
                  audit.effective_values((ordered / 'after-user.bin').read_bytes()) ==
                  audit.effective_values((folder / 'preflash-user.bin').read_bytes()) and
                  load(ordered / 'pre-local-fat.json') == load(folder / 'preflash-fat.json'), 'protected readbacks differ')
    return report


def resume_allowed(folder):
    ordered = folder / 'ordered'
    return (folder / 'uma-install.once.json').is_file() and (folder / 'preflash.pass.json').is_file() and not any(
        path.name != 'path-check.json' for path in ordered.iterdir())


def run_round(source, folder, expected, adapters, resume, *, progress=lambda stage: None, require_auto=False):
    uma = adapters[3]
    start = time.monotonic()
    timings = {}
    details = {}
    if resume:
        audit.require(resume_allowed(folder), 'existing action or incomplete pre-write evidence')
    else:
        progress('preflight')
        prepare(source, folder, expected, adapters, timings=details.setdefault('preflash', {}))
        timings['preflight'] = time.monotonic() - start
        tick = time.monotonic()
        progress('writer')
        try:
            writer(uma, folder, use_sdk=require_auto)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f'{folder.name} writer stopped: {exc}', flush=True)
        timings['write_and_auto_start'] = time.monotonic() - tick
    progress('write-receipt')
    with board.measure(details, 'write_receipt_and_usb'):
        uma.check_idle()
        auto = write_receipt(folder, uma)
        usb_state = uma.usb_state(board.UMA_USB)
    if usb_state != 'normal':
        decision = dict(decision='freeze', stage='after-confirmed-write', observed_usb=usb_state,
                        write='app-only-complete', downloader_auto_start=auto,
                        seconds=timings, invocation_seconds=time.monotonic() - start)
        audit.persist_once(folder / 'freeze-after-write.json', decision)
        raise ValueError('UMA runtime USB unavailable after original write; freeze')
    if require_auto and not resume:
        audit.require(auto, 'confirmed APP write without downloader auto-start proof; freeze for independent review')
    tick = time.monotonic()
    progress('ordered-start')
    audit.require(recovery.run(source, folder / 'ordered') == 0, 'ordered acceptance failed; inspect original receipts')
    timings['ordered_acceptance'] = time.monotonic() - tick
    evidence = load(folder / 'ordered/recovery-report.json')
    details['ordered'] = evidence.get('timing_detail_seconds', {})
    result = dict(decision='accepted', round=folder.name, downloader_auto_start=auto, resumed=resume, local=evidence['local'],
                  seconds=timings, timing_detail_seconds=details, invocation_seconds=time.monotonic() - start)
    audit.persist_once(folder / 'round-result.json', result)
    progress('round-replay')
    return replay_round(folder, uma)


def counts_for_series(report):
    return (report.get('decision') == 'accepted' and report.get('downloader_auto_start') is True
            and report.get('resumed') is False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('run', 'resume', 'replay'))
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--authorize-five-rounds', action='store_true')
    args = parser.parse_args(argv)
    try:
        root = args.output.resolve(strict=True)
        rounds = [root / f'R{number}' for number in range(1, 6)]
        audit.require(root.name == 'tmp' and (root.parent / 'BOARD_TEST.md').is_file(), 'round operation sheet required')
        expected = board.verify_source(args.source)
        verify_reference(args.source)
        if args.mode == 'replay':
            from flash_boards import load_uma
            uma = load_uma(UMA)
            for folder in rounds:
                if not (folder / 'round-result.json').is_file():
                    if (folder / 'freeze-after-write.json').is_file():
                        frozen = load(folder / 'freeze-after-write.json')
                        audit.require(frozen['downloader_auto_start'] == write_receipt(folder, uma), 'frozen write receipt mismatch')
                        print(json.dumps(dict(frozen, round=folder.name), ensure_ascii=True), flush=True)
                    elif (folder / 'uma-install.once.json').is_file():
                        auto = write_receipt(folder, uma)
                        print(json.dumps(dict(round=folder.name, decision='pending-or-frozen',
                                              write='app-only-complete', downloader_auto_start=auto)), flush=True)
                    else:
                        print(f'{folder.name}: pending or frozen')
                    return 3
                result = replay_round(folder, uma)
                print(json.dumps(result, ensure_ascii=True), flush=True)
                if not counts_for_series(result):
                    return 3
            return 0
        audit.require(args.authorize_five_rounds, 'five-round authorization required')
        with (root / 'series.lease').open('a+b') as lease:
            lease.seek(0)
            msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            if args.mode == 'run':
                audit.require(all(not path.exists() for path in rounds), 'existing series directories')
                for folder in rounds:
                    folder.mkdir()
                    (folder / 'ordered').mkdir()
            for folder in rounds:
                audit.require(folder.is_dir() and (folder / 'ordered').is_dir() and
                              folder.resolve() == folder and (folder / 'ordered').resolve() == folder / 'ordered',
                              'round output directory identity')
                if args.mode == 'run':
                    audit.persist_once(folder / 'ordered' / 'path-check.json', {'directory_ready': True})
            adapters = board.adapters(UMA)
            uma = adapters[3]
            uma.validate(PACKAGE.read_bytes(), board.UMA_SHA)
            seen = set()
            for folder in rounds:
                if (folder / 'round-result.json').is_file():
                    result = replay_round(folder, uma)
                else:
                    pending = any(path.name != 'ordered' for path in folder.iterdir())
                    audit.require(pending == (args.mode == 'resume'), 'resume requires an existing write; no new round')
                    print(f'{folder.name} start', flush=True)
                    result = run_round(args.source, folder, expected, adapters, pending)
                tid = result['local']['tid']
                audit.require(tid not in seen, 'duplicate transaction identifier across rounds')
                seen.add(tid)
                print(json.dumps(result, ensure_ascii=True), flush=True)
                if not counts_for_series(result):
                    print('Ordered check only. Unattended series interrupted.', flush=True)
                    return 3
            return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f'freeze: {exc}', file=sys.stderr, flush=True)
        return 3


if __name__ == '__main__':
    sys.exit(main())
