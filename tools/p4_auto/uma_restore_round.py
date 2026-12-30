"""One authorized R10 APP_ONLY write followed by ordered board acceptance."""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import local_board as board

audit = board.audit
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
PACKAGE = UMA / ('artifacts/board_test/V2/P4_V2_0/V2.0.17/live/'
                 'P4_V2_0_V2.0.17_DIAG_UMA503_R10_LIVE_APP_ONLY.zip')
FIRMWARE = board.ROOT / '.local/resync01/w52/_firmware'


def verify_reference(source):
    info = json.loads((source.parent.parent / 'V2.0.20/L64/build.json').read_bytes())
    audit.require(info['sha256'] == board.ATS_SHA, 'L64 receipt identity')
    for name, addr in (('ota_firmware/app.bin', 0x24000), ('bin/param.bin', 0x1000)):
        audit.require(hashlib.sha256((FIRMWARE / name).read_bytes()).hexdigest() == info['payloads'][str(addr)],
                      'L64 reference contents differ')


def prepare(source, out, expected, adapters, *, allow_inventory_boot=True, timings=None):
    seconds = {} if timings is None else timings
    Capture, storage, inventory, uma, usb, _ = adapters
    with board.measure(seconds, 'initial_usb_and_idle'):
        uma.check_idle()
        audit.require(uma.usb_state(board.UMA_USB) == 'normal', 'UMA runtime USB required')
    with Capture() as cap:
        try:
            with board.measure(seconds, 'initial_observation'):
                board.observe_initial_uart(cap)
            with board.measure(seconds, 'initial_at'):
                cap.at(b'AT+CGMM', rb'^UMA503-V7$')
                cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')
            count = board.inspect_board(cap, storage, FIRMWARE, expected, out, 'preflash', timings=seconds)
            if not usb(board.ATS_USB):
                with board.measure(seconds, 'inventory_ats_boot'):
                    audit.require(allow_inventory_boot, 'awaiting MSC from original inventory boot')
                    audit.require(not usb(None), 'unexpected Actions USB device')
                    cap.guard()
                    audit.persist_once(out / 'inventory-ats.once.json', {'reason': 'show the safely ejected ATS MSC for preflash FAT readback'})
                    # Preserve any old-peer fault seen only during the ATS restart.
                    cap.fault_start = sys.maxsize
                    idx = cap.authorized_send(4, b'dbg reboot')
                    for marker in (board.VERSION.encode(), b'fs (/NOR:) init success', b'spi2_rc=0'):
                        cap.wait(4, idx, re.escape(marker), 45)
                    cap.guard()
            with board.measure(seconds, 'fat_and_recording'):
                volume, fat = wait_inventory(cap, usb, inventory, timings=seconds)
                audit.require(fat == expected[2] and (volume / 'p4large35.m4a').stat().st_size == audit.SIZE,
                              'FAT or original audio differs')
                audit.persist_once(out / 'preflash-fat.json', fat)
                cap.guard()
        finally:
            with board.measure(seconds, 'uart_archive'):
                with (out / 'preflash-uart.tsv').open('xb') as stream:
                    stream.write(board.uart_bytes(cap.lines[:]))
    audit.persist_once(out / 'preflash.pass.json', {'records': count, 'fat_entries': len(fat), 'source': source.name,
                                                   'timing_detail_seconds': seconds})


def wait_inventory(cap, usb, inventory, timeout=25, *, timings=None):
    seconds = {} if timings is None else timings
    with board.measure(seconds, 'fat_volume_ready'):
        volume = wait_inventory_volume(cap, usb, timeout)
    with board.measure(seconds, 'fat_inventory_read'):
        return volume, inventory(volume)


def wait_inventory_volume(cap, usb, timeout):
    deadline = time.monotonic() + timeout
    while True:
        cap.guard()
        devices = usb(board.ATS_USB)
        audit.require(devices == usb(None) and len(devices) <= 1 and all('PID_B00B' in d for d in devices),
                      'unexpected ATS USB device during disk wait')
        if devices:
            try:
                volume = board.volume_path()
            except (RuntimeError, ValueError) as exc:
                if str(exc) != 'expected unique pinned ATS FAT volume':
                    raise
            else:
                if (volume / 'p4large35.m4a').is_file():
                    return volume
        audit.require(time.monotonic() < deadline, 'ATS MSC or original recording did not become ready')
        time.sleep(.25)


