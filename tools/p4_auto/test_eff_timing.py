"""Offline checks for protection timing and append-only UART observation."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import local_board as board

TMP = board.ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.29/L199/tmp'


def row(port, data=b'ready'):
    return SimpleNamespace(port=port, data=data)


class EfficiencyTiming(unittest.TestCase):
    def test_append_only_guard_and_fault_window_changes(self):
        guard = board.CaptureGuard()
        lines = [row(4)]
        action = Mock(wraps=board.audit.ACTIVITY)
        with patch.object(board.audit, 'ACTIVITY', action):
            guard.check(lines, 0)
            guard.check(lines, 0)
            lines.append(row(6, b'SPI11 FAIL'))
            guard.check(lines, 100)
            self.assertEqual(action.search.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'SPI fault'):
                guard.check(lines, 1)
            lines.append(row(4, b'P4 STAGE PUT'))
            with self.assertRaisesRegex(ValueError, 'P4 business'):
                guard.check(lines, 100)

    def test_uart_observation_can_end_on_second_peer_or_at_deadline(self):
        for peer_arrives in (True, False):
            with self.subTest(peer_arrives=peer_arrives):
                lines = [row(4)]
                def append_peer(_seconds):
                    if peer_arrives:
                        lines.append(row(6))
                cv = nullcontext()
                cv.wait = Mock(side_effect=append_peer)
                cap = SimpleNamespace(cv=cv, lines=lines, guard=Mock())
                with patch.object(board.time, 'monotonic', side_effect=[10, 10.1, 10.2 if peer_arrives else 14]):
                    board.observe_initial_uart(cap)
                cv.wait.assert_called_once_with(14 - 10.1)
                self.assertEqual(cap.guard.call_count, 2)

    def test_observation_aborts_on_guard_failure(self):
        cv = nullcontext()
        cv.wait = Mock()
        cap = SimpleNamespace(cv=cv, lines=[row(4), row(6)], guard=Mock(side_effect=ValueError('serial reader failed')))
        with self.assertRaisesRegex(ValueError, 'serial reader failed'):
            board.observe_initial_uart(cap)
        cv.wait.assert_not_called()

    def test_archive_precheck_returns_baseline_and_receipt_from_one_validation(self):
        archive = TMP.parent.parent / 'L182'
        with patch.object(board.audit, 'archived_status', wraps=board.audit.archived_status) as status:
            (journal, values, fat), receipt = board.source_receipts(archive)
        status.assert_called_once()
        self.assertEqual((board.audit.journal_state(journal, values)[0], len(fat)), (199, 96))
        self.assertEqual(receipt['uma']['observed_usb'], 'rom-only')

    def test_three_protection_passes_read_again_and_record_each_section(self):
        app = b'A' * 1536
        params = b'P' * 1024
        journal, values = b'journal', {b'key': b'value'}
        storage = Mock()
        storage.page.side_effect = lambda _cap, addr: (b'P' if addr < 0x24000 else b'A') * 512
        storage.snapshot.return_value = values
        storage.journal.return_value = journal
        with tempfile.TemporaryDirectory(dir=TMP) as directory:
            path = Path(directory)
            (path / 'ota_firmware').mkdir()
            (path / 'bin').mkdir()
            (path / 'ota_firmware/app.bin').write_bytes(app)
            (path / 'bin/param.bin').write_bytes(params)
            with patch.object(board.audit, 'journal_state', return_value=(199, 'digest')) as anchor:
                for phase in ('preflash', 'before', 'after'):
                    with self.subTest(phase=phase):
                        seconds = {}
                        self.assertEqual(board.inspect_board(None, storage, path, (journal, values, {}), path,
                                                             phase, timings=seconds), 199)
                        self.assertEqual(set(seconds), {'app_and_parameters', 'nvram_double_read', 'journal_read',
                                                        'journal_archive_and_compare'})
                        self.assertEqual((path / (phase + '-journal.bin')).read_bytes(), journal)
            self.assertEqual([call.args[1] for call in storage.page.call_args_list],
                             [0x24000, 0x24200, 0x24400, 0x1000, 0x1200] * 3)
            self.assertEqual((storage.snapshot.call_count, storage.journal.call_count, anchor.call_count), (3, 3, 3))
