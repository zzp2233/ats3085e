"""Incremental local observer for a one-click group's archive.

Keep one Observer instance and call poll() for new notices. The CLI also
appends those notices to docs/自动化/.local/uma-efficiency/<group>.watch.jsonl.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time


ROOT = Path(__file__).resolve().parents[2]
ARCHIVES = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.29'
NOTICES = ROOT / 'docs/自动化/.local/uma-efficiency'
GROUP = re.compile(r'L[1-9][0-9]*')
SERIES_STAGES = {'bench-preflight', 'archive'}
ROUND_STAGES = {
    'preflight', 'writer', 'write-receipt', 'ordered-start', 'ats-first',
    'uma-second', 'fat-and-eject', 'ats-remount', 'local-once', 'post-local',
    'round-replay', 'accepted',
}
ROUND = re.compile(r'R[1-5]')
ALERTS = (
    (60, 'first_action', '核对首个有效动作及原任务是否已启动。'),
    (180, 'no_progress', '核对原进程、最后动作和关联回执。'),
    (300, 'safety_review', '核实安全终态、未决动作和资源交还，再决定是否暂挂。'),
)


class Observer:
    """Read only appended rows after the first poll. Deduplicate per instance.

    clock measures elapsed time. wall_clock dates existing progress when
    attaching to a running archive. With no progress, timing starts at attach.
    """

    def __init__(self, archive, *, clock=time.monotonic, wall_clock=time.time):
        self.archive = Path(archive)
        self.group = self.archive.name
        if not GROUP.fullmatch(self.group):
            raise ValueError('expected group name L<number>')
        self.progress = self.archive / 'tmp/progress.jsonl'
        self.report = self.archive / 'REPORT.json'
        self.clock = clock
        self.wall_clock = wall_clock
        self.last_change = clock()
        self.position = 0
        self.state = None
        self.alerted = set()
        self.terminal = None
        self.source_problems = set()

    def _notice(self, kind, **fields):
        return dict(kind=kind, group=self.group, archive=str(self.archive), **fields)

    def _problem(self, code, source):
        if code in self.source_problems:
            return []
        self.source_problems.add(code)
        return [self._notice('source_warning', code=code, source=str(source))]

    def _progress_notices(self, now):
        notices = []
        try:
            with self.progress.open('rb') as stream:
                if stream.seek(0, 2) < self.position:
                    return self._problem('progress_truncated', self.progress)
                stream.seek(self.position)
                for raw in stream:
                    if not raw.endswith(b'\n'):
                        break  # Read the incomplete line again on the next poll.
                    self.position += len(raw)
                    if not raw.strip():
                        continue
                    try:
                        event = json.loads(raw.decode('utf-8-sig'))
                    except ValueError:
                        notices.extend(self._problem('invalid_progress_line', self.progress))
                        continue
                    notice = self._observe(event, now)
                    if notice is not None:
                        notices.append(notice)
        except FileNotFoundError:
            pass
        except OSError:
            notices.extend(self._problem('progress_read_error', self.progress))
        return notices

    def _observe(self, event, now):
        if not isinstance(event, dict):
            return None
        round_name, stage = event.get('round'), event.get('stage')
        if not isinstance(round_name, str) or not isinstance(stage, str):
            return None
        if round_name == 'series':
            valid = stage in SERIES_STAGES
        else:
            valid = ROUND.fullmatch(round_name) and stage in ROUND_STAGES
        if not valid or event.get('kind') == 'heartbeat' or event.get('event') == 'heartbeat':
            return None
        if self.state == (round_name, stage):
            return None

        self.state = round_name, stage
        self.alerted.clear()
        fields = dict(round=round_name, stage=stage)
        elapsed = event.get('elapsed_seconds')
        if type(elapsed) in (int, float) and 0 <= elapsed < float('inf'):
            fields['elapsed_seconds'] = elapsed
        self.last_change = now
        utc = event.get('utc')
        if isinstance(utc, str):
            try:
                stamp = datetime.fromisoformat(utc.replace('Z', '+00:00'))
                if stamp.tzinfo is not None:
                    self.last_change = now - max(0.0, self.wall_clock() - stamp.timestamp())
                    fields['utc'] = stamp.astimezone(timezone.utc).isoformat()
            except (ValueError, OSError, OverflowError):
                pass
        return self._notice('progress', **fields)

    def _terminal_notices(self):
        try:
            with self.report.open(encoding='utf-8-sig') as stream:
                report = json.load(stream)
        except (FileNotFoundError, ValueError):
            return []  # A report can be visible while being written.
        except OSError:
            return self._problem('report_read_error', self.report)
        if not isinstance(report, dict) or report.get('group', self.group) != self.group:
            return self._problem('report_group_or_shape', self.report)
        if report.get('mode', 'run') != 'run':
            return self._problem('report_mode_mismatch', self.report)
        code, decision = report.get('exit_code'), report.get('decision')
        if type(code) is not int or not 0 <= code <= 255:
            return []
        if decision != ('accepted' if code == 0 else 'freeze'):
            return []
        self.terminal = self._notice('terminal', decision=decision, exit_code=code, report=str(self.report))
        return [self.terminal]

    def poll(self):
        """Return fresh notices, including at most one terminal notice."""
        if self.terminal is not None:
            return []
        now = self.clock()
        notices = self._progress_notices(now)
        notices.extend(self._terminal_notices())
        if self.terminal is None:
            idle = max(0.0, now - self.last_change)
            for delay, code, message in ALERTS:
                if idle < delay or code in self.alerted or (delay == 60 and self.state is not None):
                    continue
                self.alerted.add(code)
                round_name, stage = self.state or (None, None)
                notices.append(self._notice('alert', code=code, threshold_seconds=delay,
                                            idle_seconds=round(idle, 3), round=round_name,
                                            stage=stage, message=message))
        return notices


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', help='one-click group number, e.g. L201')
    parser.add_argument('--follow', action='store_true', help='poll until a terminal report appears')
    args = parser.parse_args(argv)
    if not GROUP.fullmatch(args.group):
        parser.error('expected group number L<number>')
    observer = Observer(ARCHIVES / args.group)
    logfile = NOTICES / f'{args.group}.watch.jsonl'
    try:
        while True:
            records = observer.poll()
            if records:
                logfile.parent.mkdir(parents=True, exist_ok=True)
                with logfile.open('a', encoding='utf-8') as stream:
                    for record in records:
                        line = json.dumps(record, ensure_ascii=True)
                        print(line, file=stream, flush=True)
                        print(line, flush=True)
            if observer.terminal is not None:
                return observer.terminal['exit_code']
            if not args.follow:
                return 0
            time.sleep(2)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        parser.exit(1, f'eff_watch: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
