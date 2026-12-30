import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import local_board as board

ARCHIVE = board.ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.29'


class LocalBoardTest(unittest.TestCase):
    def test_only_read_commands_allowed_by_default(self):
        self.assertTrue(board.safe_read(4, b'dbg fread spi_flash 0x24000'))
        self.assertTrue(board.safe_read(5, b'AT+CGMM'))
        for command, (port, _) in board.ACTIONS.items():
            self.assertFalse(board.safe_read(port, command))
        self.assertFalse(board.safe_read(5, b'AT+CGSN'))
        self.assertFalse(board.safe_read(4, b'dbg reboot adfu'))

    def test_original_archive(self):
        log, values, fat = board.verify_source(ARCHIVE / 'L182')
        self.assertEqual(board.audit.journal_state(log, values)[0], 199)
        self.assertEqual(len(fat), 96)

    def test_no_live_adapter_without_authorization(self):
        with patch.object(board, 'adapters') as adapters:
            self.assertEqual(board.main(['run']), 3)
        adapters.assert_not_called()

    def test_order_and_interruption(self):
        with tempfile.TemporaryDirectory(dir=ARCHIVE / 'L186/tmp') as temp:
            path = Path(temp)
            cap = Mock()
            for act in (b'AT+CFUN=1,1', b'app p4local'):
                with self.assertRaisesRegex(ValueError, 'readiness'):
                    board.send_once(cap, path, act)
            cap.authorized_send.assert_not_called()
            for gate in board.ready_paths(path, b'app p4local'):
                gate.touch()
            cap.authorized_send.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                board.send_once(cap, path, b'app p4local')
            self.assertTrue((path / 'local.once.json').is_file())
            with self.assertRaises(FileExistsError):
                board.send_once(cap, path, b'app p4local')
            cap.authorized_send.assert_called_once_with(4, b'app p4local')

    def test_uart_parser_original_local(self):
        path = ARCHIVE / 'L175/tmp/local-uart.tsv'
        result = board.audit.local_uart(path.read_bytes())
        self.assertEqual(result['tid'], 2990821935)
        self.assertEqual(result['bytes'], 3393986)


if __name__ == '__main__':
    unittest.main()
