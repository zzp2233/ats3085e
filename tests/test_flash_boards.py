"""No devices required. Run with python tests/test_flash_boards.py."""
from contextlib import ExitStack
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import flash_boards as boards


class LauncherTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.out = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        fw, z = self.out/'ATS3085E_KEEP_NOR.fw', self.out/'test_APP_ONLY.zip'
        fw.write_bytes(b'test')
        z.write_bytes(b'zip')
        self.args = SimpleNamespace(files=[z, fw], version='1.00_2612271132', uma_root=self.out,
                                    ats_sha256=hashlib.sha256(b'test').hexdigest(), uma_sha256='test',
                                    port='COM4', at='COM5', log='COM6', usb_location=None,
                                    adownload=None, actions_cli=None, offline=False, check=False)
        self.calls = []
        self.uma = Mock()
        self.uma.run.side_effect = lambda a, *_: self.calls.append('probe503' if a.check else '503')
        stack.enter_context(patch.object(boards, 'load_uma', return_value=self.uma))
        stack.enter_context(patch.object(boards, 'verify_atf'))
        self.probe = stack.enter_context(patch.object(boards, 'probe_ats', return_value=True))
        stack.enter_context(patch.object(boards.ats, 'flash', side_effect=self.record_ats))
        stack.enter_context(patch.object(boards, 'verify_ats_log'))

    def record_ats(self, cfg):
        self.calls.append('3085')
        cfg.log_dir.mkdir()
        (cfg.log_dir/'COM4.log').touch()

    def launch(self):
        boards.execute(self.args, self.out, self.calls_noop)

    @staticmethod
    def calls_noop(_):
        pass

    def test_both(self):
        self.launch()
        self.assertEqual(self.calls, ['probe503', '503', '3085'])

    def test_ats_only(self):
        self.args.files.pop(0)
        self.launch()
        self.assertEqual(self.calls, ['3085'])

    def test_uma_only(self):
        self.args.files.pop()
        self.launch()
        self.assertEqual(self.calls, ['probe503', '503'])
        self.probe.assert_not_called()

    def test_check_no_write(self):
        self.args.check = True
        self.launch()
        self.assertEqual(self.calls, ['probe503'])
        self.probe.assert_called_once()

    def test_bad_hash_before_hardware(self):
        self.args.ats_sha256 = '0'*64
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.launch()
        self.assertFalse(self.calls)
        self.probe.assert_not_called()

    def test_ambiguous_usb_no_writes(self):
        self.probe.side_effect = ValueError('unexpected USB')
        with self.assertRaisesRegex(ValueError, 'unexpected USB'):
            self.launch()
        self.assertEqual(self.calls, ['probe503'])

    def test_uma_failure_stops_ats(self):
        self.uma.run.side_effect = [None, RuntimeError('503 failed')]
        with self.assertRaisesRegex(RuntimeError, '503 failed'):
            self.launch()
        self.assertNotIn('3085', self.calls)

    def test_ejected_ats_failure_stops_uma(self):
        self.probe.return_value = False
        boards.ats.flash.side_effect = RuntimeError('no ADFU')
        with self.assertRaisesRegex(RuntimeError, 'no ADFU'):
            self.launch()
        self.assertEqual(self.calls, ['probe503'])


class UsbTests(unittest.TestCase):
    def test_headless_mode_only_accepts_new_adfu(self):
        cfg = SimpleNamespace(usb_location=None, eject_udisk=False)
        device = boards.ats.ADFU_USB_PREFIX + 'TEST'
        with patch.object(boards.ats, 'actions_usb_devices', side_effect=[set(), {device}]), \
                patch.object(boards.ats, 'send_line') as send, \
                patch.object(boards.ats, 'read_until', return_value=False):
            boards.ats.enter_adfu(cfg, None, None)
            send.assert_called_once_with(None, b'dbg reboot adfu\r')

    def test_auto_never_ejects_or_uses_existing_adfu(self):
        cfg = SimpleNamespace(usb_location=None, eject_udisk=True)
        for existing in (boards.ats.ADFU_USB_PREFIX, boards.ats.MASS_STORAGE_USB_PREFIX):
            with patch.object(boards.ats, 'actions_usb_devices', return_value={existing}), \
                    patch.object(boards.ats, 'send_line') as send, \
                    patch.object(boards.ats, 'eject_mass_storage') as eject:
                with self.assertRaises(RuntimeError):
                    boards.ats.enter_adfu(cfg, None, None)
                send.assert_not_called()
                eject.assert_not_called()


class ReceiptTests(unittest.TestCase):
    def test_ats_evidence(self):
        log = b'Ver1.0-adfu\nerase start 0, size 4000,\nwrite start 0, size e00,\n'
        for offset in boards.CRC_OFFSETS:
            log += b'off-0x%x, size=0x400, source data crc abcd\ncalculate crc abcd\n' % offset
        version = '1.00_2612171456'
        log += b'finshed:a=1\nVersion Name: 1.00_2612171456\n'
        boards.verify_ats_log(log, version)
        for bad in (log.replace(b'4000,', b'be0001,'), log.replace(b'calculate crc abcd', b'calculate crc 1234'),
                    log.replace(b'0x1000,', b'0x4000,'), log.replace(b'1456', b'1455')):
            with self.assertRaises((ValueError, RuntimeError)):
                boards.verify_ats_log(bad, version)


if __name__ == '__main__':
    unittest.main()
