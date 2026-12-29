"""Cold-start and calibrate on the pinned, offline W52/R10 fixture."""
from datetime import datetime
from pathlib import Path
import re
import statistics
import sys
import time

from capture import Capture

ROOT = Path(__file__).resolve().parents[2]
ARC = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.18'
sys.path.insert(0, str(ARC.parent / 'V2.0.17/L31_13'))
import prepare_live as prep
sys.path.insert(0, 'D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools')
import flash503

LOCATION = 'Port_#0013.Hub_#0001'
LIMIT_MS = 50
FW_VERSION = '1.00_' + (ROOT/'.local/v218/uart/w52/_firmware/fw_build_time.bin').read_text().strip()


def check(ok, label):
    if not ok:
        raise ValueError(label)


def eject(cap):
    device, volume = prep.mounted()
    expected = prep.files(ROOT/'.local/v218/nor-backup')
    check(len(expected) == 32 and prep.files(volume) == expected, 'NOR hash set differs')
    check(expected['p4large35.m4a'] == '60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631',
          'NOR recording hash')
    # Windows can briefly veto a clean eject while it scans a newly mounted FAT.
    for attempt in range(12):
        try:
            prep.bench.eject_mass_storage(device)
            break
        except RuntimeError as exc:
            if 'veto=6 ' not in str(exc) or attempt == 11:
                raise
            time.sleep(1)
            check(prep.mounted()[0] == device, 'MSC changed during eject wait')
    end = time.monotonic()+15
    while prep.bench.actions_usb_devices(prep.LOCATION) and time.monotonic()<end:
        time.sleep(.2)
    check(not prep.bench.actions_usb_devices(prep.LOCATION), 'MSC still owned by host')
    # A cold boot may drop the console eject message. The mandatory board-side
    # p4local reads, hashes and transfers the entire file before any live command.


def gate(cap, version, out, uart_fw, *, media_check=None):
    release = media_check or eject
    def note(message):
        print(message, flush=True)
        print(datetime.now().isoformat(timespec='milliseconds'), message, file=out, flush=True)
    check(flash503.usb_state(LOCATION) == 'normal', 'native USB state')
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    if prep.bench.actions_usb_devices(prep.LOCATION):
        release(cap)
    # Bound the round-trip time of immediate shell replies on the original board.
    latencies = []
    for _ in range(6):
        sent = time.perf_counter_ns()
        idx = cap.send(4, b'dbg mdw 400680f0 1')
        _, event, _ = cap.wait(4, idx, rb'400680f0:\s+[\da-fA-F]{8}', 6)
        latencies.append((event.ns-sent)/1e6)
    note('COM4 local query RTT ms median=%.2f max=%.2f' % (statistics.median(latencies), max(latencies)))
    idx = cap.send(4, b'dbg reboot')
    cap.wait(4, idx, re.escape(version.encode()), 35)
    cap.wait(4, idx, rb'fs \(/NOR:\) init success', 30)
    end = time.monotonic()+25
    while time.monotonic() < end:
        try:
            prep.mounted()
            break
        except RuntimeError:
            time.sleep(.25)
    release(cap)
    note('COM4 boot '+version+('; pinned NOR verified with recovery journal'
                               if media_check else '; pinned NOR 32/32 hash matches verified backup'))
    idx = len(cap.lines)
    cap.send(5, b'AT+CFUN=1,1')
    for expr in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
        cap.wait(6, idx, expr, 55)
    check(flash503.usb_state(LOCATION) == 'normal', 'USB re-enumeration')
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    note('COM6 R10, DMA READY, BOOT SYNC; COM5 UMA503-V7; original native USB normal')
    if uart_fw:
        idx = cap.send(4, b'app p4218cal')
        cap.wait(4, idx, rb'V218 K CAL11 t=\d+$', 6)
        cal = [(int(m[1]), int(m[2]), e.ns) for e in cap.lines[idx:] if e.port == 4
               for m in [re.search(rb'V218 K CAL(\d+) t=(\d+)$', e.data)] if m]
        check([x[0] for x in cal] == list(range(12)), 'COM4 calibration sequence')
        residual = max(abs((b[2]-a[2])/1e6 - ((b[1]-a[1]) & 0xffffffff))
                       for i,a in enumerate(cal) for b in cal[i+1:])
        note('COM4 twelve live calibration markers max interval discrepancy %.2f ms' % residual)
        check(residual <= LIMIT_MS, 'COM4 calibration exceeds tolerance')
    idx = cap.send(4, b'app p4local')
    cap.wait(4, idx, rb'W52 LOCAL ret=-?\d+ (?:PASS|FAIL)', 95)
    m, _, _ = cap.wait(4, idx, rb'W52 LOCAL tid=(\d+) bytes=3393986[^\r\n]+resent=0 crc32=6abe20cd', 2)
    tid = m[1]
    for n, tag in [(4, b'HOST'), (6, b'SLAVE')]:
        cap.wait(n, idx, rb'SPI BOOT SYNC PASS tid='+tid+rb'\b', 3)
        cap.wait(n, idx, b'SPI PAIR '+tag+b' pairs=360 blocks=7793', 3)
    cap.wait(4, idx, b'W52 LOCAL ret=0 PASS', 2)
    cap.wait(6, idx, b'SPI STREAM DONE tid='+tid+b' bytes=3393986 crc32=6abe20cd', 3)
    check(not any(b'RX RECOVERY begin' in e.data for e in cap.lines[idx:] if e.port==6), 'offline RX recovery')
    note('same BOOT/PAIR tid='+tid.decode()+' pairs=360 blocks=7793 p4local 3393986 CRC32=6abe20cd resent=0 PASS')
    host_clock = cap.wait(4, idx, rb'SPI BOOT SYNC PASS tid='+tid+rb'\b', 2)[1].ns
    peer_clock = cap.wait(6, idx, rb'SPI BOOT SYNC PASS tid='+tid+rb'\b', 2)[1].ns
    note('same BOOT SYNC observation COM6 minus COM4 %.2f ms (includes protocol scheduling)' %
         ((peer_clock-host_clock)/1e6))
    start = None
    errors = []
    for e in cap.lines[idx:]:
        if e.port != 6:
            continue
        if b'SPI PROBE QUIET begin tid='+tid+b' ' in e.data:
            check(start is None, 'unclosed QUIET calibration interval')
            start = e.ns
        m = re.search(rb'SPI PROBE QUIET end status=0 ticks=(\d+)', e.data)
        if m:
            check(start is not None, 'missing QUIET begin')
            errors.append(abs((e.ns-start)/1e6-int(m[1])*5))
            start = None
    check(start is None and len(errors)>=70, 'insufficient quiet calibration')
    note('COM6 offline QUIET intervals=%d local/host discrepancy ms median=%.2f max=%.2f' %
         (len(errors), statistics.median(errors), max(errors)))
    check(max(errors) <= LIMIT_MS, 'COM6 calibration exceeds tolerance')
    cap.at(b'AT+CEREG?', rb'^\+CEREG:\s*\d+,[15]\b')
    cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*1$')
    rsrp = int(cap.at(b'AT+CESQ', rb'^\+CESQ:\s*(?:\d+,){5}(\d+)$')[1])
    check(1 <= rsrp <= 96, 'RSRP unavailable')
    note('registered, attached; CESQ code=%d lower_dBm=%d' % (rsrp,rsrp-141))
    return tid, rsrp-141


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    with Capture() as cap, (ARC/'evidence'/datetime.now().strftime('cal_%H%M%S_%f.log')).open('x') as out:
        gate(cap, '1.00_2612282150', out, False)
