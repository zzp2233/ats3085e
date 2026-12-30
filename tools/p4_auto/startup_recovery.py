"""Recover missing startup evidence with one ordered, no-write board check."""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import local_board as board
from uma_restore_round import FIRMWARE, UMA, verify_reference

audit = board.audit


def decision(usb, at, startup):
    if usb != 'normal' or not at:
        return 'freeze'
    return 'already-ready' if startup else 'ordered-soft-recovery'


def replay_transfer(raw):
    """Validate the unchanged transfer, with explicit evidence for a SHA fallback."""
    marker = b'P4SHA VERIFY stage=local engine=fallback rc=0 '
    if marker not in raw:
        return dict(audit.local_uart(raw), sha_engine='hardware')
    matches = (b'P4SHA ERROR stage=local engine=hw rc=-116 ',
               b'P4SHA TIMEOUT stage=local ', b'P4SHA STOP stage=local rc=0 confirmed=1 ', marker)
    audit.require(all(raw.count(item) == 1 for item in matches), 'incomplete SHA fallback evidence')
    offsets = [raw.index(item) for item in matches]
    audit.require(offsets == sorted(offsets), 'out-of-order SHA fallback evidence')
    # The shared UART validator checks the rest of the transaction and timestamps.
    parsed = audit.local_uart(raw, allow_sha_fallback=True)
    return dict(parsed, hardware_sha_check=False, sha_engine='software-fallback', hardware_sha_rc=-116)


SPLIT_ERROR = 'not enough values to unpack (expected 3, got 1)'


def split_stop_receipt(out):
    archive = out.parents[2]
    audit.require(archive.name == 'L192' and out == archive / 'tmp/R1/ordered', 'L192 R1 path required')
    evidence = audit.Evidence(archive, 'R1_RESUME_SHA256SUMS.txt')
    prefix = 'tmp/R1/ordered/'
    history = evidence.obj(prefix + 'recovery-report.json')
    audit.require(history['decision'] == 'freeze' and history['stage'] == 'local-once' and
                  history['reason'] == SPLIT_ERROR and history['writes'] == 0, 'original UART split stop required')
    lock = evidence.obj(prefix + 'local.once.json')
    audit.require(lock['port'] == 4 and lock['command'] == 'app p4local', 'original local intent required')
    raw = evidence.read(prefix + 'local-uart.tsv')
    try:
        for row in raw.splitlines():
            if row.strip():
                _, _, _ = row.split(b'\t', 2)
    except ValueError as exc:
        audit.require(str(exc) == SPLIT_ERROR, 'original UART split error not reproduced')
    else:
        raise ValueError('original UART split error not reproduced')
    parsed = replay_transfer(raw)
    audit.require(parsed['hardware_sha_check'] and parsed['tid'] == 346457306,
                  'original R1 hardware SHA and transaction required')
    return parsed


def verify_terminal(source, out, *, l192_split_stop=False):
    out = out.resolve(strict=True)
    expected = board.verify_source(source)
    verify_reference(source)
    if l192_split_stop:
        parsed = split_stop_receipt(out)
        audit.require((out.parents[2] / 'R1_FINAL_READBACK_BOARD_TEST.md').is_file(), 'operation sheet required')
        decision_label = 'accepted-readback-after-uart-split-stop'
        for name in ('after-user.bin', 'after-journal.bin', 'readback-uart.tsv', 'final-readback.json'):
            audit.require(not (out / name).exists(), 'readback output already exists: ' + name)
    else:
        parsed = fallback_stop_receipt(out)
        decision_label = 'accepted-with-sha-fallback'
    audit.persist_once(out / 'readback.once.json', {'mode': 'read-only', 'tid': parsed['tid'],
                                                   'receipt': decision_label})
    start = time.perf_counter()
    Capture, storage, _, uma, usb, _ = board.adapters(UMA)
    uma.check_idle()
    audit.require(uma.usb_state(board.UMA_USB) == 'normal' and not usb(board.ATS_USB), 'original final USB state required')
    with Capture() as cap:
        try:
            cap.at(b'AT+CGMM', rb'^UMA503-V7$')
            cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')
            records = board.inspect_board(cap, storage, FIRMWARE, expected, out, 'after')
            if l192_split_stop:
                cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')
                uma.check_idle()
                audit.require(uma.usb_state(board.UMA_USB) == 'normal' and not usb(board.ATS_USB), 'final USB state')
            cap.guard()
        finally:
            with (out / 'readback-uart.tsv').open('xb') as stream:
                stream.write(board.uart_bytes(cap.lines[:]))
    result = {'decision': decision_label, 'records': records, 'local': parsed,
              'readback_seconds': round(time.perf_counter()-start, 6)}
    if l192_split_stop:
        result.update(manual_intervention=True, consecutive_passes=0, rounds_required=5)
    audit.persist_once(out / 'final-readback.json', result)
    print(json.dumps(result, indent=2), flush=True)
    return 0


