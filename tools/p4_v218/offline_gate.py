"""Verify the existing W52/R10 fixture offline. Starts with the verified FAT mounted."""
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import re
import sys
import time

import serial
from serial.tools import list_ports

ROOT = Path(__file__).resolve().parents[2]
ARC = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.18'
sys.path.insert(0, str(ARC.parent / 'V2.0.17/L31_13'))
import prepare_live as prep

sys.path.insert(0, 'D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools')
import flash503


def run():
    dev, volume = prep.mounted()
    assert prep.files(volume) == prep.files(ROOT / '.local/v218/nor-backup')
    location = 'Port_#0013.Hub_#0001'
    assert flash503.single_location() == location
    devices = {p.device: p for p in list_ports.comports()}
    assert devices['COM4'].serial_number == 'A50285BIA'
    for n, role in [('COM5', 'SERIAL-B'), ('COM6', 'SERIAL-A')]:
        p = devices[n]
        assert (p.vid, p.pid) == (0x1a86, 0x55d2) and role in p.description
        assert p.serial_number == devices['COM6'].serial_number and p.serial_number

    with ExitStack() as stack:
        evidence = ARC / 'evidence' / datetime.now().strftime('gate_%H%M%S_%f.log')
        out = stack.enter_context(evidence.open('x', encoding='ascii'))
        def note(message):
            print(message, flush=True)
            print(datetime.now().isoformat(), message, file=out, flush=True)

        ports = {}
        raw = {}
        for n, rate in [(4, 2000000), (5, 115200), (6, 115200)]:
            port = serial.Serial(None, rate, timeout=0, write_timeout=2)
            port.dtr = port.rts = False
            port.port = 'COM' + str(n)
            ports[n] = stack.enter_context(port)
            raw[n] = bytearray()

        def wait(test, limit, label):
            end = time.monotonic() + limit
            while time.monotonic() < end:
                for n, port in ports.items():
                    raw[n].extend(port.read(port.in_waiting or 1))
                result = test()
                if result:
                    return result
                time.sleep(.003)
            note('TIMEOUT ' + label)
            raise TimeoutError(label)

        def at(command, pattern):
            offset = len(raw[5])
            ports[5].write(command + b'\r\n')
            return wait(lambda: re.search(pattern + rb'[^\r\n]*[\r\n]+OK[\r\n]',
                                          raw[5][offset:]), 6, command.decode())

        at(b'AT+CGMM', rb'UMA503-V7')
        prep.bench.eject_mass_storage(dev)
        wait(lambda: all(s in raw[4] for s in (b'usb msc ejected', b'fs (/NOR:) init success')), 30, 'NOR remount')
        note('NOR remounted. One modem restart for cold offline gate')
        ports[5].write(b'AT+CFUN=1,1\r\n')
        wait(lambda: all(s in raw[6] for s in (b'P4R10 RX precheck=32', b'SPI DMA READY',
                                              b'SPI BOOT SYNC V2 ready')), 55, 'R10 boot')
        assert flash503.usb_state(location) == 'normal'
        at(b'AT+CGMM', rb'UMA503-V7')
        note('original USB normal; COM5 UMA503-V7; COM6 R10 precheck=32 DMA READY BOOT SYNC V2 ready')
        raw[4].clear()
        raw[6].clear()
        ports[4].write(b'app p4local\r')

        def local():
            m = re.search(rb'W52 LOCAL tid=(\d+) bytes=3393986[^\r\n]+resent=0 crc32=6abe20cd', raw[4])
            if not m:
                return None
            tid = m[1]
            host = [b'SPI PAIR HOST pairs=360 blocks=7793', b'W52 LOCAL ret=0 PASS']
            peer = [b'SPI PAIR SLAVE pairs=360 blocks=7793',
                    b'SPI STREAM DONE tid=' + tid + b' bytes=3393986 crc32=6abe20cd']
            if (all(b'SPI BOOT SYNC PASS tid=' + tid in raw[n] for n in (4, 6)) and
                    all(s in raw[4] for s in host) and all(s in raw[6] for s in peer)
                    and b'RX RECOVERY begin' not in raw[6]):
                return tid

        tid = wait(local, 90, 'same-boot full-file gate')
        note('both BOOT SYNC PASS tid=' + tid.decode() +
             ' PAIR HOST/SLAVE 360/7793 LOCAL 3393986 crc32=6abe20cd resent=0 PASS')
        at(b'AT+CEREG?', rb'\+CEREG: \d+,[15]')
        at(b'AT+CGATT?', rb'\+CGATT: 1')
        rsrp = int(at(b'AT+CESQ', rb'\+CESQ:\s*(?:\d+,){5}(\d+)')[1])
        assert 1 <= rsrp <= 96
        note(f'CEREG registered CGATT attached CESQ RSRP code={rsrp} lower_dBm={rsrp-141}; zero uploads')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    run()
