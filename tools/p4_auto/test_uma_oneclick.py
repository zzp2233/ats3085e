import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import uma_oneclick as one


class OneClick(unittest.TestCase):
    def test_historical_write_and_local_replay_are_offline(self):
        with patch.object(one.board, 'adapters', side_effect=AssertionError('hardware forbidden')):
            _, uma, inputs = one.offline_inputs()
            root = one.phase / 'L192/tmp'
            one.verify_archived_hashes(root.parent)
            report = dict(rounds=[], consecutive_passes=0)
            self.assertEqual(one.replay(root, uma, report), 3)
            self.assertEqual((inputs['records'], inputs['fat_entries']), (199, 96))
            self.assertEqual(report['write'], 'app-only-complete')
            self.assertEqual(report['independent_local']['tid'], 346457306)
            self.assertEqual(report['independent_readback']['records'], 199)
            self.assertEqual(report['consecutive_passes'], 0)

    def test_closed_without_authorization(self):
        with patch.object(one, 'live') as live, redirect_stdout(io.StringIO()):
            self.assertEqual(one.main(['run']), 3)
            self.assertEqual(one.main(['resume', '--authorize', 'L194', '--evidence', 'L192']), 3)
        live.assert_not_called()

    def test_five_rounds_and_first_failure(self):
        def round_result(source, folder, expected, adapters, resume, *, progress, require_auto):
            self.assertTrue(require_auto)
            return dict(round=folder.name, local={'tid': int(folder.name[1:])}, decision='accepted',
                        downloader_auto_start=folder.name != stop, resumed=resume)

        for stop, count, code in ((None, 5, 0), ('R2', 1, 3)):
            with self.subTest(stop=stop), patch.object(one.series, 'run_round', side_effect=round_result) as action, \
                    patch.object(one, 'round_details', side_effect=lambda folder, result: result):
                report = dict(rounds=[], consecutive_passes=0)
                self.assertEqual(one.execute_rounds(Path('.'), None, [None] * 4, report, Mock()), code)
                self.assertEqual(report['consecutive_passes'], count)
                self.assertEqual(action.call_count, count if code == 0 else count + 1)

    def test_resume_only_reaches_one_written_round(self):
        uma = Mock()
        uma.usb_state.return_value = 'normal'
        root = one.phase / 'L193/tmp'
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder = Path(tmp) / 'R1'
            (folder / 'ordered').mkdir(parents=True)
            for name in ('preflash.pass.json', 'uma-install.once.json'):
                (folder / name).touch()
            result = dict(round='R1', local={'tid': 17}, resumed=True, decision='accepted', downloader_auto_start=True)
            with patch.object(one, 'existing_write', return_value=('app-only-complete', True)), \
                    patch.object(one, 'round_details', return_value=result), \
                    patch.object(one.series, 'run_round', return_value=result) as action:
                report = dict(rounds=[], consecutive_passes=0)
                self.assertEqual(one.execute_rounds(Path(tmp), None, [None, None, None, uma], report, Mock(), resume=True), 3)
                action.assert_called_once()
                self.assertTrue(action.call_args.args[-1])
                self.assertTrue(report['operator_resumed'])
                self.assertEqual(report['consecutive_passes'], 0)

    def test_live_wrapper_archives_failure_and_refuses_reentry(self):
        with tempfile.TemporaryDirectory(dir=one.phase / 'L193/tmp') as scratch:
            archive = Path(scratch) / 'L196'
            root = archive / 'tmp'
            root.mkdir(parents=True)
            (archive / 'plan.txt').write_text('P4-UMA-ONECLICK L196', encoding='utf-8')
            uma = Mock()
            uma.usb_state.return_value = 'normal'
            inputs = dict(downloader_present=True, packages=[dict(sha256='a' * 64, path='fixture.zip')])
            with patch.object(one, 'phase', archive.parent), \
                    patch.object(one, 'offline_inputs', return_value=(None, uma, inputs)), \
                    patch.object(one.board, 'adapters', return_value=[None, None, None, uma]) as adapters, \
                    patch.object(one, 'execute_rounds', side_effect=ValueError('ordered check stopped')) as execute, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(one.main(['run', '--authorize', 'L196']), 3)
                self.assertEqual(one.main(['run', '--authorize', 'L196']), 3)
            adapters.assert_called_once()
            execute.assert_called_once()
            self.assertTrue((root / 'oneclick.once.json').is_file())
            self.assertEqual(json.loads((archive / 'REPORT.json').read_bytes())['reason'], 'ordered check stopped')
            one.verify_archived_hashes(archive)
            (root / 'console.log').write_text('changed', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'evidence digest changed'):
                one.verify_archived_hashes(archive)

    def test_failure_preserves_success_count(self):
        def stopped(mode, group, report, start):
            report.update(successful_rounds=1, consecutive_passes=1)
            return 3

        output = io.StringIO()
        with patch.object(one, 'live', side_effect=stopped), redirect_stdout(output):
            self.assertEqual(one.main(['run', '--authorize', 'L196']), 3)
        report = json.loads(output.getvalue())
        self.assertEqual((report['successful_rounds'], report['consecutive_passes']), (1, 0))

    def test_bench_lease_excludes_other_groups(self):
        with one.bench_lease(), self.assertRaisesRegex(ValueError, 'already leased'):
            with one.bench_lease():
                self.fail('accepted a second lease')