def fallback_stop_receipt(out):
    history = json.loads((out / 'recovery-report.json').read_bytes())
    audit.require(history['stage'] == 'local-once' and (out / 'local.once.json').is_file() and
                  history['reason'].startswith('missing or duplicate UART evidence: P4SHA VERIFY'),
                  'original SHA-parser stop required')
    parsed = replay_transfer((out / 'local-uart.tsv').read_bytes())
    audit.require(parsed['sha_engine'] == 'software-fallback', 'fallback receipt required')
    return parsed


def wait_for_remount(cap, start):
    """Only accept fresh ATS events after this eject, never the first boot."""
    deadline = time.monotonic() + 12
    for marker in (b'fs (/NOR:) init success', b'bt init ok!', b'Ble start adv'):
        _, _, start = cap.wait(4, start, re.escape(marker), max(0, deadline-time.monotonic()))
        cap.guard()
    return start


def run(source, out, *, ats_write_ready=False):
    out = out.resolve(strict=True)
    tmp = next((p for p in (out, *out.parents) if p.name == 'tmp'), None)
    audit.require(tmp is not None, 'round tmp directory required')
    archive = tmp.parent
    audit.require((archive / 'BOARD_TEST.md').is_file() and (archive / 'tmp').resolve() in (out, *out.parents),
                  'operation sheet required')
    if ats_write_ready:
        proof = json.loads((out.parent / 'ats-write-ready.json').read_bytes())
        audit.require(proof['version'] == board.VERSION and proof['nor'] and proof['spi'], 'ATS write startup required')
    audit.require(not any(out.rglob('*.once.json')), 'prior action intent exists')
    details = {}
    with board.measure(details, 'archive_reference'):
        expected, original = board.source_receipts(source)
        verify_reference(source)
    rom = decision(original['uma']['observed_usb'], False, False)
    audit.require(rom == 'freeze' and original['uma']['write'] == 'app-only-complete', 'original ROM receipt')
    with board.measure(details, 'open_adapters_and_idle_check'):
        Capture, storage, inventory, uma, usb, eject = board.adapters(UMA)
        uma.check_idle()
    report = {'decision': 'freeze', 'historical_rom': rom, 'scenario': 'missing startup receipt in supplied input',
              'writes': 0, 'stage': 'precheck', 'seconds': {}, 'timing_detail_seconds': details}
    before_seconds = details['before'] = {}
    after_seconds = details['after'] = {}
    start = tick = time.perf_counter()

    def step(name):
        nonlocal tick
        report['seconds'][report['stage']] = round(time.perf_counter()-tick, 6)
        tick = time.perf_counter()
        report['stage'] = name
        print(name, flush=True)

    def runtime(cap):
        cap.at(b'AT+CGMM', rb'^UMA503-V7$')
        cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')

    def inventory_and_eject():
        with board.measure(details, 'pre_local_msc_ready'):
            deadline = time.monotonic() + 15
            while not usb(board.ATS_USB) and time.monotonic() < deadline:
                cap.guard()
                time.sleep(.2)
            devices = usb(board.ATS_USB)
            audit.require(len(devices) == 1 and devices == usb(None), 'unique ATS MSC required')
            device, = devices
            audit.require('PID_B00B' in device, 'expected ATS MSC')
        with board.measure(details, 'pre_local_fat_and_recording'):
            volume = board.volume_path()
            fat = inventory(volume)
            audit.require(fat == expected[2] and (volume / 'p4large35.m4a').stat().st_size == audit.SIZE, 'FAT or recording differs')
            audit.persist_once(out / 'pre-local-fat.json', fat)
        with board.measure(details, 'pre_local_msc_eject'):
            cursor = len(cap.lines)
            eject(device)
            deadline = time.monotonic() + 12
            while usb(board.ATS_USB):
                audit.require(time.monotonic() < deadline, 'MSC still present')
                time.sleep(.2)
            audit.persist_once(out / 'msc-exit.json', {'present': False})
        return cursor

    audit.persist_once(out / 'recovery.once.json', {'time_ns': time.time_ns(), 'scenario': report['scenario']})
    try:
        state = uma.usb_state(board.UMA_USB)
        report['initial_usb'] = state
        audit.require(state == 'normal', 'normal USB required for AT recovery')
        with Capture() as cap:
            try:
                with board.measure(before_seconds, 'initial_observation'):
                    board.observe_initial_uart(cap)
                with board.measure(before_seconds, 'initial_at'):
                    runtime(cap)
                report['branch'] = decision(state, True, False)
                report['records'] = board.inspect_board(cap, storage, FIRMWARE, expected, out, 'before', timings=before_seconds)
                step('ats-first')
                if not ats_write_ready:
                    devices = usb(board.ATS_USB)
                    audit.require(devices == usb(None) and len(devices) <= 1, 'unexpected ATS USB devices')
                    if devices:
                        device, = devices
                        audit.require('PID_B00B' in device, 'expected ATS MSC')
                        eject(device)
                    deadline = time.monotonic() + 12
                    while usb(board.ATS_USB):
                        audit.require(time.monotonic() < deadline, 'MSC still present before ATS boot')
                        time.sleep(.2)
                    audit.persist_once(out / 'before-fat.json', {'msc_absent': True, 'inventory_stage': 'after ordered boot'})
                    cap.fault_start = sys.maxsize
                    idx = board.send_once(cap, out, b'dbg reboot')
                    for marker in (board.VERSION.encode(), b'fs (/NOR:) init success', b'spi2_rc=0'):
                        cap.wait(4, idx, re.escape(marker), 45)
                    cap.guard()
                audit.persist_once(out / 'ats-ready.json', {'version': board.VERSION, 'nor': True, 'spi': True,
                                                          'from_writer': ats_write_ready})
                step('uma-second')
                idx = board.send_once(cap, out, b'AT+CFUN=1,1')
                cap.fault_start = idx
                for marker in audit.UMA_MARKERS:
                    cap.wait(6, idx, re.escape(marker), 55)
                audit.require(uma.usb_state(board.UMA_USB) == 'normal', 'UMA USB after reset')
                runtime(cap)
                cap.guard()
                audit.persist_once(out / 'uma-ready.json', {'usb': 'normal', 'model': 'UMA503-V7', 'rx_dma_boot': True})
                step('fat-and-eject')
                cursor = inventory_and_eject()
                report['fat_entries'] = len(expected[2])
                if (tmp / 'oneclick.once.json').is_file():
                    step('ats-remount')
                    end = wait_for_remount(cap, cursor)
                    audit.require(not usb(board.ATS_USB), 'MSC returned before local transfer')
                    audit.persist_once(out / 'remount-ready.json', {'start': cursor, 'end': end})
                step('local-once')
                with board.measure(details, 'local_command_to_terminal'):
                    idx = board.send_once(cap, out, b'app p4local')
                    _, terminal, _ = cap.wait(4, idx, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
                if terminal.data != b'W52 LOCAL ret=0 PASS':
                    with (out / 'local-uart.tsv').open('xb') as stream:
                        stream.write(board.uart_bytes(cap.lines[idx:]))
                    raise ValueError('local transfer failed: ' + terminal.data.decode('ascii', 'replace'))
                with board.measure(details, 'post_terminal_observation'):
                    time.sleep(12)
                cap.guard()
                with board.measure(details, 'local_uart_archive_and_replay'):
                    raw = board.uart_bytes(cap.lines[idx:])
                    with (out / 'local-uart.tsv').open('xb') as stream:
                        stream.write(raw)
                    report['local'] = replay_transfer(raw)
                step('post-local')
                board.inspect_board(cap, storage, FIRMWARE, expected, out, 'after', timings=after_seconds)
                with board.measure(after_seconds, 'final_at_and_usb'):
                    runtime(cap)
                    audit.require(not usb(board.ATS_USB) and uma.usb_state(board.UMA_USB) == 'normal', 'final USB state')
                cap.guard()
                report['decision'] = 'accepted'
            finally:
                with board.measure(details, 'board_uart_archive'):
                    with (out / 'board-uart.tsv').open('xb') as stream:
                        stream.write(board.uart_bytes(cap.lines[:]))
    except (OSError, RuntimeError, ValueError, KeyError, AssertionError, KeyboardInterrupt) as exc:
        report['reason'] = str(exc) or type(exc).__name__
    report['seconds'][report['stage']] = round(time.perf_counter()-tick, 6)
    report['elapsed_seconds'] = round(time.perf_counter()-start, 6)
    audit.persist_once(out / 'recovery-report.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report['decision'] == 'accepted' else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--authorize-missing-receipt', action='store_true')
    parser.add_argument('--readback-only', action='store_true')
    parser.add_argument('--l192-r1-uart-split-stop', action='store_true')
    args = parser.parse_args(argv)
    if args.l192_r1_uart_split_stop and not args.readback_only:
        parser.error('--l192-r1-uart-split-stop requires --readback-only')
    if not args.authorize_missing_receipt:
        return 3
    try:
        if args.readback_only:
            return verify_terminal(args.source, args.output, l192_split_stop=args.l192_r1_uart_split_stop)
        return run(args.source, args.output)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    sys.exit(main())
