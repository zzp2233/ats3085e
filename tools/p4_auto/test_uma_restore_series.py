import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import uma_restore_series as series
from uma_restore_round import wait_inventory


class RestoreSeriesTests(unittest.TestCase):
    def test_resumed_or_unproven_boot_never_counts(self):
        record = dict(decision='accepted', downloader_auto_start=True, resumed=False)
        self.assertTrue(series.counts_for_series(record))
        self.assertFalse(series.counts_for_series(dict(record, resumed=True)))
        self.assertFalse(series.counts_for_series(dict(record, downloader_auto_start=False)))
        del record['resumed']
        self.assertFalse(series.counts_for_series(record))

    def test_waits_for_recording_after_usb_and_volume_arrive(self):
        device = 'USB/PID_B00B'
        volume = MagicMock()
        recording = volume.__truediv__
        recording.return_value.is_file.side_effect = [False, True]
        disk = Mock(side_effect=[ValueError('expected unique pinned ATS FAT volume'), volume, volume])
        inventory = Mock(return_value={'p4large35.m4a': 'expected'})
        usb = Mock(side_effect=[set(), set(), {device}, {device}, {device}, {device}, {device}, {device}])
        with patch.object(series.board, 'volume_path', disk), patch('uma_restore_round.time.sleep'):
            self.assertEqual(wait_inventory(Mock(), usb, inventory), (volume, inventory.return_value))
        inventory.assert_called_once_with(volume)

    def test_rom_with_confirmed_write_freezes_before_ordered_recovery(self):
        out = Path(__file__).resolve().parents[2] / 'artifacts/board_test/V2/P4_V2_0/V2.0.29/L192/tmp'
        with tempfile.TemporaryDirectory(dir=out) as folder:
            path = Path(folder)
            (path / 'ordered').mkdir()
            (path / 'uma-install.once.json').touch()
            (path / 'preflash.pass.json').touch()
            uma = Mock()
            uma.usb_state.return_value = 'ROM'
            with patch.object(series, 'write_receipt', return_value=False), patch.object(series, 'writer') as writer, patch.object(series.recovery, 'run') as ordered:
                with self.assertRaisesRegex(ValueError, 'unavailable'):
                    series.run_round(None, path, None, (None, None, None, uma), True)
            writer.assert_not_called()
            ordered.assert_not_called()
            self.assertEqual(series.load(path / 'freeze-after-write.json')['write'], 'app-only-complete')

    def test_resume_blocks_after_prior_ordered_intent(self):
        out = Path(__file__).resolve().parents[2] / 'artifacts/board_test/V2/P4_V2_0/V2.0.29/L192/tmp'
        with tempfile.TemporaryDirectory(dir=out) as folder:
            path = Path(folder)
            (path / 'ordered').mkdir()
            for name in ('uma-install.once.json', 'preflash.pass.json', 'ordered/path-check.json'):
                (path / name).touch()
            self.assertTrue(series.resume_allowed(path))
            (path / 'ordered/ats-boot.once.json').touch()
            self.assertFalse(series.resume_allowed(path))
