"""Resume a protected R10 restore with one ordered soft boot and local check."""
import argparse
import hashlib
import json
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import local_accept as audit

ROOT = Path(__file__).resolve().parents[2]
ATS_USB = 'PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)'
UMA_USB = 'Port_#0013.Hub_#0001'
VERSION = '1.00_2612291336'
ATS_SHA = 'ff24049d35ec67f4f4fc60e9f48b0d93e9af0032625ad1d68d7eba78f564ae46'
UMA_SHA = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
AT_READ = {b'AT+CGMM', b'AT+CFUN?', b'AT+CGATT?', b'AT+CEREG?'}
ACTIONS = {b'dbg reboot': (4, 'ats-boot'), b'AT+CFUN=1,1': (5, 'uma-boot'), b'app p4local': (4, 'local')}


def verify_source(archive):
    return source_receipts(archive)[0]


def source_receipts(archive):
    evidence = audit.Evidence(archive)
    report = audit.archived_status(evidence, VERSION, ATS_SHA, UMA_SHA)
    audit.require(report['uma']['write'] == 'app-only-complete' and report['ats']['boot'] == 'ready', 'original writer receipts')
    base = 'protection/after-ats/'
    protected = (evidence.read(base + 'journal.bin'), audit.effective_values(evidence.read(base + 'user.bin')),
                 evidence.obj(base + 'fat.json'))
    return protected, report


@contextmanager
def measure(seconds, label):
    start = time.perf_counter()
    try:
        yield
    finally:
        seconds[label] = round(time.perf_counter() - start, 6)


class CaptureGuard:
    """Check each append-only UART row once per applicable guard window."""

    def __init__(self):
        self.activity_end = 0
        self.fault_start = None
        self.fault_end = 0

    def check(self, lines, fault_start):
        end = len(lines)
        audit.require(not any(audit.ACTIVITY.search(row.data) for row in lines[self.activity_end:end]),
                      'unexpected P4 business activity')
        self.activity_end = end
        start = max(fault_start, self.fault_end) if self.fault_start == fault_start else fault_start
        audit.require(not any(audit.SPI_FAULT.search(row.data) for row in lines[start:end]),
                      'SPI fault in active window')
        self.fault_start = fault_start
        self.fault_end = end


def observe_initial_uart(cap, timeout=4):
    """Wait for traffic from both boards or the original observation deadline."""
    deadline = time.monotonic() + timeout
    observed = set()
    cursor = 0
    with cap.cv:
        while True:
            cap.guard()
            end = len(cap.lines)
            observed.update(row.port for row in cap.lines[cursor:end] if row.data.strip())
            cursor = end
            left = deadline - time.monotonic()
            if {4, 6} <= observed or left <= 0:
                return
            cap.cv.wait(left)


def safe_read(port, command):
    return port == 5 and command in AT_READ or port == 4 and (
        command == bytes((3,)) or re.fullmatch(rb'dbg fread spi_flash 0x[0-9a-f]+', command) is not None)


def ready_paths(out, command):
    if command == b'AT+CFUN=1,1':
        return (out / 'ats-ready.json',)
    if command == b'app p4local':
        return tuple(out / name for name in ('ats-ready.json', 'uma-ready.json', 'msc-exit.json', 'pre-local-fat.json'))
    return (out / 'before-fat.json',)


def send_once(cap, out, command):
    port, name = ACTIONS[command]
    cap.guard()
    audit.require(all(path.is_file() for path in ready_paths(out, command)), 'ordered readiness evidence missing')
    audit.persist_once(out / (name + '.once.json'), {'port': port, 'command': command.decode(), 'time_ns': time.time_ns()})
    return cap.authorized_send(port, command)


def adapters(uma_root):
    for folder in ('p4_v218', 'p4_v220'):
        sys.path.append(str(ROOT / 'tools' / folder))
    from capture import Capture
    import board_state
    from board_install import inventory
    from flash_boards import load_uma
    from ats3085e_bench import actions_usb_devices, eject_mass_storage

    class GuardedCapture(Capture):
        fault_start = 0

        def __init__(self):
            super().__init__()
            self.checks = CaptureGuard()

        def __enter__(self):
            self.checks = CaptureGuard()
            return super().__enter__()

        def guard(self):
            audit.require(not self.error, 'serial reader failed')
            self.checks.check(self.lines, self.fault_start)

        def send(self, port, command):
            self.guard()
            audit.require(safe_read(port, command), 'command outside read allowlist')
            return super().send(port, command)

        def authorized_send(self, port, command):
            audit.require(command in ACTIONS and ACTIONS[command][0] == port, 'invalid action')
            return super().send(port, command)

    return GuardedCapture, board_state, inventory, load_uma(uma_root), actions_usb_devices, eject_mass_storage


