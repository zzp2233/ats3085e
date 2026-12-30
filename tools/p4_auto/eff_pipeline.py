"""Run a registered series through the existing flow bridge and observe its archive."""

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import eff_summary
import eff_watch


ROOT = eff_watch.ROOT
DOCS = ROOT / 'docs/自动化'
FLOW = DOCS / 'p4-flow/scripts/flow.py'
LOCAL = eff_watch.NOTICES
REPOSITORIES = {
    'ATS': ROOT,
    'UMA': Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644'),
}
KEY, MODE, OWNER = 'uma-efficiency', 'series', 'Sol29'


def registered_series(plan, group=None):
    if plan['id'] != KEY:
        raise ValueError('计划不匹配')
    choices = [(s['id'], t['id']) for s in plan['stages'] for t in s['tasks']
               if t.get('bench') == MODE and t.get('resource') == 'bench'
               and re.fullmatch(r'L[1-9][0-9]*', t['id']) and int(t['id'][1:]) > 196
               and (group is None or t['id'] == group)]
    if len(choices) != 1:
        raise ValueError('请通过 --group 指定唯一已登记的五轮组号')
    return choices[0]


PLAN = json.loads((DOCS / '计划' / (KEY + '.json')).read_text(encoding='utf-8-sig'))
STAGE, GROUP = registered_series(PLAN, next(t['id'] for s in PLAN['stages'] for t in s['tasks']
                                           if t.get('bench') == MODE))
ARCHIVE = eff_watch.ARCHIVES / GROUP
AUTHORIZATION = f'{GROUP}:{MODE}'


def flow_command(*args):
    return [sys.executable, '-B', '-u', '-X', 'utf8', str(FLOW), *args]


def bench_command():
    return flow_command('bench', KEY, GROUP, MODE, '--owner', OWNER)


def prepare():
    registration = subprocess.run(flow_command('prepare-bench', KEY, GROUP), cwd=DOCS)
    if registration.returncode:
        return registration.returncode
    return subprocess.run(bench_command(), cwd=DOCS).returncode


def git_snapshot():
    commands = {
        'root': ('rev-parse', '--show-toplevel'),
        'head': ('rev-parse', 'HEAD'),
        'status': ('status', '--porcelain=v1', '-b', '--untracked-files=all'),
        'staged': ('diff', '--cached', '--name-status'),
        'unstaged': ('diff', '--name-status'),
    }
    result = {}
    for name, repo in REPOSITORIES.items():
        result[name] = fields = {}
        for key, args in commands.items():
            try:
                process = subprocess.run(['git', '--no-optional-locks', '-c', 'core.quotePath=false', *args],
                                         cwd=repo, capture_output=True, encoding='utf-8', errors='replace',
                                         timeout=10)
                fields[key] = dict(exit_code=process.returncode, lines=process.stdout.splitlines())
            except (OSError, subprocess.TimeoutExpired) as exc:
                fields[key] = dict(error=type(exc).__name__)
    return result


def write_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def watch_child(child, observer, log):
    last_round = None
    watch_error = None
    interrupted = False
    while True:
        try:
            # If the bridge just exited, this poll also drains its final rows.
            code = child.poll()
            if watch_error is None:
                try:
                    for row in observer.poll():
                        if row['kind'] == 'progress' and row['round'] != last_round:
                            last_round = row['round']
                            if last_round != 'series':
                                notice = {**row, 'kind': 'round_change'}
                                print(json.dumps(notice, ensure_ascii=True), file=log, flush=True)
                        line = json.dumps(row, ensure_ascii=True)
                        print(line, file=log, flush=True)
                        print(line, flush=True)
                except (OSError, ValueError) as exc:
                    watch_error = str(exc)
                    print(f'观察记录异常，继续等待原工作流收尾。{exc}', file=sys.stderr, flush=True)
            if code is not None:
                return code, watch_error
            time.sleep(2)
        except KeyboardInterrupt:
            if not interrupted:
                print('仍在等待原工作流安全结束。', file=sys.stderr, flush=True)
                interrupted = True


