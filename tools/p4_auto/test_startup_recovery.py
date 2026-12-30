"""Validate the original L192 R1 parser stop without importing device adapters."""
import unittest
from unittest.mock import patch

import startup_recovery as recovery


class Remount(unittest.TestCase):
    def test_fresh_ordered_events(self):
        from unittest.mock import Mock
        cap = Mock()
        cap.wait.side_effect = [(None, None, i) for i in (9, 12, 14)]
        self.assertEqual(recovery.wait_for_remount(cap, 6), 14)
        self.assertEqual([c.args[:2] for c in cap.wait.call_args_list], [(4, 6), (4, 9), (4, 12)])
        self.assertEqual(cap.guard.call_count, 3)

    def test_no_ble_no_release(self):
        from unittest.mock import Mock
        cap = Mock()
        cap.wait.side_effect = [(None, None, 9), (None, None, 12), TimeoutError()]
        with self.assertRaises(TimeoutError):
            recovery.wait_for_remount(cap, 6)


class SplitStop(unittest.TestCase):
    out = recovery.board.ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.29/L192/tmp/R1/ordered'

    def test_pinned_split_stop(self):
        result = recovery.split_stop_receipt(self.out)
        self.assertEqual((result['tid'], result['bytes'], result['crc32'], result['resent']),
                         (346457306, 3393986, '6abe20cd', 0))
        self.assertTrue(result['hardware_sha_check'])

    def test_wrong_round_and_wrong_stop(self):
        with self.assertRaisesRegex(ValueError, 'L192 R1 path required'):
            recovery.split_stop_receipt(self.out.parent.parent / 'R2/ordered')
        with patch.object(recovery.audit.Evidence, 'obj', return_value={
                'decision': 'freeze', 'stage': 'local-once', 'reason': 'other', 'writes': 0}):
            with self.assertRaisesRegex(ValueError, 'original UART split stop required'):
                recovery.split_stop_receipt(self.out)

    def test_split_flag_cannot_enter_restart_path(self):
        with patch.object(recovery, 'run') as run, self.assertRaises(SystemExit) as exc:
            recovery.main(['--source', '.', '--output', '.', '--authorize-missing-receipt',
                           '--l192-r1-uart-split-stop'])
        self.assertEqual(exc.exception.code, 2)
        run.assert_not_called()
