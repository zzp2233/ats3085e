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


def verify_terminal(source, out):
    expected = board.verify_source(source)
    verify_reference(source)
    history = json.loads((out / 'recovery-report.json').read_bytes())
    audit.require(history['stage'] == 'local-once' and (out / 'local.once.json').is_file() and
                  history['reason'].startswith('missing or duplicate UART evidence: P4SHA VERIFY'),
                  'original SHA-parser stop required')
    parsed = replay_transfer((out / 'local-uart.tsv').read_bytes())
    audit.require(parsed['sha_engine'] == 'software-fallback', 'fallback receipt required')
    audit.persist_once(out / 'readback.once.json', {'mode': 'read-only', 'tid': parsed['tid']})
    start = time.perf_counter()
    Capture, storage, _, uma, usb, _ = board.adapters(UMA)
    uma.check_idle()
    audit.require(uma.usb_state(board.UMA_USB) == 'normal' and not usb(board.ATS_USB), 'original final USB state required')
    with Capture() as cap:
        try:
            cap.at(b'AT+CGMM', rb'^UMA503-V7$')
            cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')
            records = board.inspect_board(cap, storage, FIRMWARE, expected, out, 'after')
            cap.guard()
        finally:
            with (out / 'readback-uart.tsv').open('xb') as stream:
                stream.write(board.uart_bytes(cap.lines[:]))
    result = {'decision': 'accepted-with-sha-fallback', 'records': records, 'local': parsed,
              'readback_seconds': round(time.perf_counter()-start, 6)}
    audit.persist_once(out / 'final-readback.json', result)
    print(json.dumps(result, indent=2), flush=True)
    return 0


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
    expected = board.verify_source(source)
    verify_reference(source)
    original = audit.archived_status(audit.Evidence(source), board.VERSION, board.ATS_SHA, board.UMA_SHA)
    rom = decision(original['uma']['observed_usb'], False, False)
    audit.require(rom == 'freeze' and original['uma']['write'] == 'app-only-complete', 'original ROM receipt')
    Capture, storage, inventory, uma, usb, eject = board.adapters(UMA)
    uma.check_idle()
    report = {'decision': 'freeze', 'historical_rom': rom, 'scenario': 'missing startup receipt in supplied input',
              'writes': 0, 'stage': 'precheck', 'seconds': {}}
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
        deadline = time.monotonic() + 15
        while not usb(board.ATS_USB) and time.monotonic() < deadline:
            cap.guard()
            time.sleep(.2)
        devices = usb(board.ATS_USB)
        audit.require(len(devices) == 1 and devices == usb(None), 'unique ATS MSC required')
        device, = devices
        audit.require('PID_B00B' in device, 'expected ATS MSC')
        volume = board.volume_path()
        fat = inventory(volume)
        audit.require(fat == expected[2] and (volume / 'p4large35.m4a').stat().st_size == audit.SIZE, 'FAT or recording differs')
        audit.persist_once(out / 'pre-local-fat.json', fat)
        eject(device)
        deadline = time.monotonic() + 12
        while usb(board.ATS_USB):
            audit.require(time.monotonic() < deadline, 'MSC still present')
            time.sleep(.2)
        audit.persist_once(out / 'msc-exit.json', {'present': False})

    audit.persist_once(out / 'recovery.once.json', {'time_ns': time.time_ns(), 'scenario': report['scenario']})
    try:
        state = uma.usb_state(board.UMA_USB)
        report['initial_usb'] = state
        audit.require(state == 'normal', 'normal USB required for AT recovery')
        with Capture() as cap:
            try:
                time.sleep(4)
                cap.guard()
                runtime(cap)
                report['branch'] = decision(state, True, False)
                report['records'] = board.inspect_board(cap, storage, FIRMWARE, expected, out, 'before')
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
                inventory_and_eject()
                report['fat_entries'] = len(expected[2])
                step('local-once')
                idx = board.send_once(cap, out, b'app p4local')
                _, terminal, _ = cap.wait(4, idx, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
                audit.require(terminal.data == b'W52 LOCAL ret=0 PASS', 'local transfer failed')
                time.sleep(12)
                cap.guard()
                raw = board.uart_bytes(cap.lines[idx:])
                with (out / 'local-uart.tsv').open('xb') as stream:
                    stream.write(raw)
                report['local'] = replay_transfer(raw)
                step('post-local')
                board.inspect_board(cap, storage, FIRMWARE, expected, out, 'after')
                runtime(cap)
                audit.require(not usb(board.ATS_USB) and uma.usb_state(board.UMA_USB) == 'normal', 'final USB state')
                cap.guard()
                report['decision'] = 'accepted'
            finally:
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
    args = parser.parse_args(argv)
    if not args.authorize_missing_receipt:
        return 3
    try:
        if args.readback_only:
            return verify_terminal(args.source, args.output)
        return run(args.source, args.output)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    sys.exit(main())