def assemble_report(code, watch_error, elapsed, before):
    try:
        summary = eff_summary.summarize(ARCHIVE)
    except (OSError, ValueError) as exc:
        summary = dict(status='review', issues=[str(exc)], rounds=[])
    write_json(LOCAL / f'{GROUP}.summary.json', summary)
    write_json(LOCAL / f'{GROUP}.git-review.json', dict(before=before, after=git_snapshot()))
    ready = code == 0 and summary.get('status') == 'accepted' and watch_error is None
    state = '待复核' if ready else '待核查'
    accepted, planned = summary.get('accepted'), summary.get('planned')
    rows = [dict(round=row.get('round'), status=row.get('status'), stage=row.get('recorded_stage'))
            for row in summary.get('rounds', [])]
    fragment = dict(group=GROUP, phase='V2.0.29', task_stage=STAGE, state=state,
                    flow_exit_code=code, elapsed_seconds=elapsed, archive=str(ARCHIVE),
                    accepted=accepted, planned=planned, rounds=rows, watch_error=watch_error,
                    summary=f'{GROUP}.summary.json', git_review=f'{GROUP}.git-review.json')
    write_json(LOCAL / f'{GROUP}.handoff.json', fragment)
    with (LOCAL / f'{GROUP}.handoff.md').open('x', encoding='utf-8') as stream:
        print(f'# {GROUP} 报告与总账待审片段\n', file=stream)
        print(f'| 阶段 | 笔次 | 状态 | 工作流退出码 | 完整轮数 | 前台秒数 |', file=stream)
        print('|---|---|---|---:|---:|---:|', file=stream)
        count = f'{accepted}/{planned}' if accepted is not None and planned is not None else '待核实'
        print(f'| V2.0.29 {STAGE} | {GROUP} | {state} | {code} | {count} | {elapsed:.3f} |', file=stream)
        print('\n| 轮次 | 摘要判定 | 最后阶段 |\n|---|---|---|', file=stream)
        for row in rows:
            print(f"| {row['round']} | {row['status']} | {row['stage'] or '—'} |", file=stream)
        print(f'\n原档在 {ARCHIVE}。由 A 核对后纳入总账。', file=stream)
    return code if code else (0 if ready else 3)


def run():
    marker = f'P4-UMA-ONECLICK {GROUP}'
    if marker not in (ARCHIVE / 'plan.txt').read_text(encoding='utf-8-sig').splitlines():
        raise ValueError('组登记不匹配')
    if any((ARCHIVE / path).exists() for path in ('REPORT.json', 'tmp/oneclick.once.json')):
        raise ValueError('已有原组意图或终态回执，请核对原档')
    LOCAL.mkdir(parents=True, exist_ok=True)
    with (LOCAL / f'{GROUP}.pipeline.once.json').open('x', encoding='utf-8') as lock:
        json.dump(dict(group=GROUP, authorization=AUTHORIZATION, owner=OWNER, utc=time.time()), lock)
        lock.flush()
        os.fsync(lock.fileno())
    before = git_snapshot()
    observer = eff_watch.Observer(ARCHIVE)
    with (LOCAL / f'{GROUP}.watch.jsonl').open('a', encoding='utf-8') as log:
        started = time.monotonic()
        command = bench_command() + ['--authorize', AUTHORIZATION, '--bench-free']
        try:
            # Keep an operator Ctrl+C local to this foreground observer on Windows.
            child = subprocess.Popen(command, cwd=DOCS, stdin=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        except OSError as exc:
            return assemble_report(1, str(exc), time.monotonic() - started, before)
        code, watch_error = watch_child(child, observer, log)
        elapsed = time.monotonic() - started
    return assemble_report(code, watch_error, elapsed, before)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('prepare', help='register the selected group and preview the bench command')
    live = commands.add_parser('run', help='run the approved series in the foreground')
    live.add_argument('--authorize', required=True, choices=[AUTHORIZATION])
    live.add_argument('--bench-free', required=True, action='store_true')
    live.add_argument('--owner', required=True, choices=[OWNER])
    args = parser.parse_args(argv)
    try:
        return prepare() if args.command == 'prepare' else run()
    except (OSError, ValueError) as exc:
        print(f'eff_pipeline: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    selection = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selection.add_argument('--group')
    options, remaining = selection.parse_known_args()
    try:
        STAGE, GROUP = registered_series(PLAN, options.group)
    except ValueError as exc:
        selection.error(str(exc))
    ARCHIVE = eff_watch.ARCHIVES / GROUP
    AUTHORIZATION = f'{GROUP}:{MODE}'
    raise SystemExit(main(remaining))
