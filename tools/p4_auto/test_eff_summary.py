import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import eff_summary as summary


ARCHIVE = Path(__file__).resolve().parents[2] / 'artifacts/board_test/V2/P4_V2_0/V2.0.29'


class EfficiencySummaryTests(unittest.TestCase):
    def test_failed_series_preserves_stop_and_unused_rounds(self):
        result = summary.summarize(ARCHIVE / 'L194')
        self.assertEqual((result['status'], result['accepted'], result['planned']), ('review', 1, 5))
        self.assertEqual([row['status'] for row in result['rounds']],
                         ['accepted', 'failed', 'not-run', 'not-run', 'not-run'])
        row = result['rounds'][1]
        self.assertEqual(row['spi_first']['old_session']['code'], -216)
        self.assertIsNone(row['spi_first']['new_session'])
        self.assertEqual(row['first_error']['code'], -5)
        self.assertIn('no clocks sent', row['failure_reason'])
        self.assertEqual(row['local_terminal']['code'], -5)
        self.assertEqual(row['recorded_reason'], 'local transfer failed')
        self.assertEqual(row['intents']['local']['command'], 'app p4local')
        self.assertIs(row['write']['auto_start'], True)
        self.assertEqual(row['pending'], [])

    def test_success_series_checks_each_local_transfer(self):
        result = summary.summarize(ARCHIVE / 'L196')
        self.assertEqual((result['status'], result['accepted'], result['planned']), ('accepted', 5, 5))
        self.assertEqual([row['local']['tid'] for row in result['rounds']],
                         [352598329, 354803897, 354824289, 357974847, 358014879])
        old_codes = [row['spi_first']['old_session']['code'] if row['spi_first']['old_session'] else None
                     for row in result['rounds']]
        self.assertEqual(old_codes, [-216, -216, -216, None, -216])
        for row in result['rounds']:
            self.assertIsNone(row['spi_first']['new_session'])
            self.assertEqual((row['local']['bytes'], row['local']['crc32'], row['local']['resent']),
                             (3393986, '6abe20cd', 0))
            self.assertTrue(row['protected_readback'])
            self.assertIs(row['write']['auto_start'], True)
            self.assertEqual(row['pending'], [])

    def test_fault_windows_keep_first_new_error(self):
        for code in (-216, -217):
            lines = [(1, 4, 'dbg reboot'), (2, 6, 'SPI11 FAIL before_cleanup stage=RECEIVE ret=-216 blocks=0'),
                     (3, 6, 'SPI BOOT RESET INITIAL'), (4, 6, 'SPI DMA READY'),
                     (5, 6, 'P4R10 RX precheck=32 full=512'), (6, 6, 'SPI BOOT SYNC V2 ready'),
                     (7, 4, 'app p4local'), (8, 6, f'SPI PROBE FIRST reason={code} slot=1'),
                     (9, 6, 'SPI PROBE FIRST reason=-217 slot=1'), (10, 4, 'W52 LOCAL ret=-5 FAIL')]
            raw = chr(10).join(chr(9).join(map(str, row)) for row in lines).encode()
            _, faults, first, terminal = summary.scan_board(raw)
            self.assertEqual(faults['old_session']['code'], -216)
            self.assertEqual(faults['new_session']['code'], code)
            self.assertEqual(first['ns'], 8)
            self.assertEqual(terminal['code'], -5)

    def test_missing_board_trace_keeps_pending_intents(self):
        actual_read = Path.read_bytes

        def missing(path):
            if path == ARCHIVE / 'L196/tmp/R1/ordered/board-uart.tsv':
                raise FileNotFoundError(path)
            return actual_read(path)

        with patch.object(Path, 'read_bytes', missing):
            result = summary.summarize(ARCHIVE / 'L196')
        self.assertEqual((result['status'], result['accepted']), ('review', 4))
        row = result['rounds'][0]
        self.assertEqual(row['status'], 'evidence-incomplete')
        self.assertIn('local', row['pending'])
        self.assertEqual(row['next'], 'freeze-review-unconfirmed-intents')

    def test_modified_receipt_rejected(self):
        actual_read = Path.read_bytes

        def modified(path):
            data = actual_read(path)
            return data + b' ' if path == ARCHIVE / 'L196/tmp/R1/round-result.json' else data

        with patch.object(Path, 'read_bytes', modified):
            result = summary.summarize(ARCHIVE / 'L196')
        self.assertEqual(result['rounds'][0]['status'], 'evidence-incomplete')
        self.assertTrue(any('digest' in issue for issue in result['rounds'][0]['issues']))

    def test_cli_matches_api_and_reads_long_logs_once(self):
        actual_read = Path.read_bytes
        reads = {}

        def count(path):
            reads[path] = reads.get(path, 0) + 1
            return actual_read(path)

        output = io.StringIO()
        with patch.object(Path, 'read_bytes', count), contextlib.redirect_stdout(output):
            self.assertEqual(summary.main([str(ARCHIVE / 'L196')]), 0)
        self.assertEqual(json.loads(output.getvalue()), summary.summarize(ARCHIVE / 'L196'))
        self.assertEqual(sum(path.name == 'board-uart.tsv' for path in reads), 5)
        self.assertEqual(sum(path.name == 'local-uart.tsv' for path in reads), 5)
        self.assertEqual(max(reads.values()), 1)


if __name__ == '__main__':
    unittest.main()
