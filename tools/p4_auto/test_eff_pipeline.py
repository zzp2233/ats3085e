import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import eff_pipeline as pipeline
from eff_watch import Observer


RUN = ['run', '--authorize', 'L201:series', '--bench-free', '--owner', 'Sol29']


class PipelineTests(unittest.TestCase):
    def test_select_registered_series(self):
        plan = dict(id=pipeline.KEY, stages=[dict(id='A_5', tasks=[
            dict(id=k, resource='bench', bench='series') for k in ('L201','L203')])])
        self.assertEqual(pipeline.registered_series(plan, 'L203'), ('A_5','L203'))
        for bad in (None, 'L196', 'L202', 'L0203'):
            with self.assertRaises(ValueError):
                pipeline.registered_series(plan, bad)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.archive = root / 'L201'
        self.progress = self.archive / 'tmp/progress.jsonl'
        self.progress.parent.mkdir(parents=True)
        (self.archive / 'plan.txt').write_text('P4-UMA-ONECLICK L201\n', encoding='utf8')
        self.local = root / 'local'
        config = patch.multiple(pipeline, ARCHIVE=self.archive, LOCAL=self.local, DOCS=root)
        config.start()
        self.addCleanup(config.stop)
        # Enforce the offline boundary even if a test forgets a more specific mock.
        for name in ('run', 'Popen'):
            guard = patch.object(pipeline.subprocess, name, side_effect=AssertionError('unexpected subprocess'))
            guard.start()
            self.addCleanup(guard.stop)

    def test_prepare_registers_then_previews_without_authorization(self):
        with patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as child:
            self.assertEqual(pipeline.main(['prepare']), 0)
        self.assertEqual([call.args[0][6:] for call in child.call_args_list], [
            ['prepare-bench', 'uma-efficiency', 'L201'],
            ['bench', 'uma-efficiency', 'L201', 'series', '--owner', 'Sol29'],
        ])
        self.assertFalse(self.local.exists())

    def test_prepare_failure_skips_preview(self):
        with patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 2)) as child:
            self.assertEqual(pipeline.main(['prepare']), 2)
        child.assert_called_once()

    def test_run_requires_explicit_flags_and_exact_owner_and_scope(self):
        bad = [RUN[:i] + RUN[i + size:] for i, size in ((1, 2), (3, 1), (4, 2))]
        bad += [RUN[:2] + ['L200:series'] + RUN[3:], RUN[:-1] + ['A']]
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in bad:
                with self.subTest(argv=argv), self.assertRaises(SystemExit) as error:
                    pipeline.main(argv)
                self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.local.exists())

    def test_existing_original_intent_blocks_run(self):
        (self.archive / 'tmp/oneclick.once.json').touch()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(RUN), 1)
        self.assertFalse(self.local.exists())

    def test_single_observer_and_full_bridge_wait(self):
        archive = self.archive
        now = [0]
        stages = [
            (0, b'{"round":"R1","stage":"writer"}\n', False, None),
            (180, b'{"round":"R1","stage":"writer"}\n', False, None),
            (300, b'', False, None),
            (301, b'{"round":"R2","stage":"preflight"}\n', True, None),
            (305, b'', False, 0),  # The bridge has finished its post-run replay.
        ]

        class Child:
            def poll(child):
                now[0], raw, terminal, code = stages.pop(0)
                if raw:
                    with self.progress.open('ab') as stream:
                        stream.write(raw)
                if terminal:
                    (archive / 'REPORT.json').write_text('{"group":"L201","decision":"accepted","exit_code":0}',
                                                        encoding='utf8')
                return code

        summary = dict(status='accepted', accepted=5, planned=5, rounds=[])
        console = io.StringIO()
        with patch.object(pipeline.subprocess, 'Popen', return_value=Child()) as spawn, \
                patch.object(pipeline.eff_watch, 'Observer', side_effect=lambda path: Observer(path, clock=lambda: now[0])) as factory, \
                patch.object(pipeline.time, 'sleep') as sleep, \
                patch.object(pipeline.eff_summary, 'summarize', return_value=summary) as summarize, \
                patch.object(pipeline, 'git_snapshot', side_effect=[{'before': 1}, {'after': 1}]), \
                contextlib.redirect_stdout(console), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(RUN), 0)
            self.assertEqual(stages, [])
            self.assertEqual(sleep.call_count, 4)
            factory.assert_called_once_with(archive)
            summarize.assert_called_once_with(archive)
            self.assertEqual(spawn.call_args.args[0][6:], [
                'bench', 'uma-efficiency', 'L201', 'series', '--owner', 'Sol29', '--authorize',
                'L201:series', '--bench-free',
            ])
            # The original report already exists and the local intent remains.
            self.assertEqual(pipeline.main(RUN), 1)
            spawn.assert_called_once()
        watch = [json.loads(line) for line in (self.local / 'L201.watch.jsonl').read_text().splitlines()]
        self.assertEqual([r['round'] for r in watch if r['kind'] == 'round_change'], ['R1', 'R2'])
        self.assertEqual([r['code'] for r in watch if r['kind'] == 'alert'], ['no_progress', 'safety_review'])
        self.assertEqual([r['kind'] for r in watch].count('terminal'), 1)
        self.assertEqual(json.loads((self.local / 'L201.handoff.json').read_text(encoding='utf8'))['state'], '待复核')
        self.assertTrue((self.local / 'L201.handoff.md').is_file())
        self.assertTrue((self.local / 'L201.git-review.json').is_file())

    def test_spawn_failure_preserves_local_intent(self):
        with patch.object(pipeline.subprocess, 'Popen', side_effect=OSError('spawn failed')) as spawn, \
                patch.object(pipeline.eff_summary, 'summarize', return_value={'status': 'review'}), \
                patch.object(pipeline, 'git_snapshot', return_value={}), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(RUN), 1)
            self.assertEqual(pipeline.main(RUN), 1)
            spawn.assert_called_once()
        handoff = json.loads((self.local / 'L201.handoff.json').read_text(encoding='utf8'))
        self.assertEqual(handoff['state'], '待核查')
        self.assertEqual(handoff['watch_error'], 'spawn failed')
        self.assertFalse(self.progress.exists())

    def test_bridge_failure_survives_board_report_success(self):
        (self.archive / 'REPORT.json').write_text('{"decision":"accepted","exit_code":0}', encoding='utf8')
        self.local.mkdir()
        with patch.object(pipeline.eff_summary, 'summarize', return_value={'status': 'accepted'}), \
                patch.object(pipeline, 'git_snapshot', return_value={}):
            self.assertEqual(pipeline.assemble_report(3, None, 1, {}), 3)
        handoff = json.loads((self.local / 'L201.handoff.json').read_text(encoding='utf8'))
        self.assertEqual(handoff['state'], '待核查')

    def test_watch_error_does_not_interrupt_bridge(self):
        class ObserverFailure:
            def poll(self):
                raise OSError('watch log unavailable')

        class Child:
            def __init__(self):
                self.codes = iter((None, None, 3))

            def poll(self):
                return next(self.codes)

        with patch.object(pipeline.time, 'sleep') as sleep, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.watch_child(Child(), ObserverFailure(), io.StringIO()),
                             (3, 'watch log unavailable'))
        self.assertEqual(sleep.call_count, 2)


if __name__ == '__main__':
    unittest.main()
