"""Exercise the actual three-port capture class with in-memory pySerial ports."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import serial

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'p4_v218'))
from capture import Capture


class Fixture(unittest.TestCase):
    def setUp(self):
        self.devices = [
            SimpleNamespace(device='COM4', serial_number='A50285BIA'),
            SimpleNamespace(device='COM5', serial_number='loop', vid=0x1a86, pid=0x55d2, description='SERIAL-B'),
            SimpleNamespace(device='COM6', serial_number='loop', vid=0x1a86, pid=0x55d2, description='SERIAL-A')]
        # Capture sets .port to COMn before opening. These loop handlers always
        # open loop://, even if the fixture configuration changes unexpectedly.
        def local_only(unused, baud, **kwargs):
            port = serial.serial_for_url('loop://', baudrate=baud, do_not_open=True, **kwargs)
            original = port.open
            def open_loop():
                port.port = 'loop://'
                original()
            port.open = open_loop
            return port
        for mock in (patch('capture.list_ports.comports', return_value=self.devices),
                     patch('capture.serial.Serial', side_effect=local_only)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_capture(self):
        with Capture() as cap:
            cap.ports[4].write(b'\x1b[31mPART')
            cap.ports[6].write(b'wrong-role\r\n')
            cap.wait(6, 0, b'^wrong-role$', 2)
            with self.assertRaises(TimeoutError):
                cap.wait(4, 0, b'PART|wrong-role', .05)
            cap.ports[4].write(b'IAL\x1b[0m\r\n')
            cap.wait(4, 0, b'^PARTIAL$', 2)
            self.assertEqual(cap.at(b'AT+CGMM\r\nUMA503-V7\r\nOK', rb'^UMA503-V7$')[0], b'UMA503-V7')
            with patch.object(cap.ports[4], 'write', return_value=1), self.assertRaises(OSError):
                cap.send(4, b'readonly')
            cap.ports[6].close()
            with self.assertRaises(OSError):
                cap.wait(6, len(cap.lines), b'never', 2)
        self.assertTrue(all(not p.is_open for p in cap.ports.values()))

    def test_role_mismatch(self):
        self.devices[1].description = 'SERIAL-A'
        with self.assertRaises(AssertionError):
            with Capture():
                self.fail('wrong role accepted')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Capture requires assertions')
    unittest.main(verbosity=2)