def volume_path():
    import ctypes as c
    from ctypes import wintypes as w
    matches = []
    for letter in 'DEFGHIJKLMNOPQRSTUVWXYZ':
        path = letter + ':' + chr(92)
        serial, fs = w.DWORD(), c.create_unicode_buffer(16)
        if c.windll.kernel32.GetDriveTypeW(path) == 2 and c.windll.kernel32.GetVolumeInformationW(
                path, None, 0, c.byref(serial), None, None, fs, len(fs)):
            if serial.value == 0x6f and fs.value == 'FAT':
                matches.append(Path(path))
    audit.require(len(matches) == 1, 'expected unique pinned ATS FAT volume')
    return matches[0]


def uart_bytes(lines):
    return b''.join(str(row.ns).encode() + bytes((9,)) + str(row.port).encode() + bytes((9,)) + row.data + bytes((10,))
                    for row in lines)


def inspect_board(cap, storage, fw, expected, out, tag, *, timings=None):
    seconds = {} if timings is None else timings
    log, values, _ = expected
    with measure(seconds, 'app_and_parameters'):
        app = (fw / 'ota_firmware/app.bin').read_bytes()
        for offset in (0, len(app)//1024*512, (len(app)-1)//512*512):
            ref = app[offset:offset+512]
            audit.require(storage.page(cap, 0x24000 + offset)[:len(ref)] == ref, 'ATS APP sample mismatch')
        param = (fw / 'bin/param.bin').read_bytes()
        audit.require(storage.page(cap, 0x1000) + storage.page(cap, 0x1200) == param, 'ATS parameter mismatch')
    with measure(seconds, 'nvram_double_read'):
        live_values = storage.snapshot(cap, out / (tag + '-user.bin'))
    with measure(seconds, 'journal_read'):
        live_log = storage.journal(cap)
    with measure(seconds, 'journal_archive_and_compare'):
        with (out / (tag + '-journal.bin')).open('xb') as stream:
            stream.write(live_log)
        audit.require(live_values == values and live_log == log, 'protected storage differs')
        return audit.journal_state(live_log, live_values)[0]


def run(args):
    expected = verify_source(args.source)
    out = args.output.resolve(strict=True)
    archive = out.parent if out.name == 'tmp' else out.parent.parent
    audit.require((archive / 'BOARD_TEST.md').is_file() and (archive / 'tmp').resolve() in (out, *out.parents),
                  'registered operation sheet required')
    audit.require(not any(out.glob('*.once.json')), 'original intent exists. Review recorded evidence')
    for lock in (archive / 'tmp').rglob('*.once.json'):
        audit.require(lock.name not in {name + '.once.json' for _, name in ACTIONS.values()},
                      'original board action intent exists. Review recorded evidence')
    fw = args.firmware.resolve(strict=True)
    info = json.loads((args.source.parent.parent / 'V2.0.20/L64/build.json').read_bytes())
    audit.require(info['sha256'] == ATS_SHA and all(hashlib.sha256((fw / name).read_bytes()).hexdigest() ==
                  info['payloads'][str(offset)] for name, offset in (('ota_firmware/app.bin', 0x24000), ('bin/param.bin', 0x1000))),
                  'L64 reference image digest mismatch')
    Capture, storage, inventory, uma, usb, eject = adapters(args.uma_root)
    uma.check_idle()
    audit.require(uma.usb_state(UMA_USB) == 'normal', 'UMA runtime USB unavailable')
    report = {'decision': 'freeze', 'stage': 'precheck', 'stage_seconds': {}, 'physical_power_cycle': False}
    start = time.perf_counter()
    tick = start

    def step(name):
        nonlocal tick
        report['stage_seconds'][report['stage']] = round(time.perf_counter() - tick, 6)
        tick = time.perf_counter()
        report['stage'] = name
        print(name, flush=True)

    def check_fat_and_eject(tag):
        devices = usb(ATS_USB)
        audit.require(len(devices) == 1 and devices == usb(None), 'unique ATS MSC required')
        device, = devices
        audit.require('PID_B00B' in device, 'expected ATS MSC')
        volume = volume_path()
        fat = inventory(volume)
        audit.require(fat == expected[2] and (volume / 'p4large35.m4a').stat().st_size == audit.SIZE, 'FAT or original recording differs')
        audit.persist_once(out / (tag + '-fat.json'), fat)
        eject(device)
        deadline = time.monotonic() + 12
        while usb(ATS_USB):
            audit.require(time.monotonic() < deadline, 'MSC did not exit')
            time.sleep(.2)

    def idle_at(cap):
        cap.at(b'AT+CGMM', rb'^UMA503-V7$')
        cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')

    audit.persist_once(out / 'run.once.json', {'time_ns': time.time_ns(), 'mode': 'ordered-local'})

    try:
        with Capture() as cap:
            try:
                time.sleep(4)
                cap.guard()
                idle_at(cap)
                report['records'] = inspect_board(cap, storage, fw, expected, out, 'before')
                report['fat_entries'] = len(expected[2])
                step('ats-ordered-boot')
                check_fat_and_eject('before')
                # The powered old peer can log its previous session while ATS restarts.
                cap.fault_start = sys.maxsize
                idx = send_once(cap, out, b'dbg reboot')
                cap.wait(4, idx, re.escape(VERSION.encode()), 45)
                cap.wait(4, idx, b'fs (/NOR:) init success'.replace(b'(', b'[(]').replace(b')', b'[)]'), 45)
                cap.wait(4, idx, b'spi2_rc=0', 15)
                cap.guard()
                audit.persist_once(out / 'ats-ready.json', {'version': VERSION, 'nor': True, 'spi': True})
                step('uma-ordered-boot')
                idx = send_once(cap, out, b'AT+CFUN=1,1')
                cap.fault_start = idx
                for marker in audit.UMA_MARKERS:
                    cap.wait(6, idx, re.escape(marker), 55)
                audit.require(uma.usb_state(UMA_USB) == 'normal', 'UMA runtime USB missing after boot')
                idle_at(cap)
                cap.guard()
                audit.persist_once(out / 'uma-ready.json', {'model': 'UMA503-V7', 'usb': 'normal', 'rx_dma_boot': True})
                step('local-gate')
                check_fat_and_eject('pre-local')
                audit.persist_once(out / 'msc-exit.json', {'present': False})
                step('local-once')
                idx = send_once(cap, out, b'app p4local')
                _, terminal, _ = cap.wait(4, idx, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
                audit.require(terminal.data == b'W52 LOCAL ret=0 PASS', 'local transfer terminal FAIL')
                time.sleep(12)
                cap.guard()
                local = uart_bytes(cap.lines[idx:])
                with (out / 'local-uart.tsv').open('xb') as stream:
                    stream.write(local)
                from startup_recovery import replay_transfer
                report['local'] = replay_transfer(local)
                step('post-local')
                inspect_board(cap, storage, fw, expected, out, 'after')
                idle_at(cap)
                audit.require(not usb(ATS_USB) and uma.usb_state(UMA_USB) == 'normal', 'unexpected final USB state')
                cap.guard()
                report['post_local_fat'] = 'MSC absent; full inventory last verified before transfer'
                report['decision'] = 'accepted'
            finally:
                with (out / 'board-uart.tsv').open('xb') as stream:
                    stream.write(uart_bytes(cap.lines[:]))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, KeyboardInterrupt) as exc:
        report['reason'] = str(exc) or type(exc).__name__
    report['stage_seconds'][report['stage']] = round(time.perf_counter() - tick, 6)
    report['elapsed_seconds'] = round(time.perf_counter() - start, 6)
    audit.persist_once(out / 'board-report.json', report)
    print(json.dumps(report, indent=2))
    return 0 if report['decision'] == 'accepted' else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('verify-source', 'replay', 'run'))
    parser.add_argument('--source', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--firmware', type=Path)
    parser.add_argument('--uma-root', type=Path)
    parser.add_argument('--authorize-ordered-local', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.mode == 'verify-source':
            audit.require(args.source is not None, 'source required')
            log, user, fat = verify_source(args.source)
            print(json.dumps({'records': audit.journal_state(log, user)[0], 'fat_entries': len(fat)}))
            return 0
        if args.mode == 'replay':
            audit.require(args.output is not None, 'evidence directory required')
            from startup_recovery import replay_transfer
            print(json.dumps(replay_transfer((args.output / 'local-uart.tsv').read_bytes()), indent=2))
            return 0
        audit.require(args.authorize_ordered_local and all((args.source, args.output, args.firmware, args.uma_root)),
                      'explicit authorization and paths required')
        return run(args)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    sys.exit(main())
