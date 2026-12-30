import contextlib
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import eff_watch


class ObserverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / 'archives/L201'
        self.progress = self.archive / 'tmp/progress.jsonl'
        self.progress.parent.mkdir(parents=True)
        self.report = self.archive / 'REPORT.json'
        self.now = 0
        self.observer = eff_watch.Observer(self.archive, clock=lambda: self.now,
                                           wall_clock=lambda: 1700000000 + self.now)

    def append(self, round_name, stage, **extra):
        with self.progress.open('ab') as stream:
            stream.write(json.dumps(dict(round=round_name, stage=stage, **extra)).encode() + b'\n')

    def poll(self, at):
        self.now = at
        return self.observer.poll()

    def test_idle_alerts_without_first_action(self):
        for before, at, code in [(59.9, 60, 'first_action'), (179.9, 180, 'no_progress'),
                                 (299.9, 300, 'safety_review')]:
            self.assertEqual(self.poll(before), [])
            alerts = self.poll(at)
            self.assertEqual([(item['kind'], item['code'], item['threshold_seconds']) for item in alerts],
                             [('alert', code, at)])
            self.assertEqual(self.poll(at), [])
        self.assertEqual(self.poll(900), [])

    def test_duplicate_and_heartbeat_leave_timer_untouched(self):
        self.append('series', 'bench-preflight', elapsed_seconds=1)
        self.assertEqual(self.poll(1)[0]['stage'], 'bench-preflight')
        self.append('series', 'bench-preflight', elapsed_seconds=59)
        self.append('R2', 'writer', kind='heartbeat')
        self.append('R2', 'heartbeat')
        self.append('R2', 'tick-123')
        self.assertEqual(self.poll(60), [])
        self.assertEqual(self.poll(181)[0]['code'], 'no_progress')
        self.assertEqual(self.poll(301)[0]['code'], 'safety_review')
        self.assertEqual(self.observer.position, self.progress.stat().st_size)

    def test_stage_and_same_stage_new_round_reset_alerts(self):
        self.append('R1', 'preflight')
        self.assertEqual(self.poll(1)[0]['round'], 'R1')
        self.assertEqual(self.poll(181)[0]['code'], 'no_progress')
        self.append('R2', 'preflight')
        self.assertEqual(self.poll(190)[0]['round'], 'R2')
        self.assertEqual(self.poll(369), [])
        self.assertEqual(self.poll(370)[0]['code'], 'no_progress')
        self.append('R2', 'writer')
        self.assertEqual(self.poll(400)[0]['stage'], 'writer')
        self.assertEqual(self.poll(579), [])

    def test_partial_write_and_corrupt_line(self):
        self.progress.write_bytes(b'{bad}\n{"round":"R1",')
        records = self.poll(10)
        self.assertEqual([item['code'] for item in records], ['invalid_progress_line'])
        self.assertEqual(self.observer.position, len(b'{bad}\n'))
        self.assertEqual(self.poll(11), [])
        with self.progress.open('ab') as stream:
            stream.write(b'"stage":"writer"}\r\n')
        self.assertEqual(self.poll(12)[0]['stage'], 'writer')
        self.assertEqual(self.poll(13), [])

    def test_attach_uses_source_timestamp_not_duplicate_timestamp(self):
        utc = datetime.fromtimestamp(1700000010, timezone.utc).isoformat()
        later = datetime.fromtimestamp(1700000170, timezone.utc).isoformat()
        self.append('R1', 'writer', utc=utc)
        self.append('R1', 'writer', utc=later)
        records = self.poll(190)
        self.assertEqual([item['kind'] for item in records], ['progress', 'alert'])
        self.assertEqual(records[1]['idle_seconds'], 180)

    def test_terminal_report_once_and_no_pending_alerts(self):
        self.report.write_text('{"decision":', encoding='utf-8')
        self.assertEqual(self.poll(1), [])
        self.report.write_text(json.dumps(dict(mode='run', group='L201', exit_code=3,
                                              decision='freeze', reason='private')), encoding='utf-8')
        records = self.poll(300)
        self.assertEqual([(item['kind'], item['exit_code']) for item in records], [('terminal', 3)])
        self.assertNotIn('private', str(records))
        self.assertEqual(self.poll(600), [])

    def test_cli_follow_records_progress_and_stops_on_success(self):
        self.append('R1', 'writer')
        self.append('R1', 'writer')
        original = self.progress.read_bytes()
        notices = self.root / 'local'

        def finish(_):
            self.report.write_text('{"mode":"run","group":"L201","exit_code":0,"decision":"accepted"}',
                                   encoding='utf-8')

        stdout = io.StringIO()
        with patch.multiple(eff_watch, ARCHIVES=self.archive.parent, NOTICES=notices), \
                patch.object(eff_watch.time, 'sleep', side_effect=finish) as wait, contextlib.redirect_stdout(stdout):
            self.assertEqual(eff_watch.main(['L201', '--follow']), 0)
        self.assertEqual(wait.call_count, 1)
        log = (notices / 'L201.watch.jsonl').read_text(encoding='utf-8')
        self.assertEqual(log, stdout.getvalue())
        self.assertEqual([json.loads(line)['kind'] for line in log.splitlines()], ['progress', 'terminal'])
        self.assertEqual(self.progress.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
