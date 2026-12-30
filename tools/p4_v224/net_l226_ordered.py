"""L226 ordered board acceptance, using the L201 capture and remount gates."""
import re
import sys
import time
import ctypes

import net_l226_readback as readback
import local_board as board
import startup_recovery as recovery
from uma_restore_round import wait_inventory
from model import require

persist = board.audit.persist_once


def runtime(cap, uma):
    require(uma.usb_state(board.UMA_USB) == 'normal', '503 normal USB required')
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    cap.at(b'AT+CFUN?', rb'^[+]CFUN: *1 *$')


def lines(cap, cursor, port):
    return b''.join(row.data + b'\n' for row in cap.lines[cursor:] if row.port == port)


def confirm_ats(cap, adapters, ref, folder, samples, expected, clock):
    _, storage, inventory, _, usb, eject = adapters
    devices = usb(board.ATS_USB)
    require(devices == usb(None) and len(devices) <= 1 and all('PID_B00B' in dev for dev in devices),
            'unexpected ATS device before ordered boot')
    cap.guard()
    if devices:
        persist(folder / 'preboot-eject.once.json', dict(device=next(iter(devices)), event_ns=clock()))
        eject(next(iter(devices)))
        wait_msc_exit(usb)
    cap.fault_start = sys.maxsize
    cap.guard()
    start = clock()
    persist(folder / 'ats-boot.once.json', dict(start_ns=start, port=4, command='dbg reboot'))
    cursor = cap.authorized_send(4, b'dbg reboot')
    deadline = time.monotonic() + 45
    for marker in (ref['version'].encode(), b'fs (/NOR:) init success', b'spi2_rc=0'):
        cap.wait(4, cursor, re.escape(marker), max(0, deadline-time.monotonic()))
    _, fat = wait_inventory(cap, usb, inventory)
    require(fat == expected[2], 'ATS MSC inventory changed')
    devices = usb(board.ATS_USB)
    require(len(devices) == 1 and devices == usb(None) and all('PID_B00B' in dev for dev in devices),
            'ATS MSC changed before eject')
    cap.guard()
    cut = len(cap.lines)
    persist(folder / 'msc-eject.once.json', dict(device=next(iter(devices)), event_ns=clock()))
    eject(next(iter(devices)))
    wait_msc_exit(usb)
    recovery.wait_for_remount(cap, cut)
    readback.capture(cap, storage, ref['fw'], folder, fat, samples, expected=expected)
    with (folder / 'ats-boot.log').open('xb') as stream:
        stream.write(lines(cap, cursor, 4))
    persist(folder / 'startup.json', dict(msc_ejected=True, nor_remounted=True, bluetooth_ready=True))
    persist(folder / 'timeline.json', dict(start_ns=start, event_ns=clock()))
    return fat


def wait_msc_exit(usb):
    deadline = time.monotonic() + 12
    while usb(board.ATS_USB):
        require(time.monotonic() < deadline, 'ATS MSC remained mounted')
        time.sleep(.2)
    require(not usb(None), 'unexpected Actions USB device after eject')


def ordered(adapters, ref, uma_ref, root, end, samples, expected, receipt, clock):
    Capture, storage, _, uma, usb, _ = adapters
    prefix = end + '-post-'
    folders = {step: root / (prefix + step) for step in ('ats-ready', 'uma-ready', 'local-intent', 'local-verified')}
    require(not any(folder.exists() for folder in folders.values()), 'existing ordered acceptance; reconcile original evidence')
    ats = folders['ats-ready']
    ats.mkdir()
    with Capture() as cap:
        # Older peer faults during ATS-only boot are tracked separately as in L201.
        cap.fault_start = sys.maxsize
        try:
            fat = confirm_ats(cap, adapters, ref, ats, samples, expected, clock)
            receipt(ats, prefix + 'ats-ready')
            second = folders['uma-ready']
            second.mkdir()
            runtime(cap, uma)
            cap.guard()
            start = clock()
            persist(second / 'uma-boot.once.json', dict(start_ns=start, port=5, command='AT+CFUN=1,1'))
            cursor = cap.authorized_send(5, b'AT+CFUN=1,1')
            cap.fault_start = cursor
            deadline = time.monotonic() + 55
            for marker in uma_ref['markers']:
                cap.wait(6, cursor, re.escape(marker), max(0, deadline-time.monotonic()))
            runtime(cap, uma)
            require(not usb(None), 'unexpected ATS USB after 503 restart')
            readback.capture(cap, storage, ref['fw'], second, fat, samples, expected=expected)
            with (second / 'COM6.log').open('xb') as stream:
                stream.write(lines(cap, cursor, 6))
            persist(second / 'startup.json', dict(independent_restart=True, usb='normal', model='UMA503-V7'))
            persist(second / 'timeline.json', dict(start_ns=start, event_ns=clock()))
            receipt(second, prefix + 'uma-ready')
            intent = folders['local-intent']
            cap.guard()
            intent.mkdir()
            persist(intent / 'timeline.json', dict(event_ns=clock()))
            receipt(intent, prefix + 'local-intent')
            local = folders['local-verified']
            local.mkdir()
            cursor = cap.authorized_send(4, b'app p4local')
            try:
                _, terminal, _ = cap.wait(4, cursor, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
                require(terminal.data == b'W52 LOCAL ret=0 PASS', 'local transfer did not pass')
                time.sleep(12)
                cap.guard()
            finally:
                save_uart(local / 'local-uart.tsv', cap.lines[cursor:], clock)
            # Apply the strict L224 hardware-SHA acceptance before more readbacks.
            board.audit.local_uart((local / 'local-uart.tsv').read_bytes())
            readback.capture(cap, storage, ref['fw'], local, fat, samples, expected=expected)
            runtime(cap, uma)
            require(not usb(None), 'unexpected ATS USB after local transfer')
            persist(local / 'timeline.json', dict(event_ns=clock()))
            return receipt(local, prefix + 'local-verified')
        finally:
            save_uart(ats / 'ordered-uart.tsv', cap.lines[:], clock)


def save_uart(path, rows, clock):
    offset = clock.capture_offset
    adjusted = [type(row)(row.port, row.ns + offset, row.data) for row in sorted(rows, key=lambda row: row.ns)]
    with path.open('xb') as stream:
        stream.write(board.uart_bytes(adjusted))


def bench_clock():
    # Python 3.9 Windows perf_counter uses a process-local origin. Persist
    # timings in the native QPC domain across separate ATS and UMA commands.
    qpc = ctypes.windll.kernel32.QueryPerformanceCounter
    hz = ctypes.c_longlong()
    require(ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(hz)) and hz.value > 0,
            'Windows QPC frequency unavailable')

    def now():
        ticks = ctypes.c_longlong()
        require(qpc(ctypes.byref(ticks)), 'Windows QPC unavailable')
        return ticks.value * 10**9 // hz.value

    before = time.perf_counter_ns()
    host = now()
    after = time.perf_counter_ns()
    now.capture_offset = host - (before + after) // 2
    return now
