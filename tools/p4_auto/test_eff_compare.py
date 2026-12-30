from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

import eff_compare as compare


ARCHIVE = Path(__file__).resolve().parents[2] / 'artifacts/board_test/V2/P4_V2_0/V2.0.29'
BASE = ARCHIVE / 'L196'
CANDIDATE = ARCHIVE / 'L201'


class EfficiencyCompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = compare.load_group(BASE)
        cls.candidate = compare.load_group(CANDIDATE)

    def test_actual_groups_and_totals(self):
        detail, overview = compare.compare(BASE, CANDIDATE)
        totals = {row[2]: row for row in overview}
        self.assertEqual(len(detail), 5 * len(compare.METRICS))
        top = totals['invocation_seconds']
        self.assertEqual(top[3:6], (5, 5, 5))
        self.assertAlmostEqual(top[8], 702.514)
        self.assertAlmostEqual(top[9], 658.392)
        self.assertAlmostEqual(top[10], -44.122)
        self.assertAlmostEqual(top[11], -6.280586579)
        self.assertAlmostEqual(totals['local.uart_echo_to_pass_ns'][10], 0.2829418)
        self.assertEqual(len({row[2] for row in overview}), len(overview))

    def test_missing_detail_and_zero_denominator(self):
        detail, overview = compare.compare(BASE, CANDIDATE)
        path = 'timing_detail_seconds.preflash.journal_read'
        aggregate = next(row for row in overview if row[2] == path)
        self.assertEqual(aggregate[3:7], (0, 5, 0, None))
        self.assertEqual(aggregate[8:], (None,) * 5)
        for row in (row for row in detail if row[5] == path):
            self.assertIsNone(row[6])
            self.assertGreater(row[7], 0)
            self.assertEqual(row[8:], (None, None))
        self.assertEqual(compare.delta(0, 2), (2, None))
        self.assertEqual(compare.delta(1, None), (None, None))
        for invalid in (False, -1, float('nan'), '0'):
            with self.assertRaises(ValueError):
                compare.duration({'invocation_seconds': invalid}, compare.METRICS[0])

    def test_wrong_package_rejected(self):
        candidate = deepcopy(self.candidate)
        candidate[0]['inputs']['packages'][0]['sha256'] = 'a' * 64
        with patch.object(compare, 'load_group', side_effect=[self.base, candidate]):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                compare.compare(BASE, CANDIDATE)

    def test_missing_round_or_protection_rejected(self):
        report, replay = deepcopy(self.base)
        report['rounds'].pop()
        with self.assertRaises(ValueError):
            compare.validate(report, replay, BASE.name)
        report, replay = deepcopy(self.base)
        replay['rounds'][0]['protected_readback'] = False
        with self.assertRaises(ValueError):
            compare.validate(report, replay, BASE.name)

    def test_duplicate_transaction_rejected(self):
        report, replay = deepcopy(self.base)
        tid = report['rounds'][0]['local']['tid']
        report['rounds'][1]['local']['tid'] = tid
        replay['rounds'][1]['local']['tid'] = tid
        with self.assertRaisesRegex(ValueError, '事务重复'):
            compare.validate(report, replay, BASE.name)
        candidate = deepcopy(self.candidate)
        candidate[0]['rounds'][0]['local']['tid'] = tid
        candidate[1]['rounds'][0]['local']['tid'] = tid
        with patch.object(compare, 'load_group', side_effect=[self.base, candidate]):
            with self.assertRaisesRegex(ValueError, '事务 ID 有重用'):
                compare.compare(BASE, CANDIDATE)

    def test_output_inside_archive_rejected_before_replay(self):
        with patch.object(compare, 'compare') as run, patch('sys.stderr'):
            with self.assertRaises(SystemExit) as error:
                compare.main([str(BASE), str(CANDIDATE), str(BASE / 'output')])
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