def writer(uma, out, *, use_sdk=False):
    uma.validate(PACKAGE.read_bytes(), board.UMA_SHA)
    audit.require((out / 'preflash.pass.json').is_file(), 'preflight required')
    dest = out / 'uma-flash'
    dest.mkdir()
    audit.persist_once(out / 'uma-install.once.json', {'sha256': board.UMA_SHA, 'time_ns': time.time_ns(), 'mode': 'APP_ONLY'})
    with (dest / 'session.log').open('x', encoding='utf8') as stream:
        def note(msg):
            print(msg, file=stream, flush=True)
            print(msg, flush=True)
        try:
            if use_sdk:
                import uma_sdk
                uma_sdk.run(uma, dest, note)
            else:
                uma.run(SimpleNamespace(zip=PACKAGE, sha256=board.UMA_SHA, at='COM5', log='COM6', tool=uma.TOOL,
                                        check=False), dest, note)
        except BaseException:
            note('EXIT=1')
            raise
        note('EXIT=0')
    uma.check_receipt((dest / 'adownload.log').read_bytes(), 'COM7')
    audit.require(uma.usb_state(board.UMA_USB) == 'normal', 'UMA runtime USB missing after writer')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--authorize', action='store_true')
    parser.add_argument('--resume-preflash', action='store_true')
    args = parser.parse_args(argv)
    if not args.authorize:
        return 3
    out = args.output.resolve(strict=True)
    audit.require(out.name == 'tmp' and (out.parent / 'BOARD_TEST.md').is_file(), 'registered operation sheet required')
    if args.resume_preflash:
        original = json.loads((out / 'round-report.json').read_bytes())
        audit.require(original['stage'] == 'preflash' and original['decision'] == 'freeze' and
                      {p.name for p in out.rglob('*.once.json')} == {'round.once.json', 'inventory-ats.once.json'},
                      'preflash-only continuation evidence required')
        out = out / 'continuation'
        out.mkdir()
    else:
        audit.require(not any(out.rglob('*.once.json')), 'recorded prior action intent')
    start = time.perf_counter()
    report = {'decision': 'freeze', 'stage': 'preflash', 'seconds': {}}
    tick = start
    try:
        expected = board.verify_source(args.source)
        verify_reference(args.source)
        adapters = board.adapters(UMA)
        uma = adapters[3]
        uma.validate(PACKAGE.read_bytes(), board.UMA_SHA)
        audit.persist_once(out / 'round.once.json', {'time_ns': time.time_ns(), 'archive': out.parent.name})
        prepare(args.source, out, expected, adapters, allow_inventory_boot=not args.resume_preflash)
        report['seconds']['preflash'] = round(time.perf_counter()-tick, 6)
        tick = time.perf_counter()
        report['stage'] = 'uma-write-and-auto-start'
        writer(uma, out)
        report['seconds']['uma-write-and-auto-start'] = round(time.perf_counter()-tick, 6)
        tick = time.perf_counter()
        report['stage'] = 'ordered-local'
        # local_board expects a direct child of the round's tmp directory.
        round_tmp = out.parent if args.resume_preflash else out
        dest = round_tmp / 'ordered-local'
        dest.mkdir()
        audit.require(board.run(SimpleNamespace(source=args.source, output=dest, firmware=FIRMWARE, uma_root=UMA)) == 0,
                      'ordered local acceptance failed')
        report['decision'] = 'accepted'
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AssertionError) as exc:
        report['reason'] = str(exc) or type(exc).__name__
        try:
            report['uma_usb'] = uma.usb_state(board.UMA_USB)
        except (NameError, OSError, ValueError, RuntimeError):
            report['uma_usb'] = 'unknown'
    report['seconds'][report['stage']] = round(time.perf_counter()-tick, 6)
    report['total_seconds'] = round(time.perf_counter()-start, 6)
    audit.persist_once(out / 'round-report.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report['decision'] == 'accepted' else 3


if __name__ == '__main__':
    sys.exit(main())
