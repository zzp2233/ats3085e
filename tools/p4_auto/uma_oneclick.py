"""Fixed L64 / R10 five-round entry point. Inspect and replay read disk only."""
import argparse
import contextlib
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import msvcrt
from pathlib import Path
import re
import subprocess
import sys
import time

import uma_restore_series as series
from flash_boards import load_uma
from model import ARCHIVE, digest
from uma_sdk import group_number, registered_group

board = series.board
require = series.audit.require
phase = ARCHIVE / 'V2.0.29'
source = phase / 'L182'
deps = ARCHIVE / 'V2.0.23/L102/tmp/pydeps'


def repository(root):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True,
                                       encoding='utf-8', errors='replace').splitlines()
    require(Path(git('rev-parse', '--show-toplevel')[0]).resolve() == root.resolve(), 'repository root mismatch')
    branch, = git('branch', '--show-current')
    require(branch == 'main', 'main branch required')
    return dict(root=str(root), branch=branch, head=git('rev-parse', 'HEAD')[0],
                status=git('-c', 'core.quotePath=false', 'status', '--porcelain=v1'))


def offline_inputs():
    ats_repo = repository(board.ROOT)
    uma_repo = repository(series.UMA)
    if deps.is_dir():
        sys.path.append(str(deps))
    expected = board.verify_source(source)
    series.verify_reference(source)
    baseline = series.audit.Evidence(ARCHIVE / 'V2.0.20/L64')
    metadata = baseline.obj('build.json')
    ats = baseline.root / metadata['package']
    require(digest(ats) == baseline.pins[ats.name] == board.ATS_SHA, 'L64 package digest mismatch')
    require(metadata['version'] == board.VERSION and metadata['storage_flags'] == [True, True, False],
            'L64 version or protection flags')
    uma = load_uma(series.UMA)
    uma.validate(series.PACKAGE.read_bytes(), board.UMA_SHA)
    count, *_ = series.audit.journal_state(expected[0], expected[1])
    require(count == 199 and len(expected[2]) == 96, 'protection baseline differs')
    return expected, uma, dict(ats=ats_repo, uma=uma_repo, baseline=str(source), records=count, fat_entries=96,
                               ats_version=board.VERSION, downloader_present=uma.TOOL.is_file(),
                               packages=[{'path': str(ats), 'sha256': board.ATS_SHA},
                                         {'path': str(series.PACKAGE), 'sha256': board.UMA_SHA}])


def create_text(path, content):
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(content)


def operation_sheet(group):
    command = f'py -3.9 -B tools/p4_auto/uma_oneclick.py run --authorize {group}'
    return f'''# P4_V2_0 · V2.0.29 · {group} 五轮顺序验收

- **现在做** A 放行后执行 {group} 五轮自动验收。
- **需要你做** 交付独占台架并保持当前保护配对和接线。
- **做完看** 五轮写入回执、顺序启动、本地全长和保护读回。

### P4_V2_0 · {group} R1–R5

**烧哪块板。** 每轮 503 写一次 {series.PACKAGE.name}，APP_ONLY。ATS 沿用已实装的 {board.VERSION} 保护版。

**接线怎么改。** 沿用 COM4 ATS、COM5 AT、COM6 日志与核准的 USB 位置。

**完整命令。** 在 ATS 工程根执行一次。

~~~powershell
{command}
~~~

**等什么标志。** 下载器退出并验证 APP 写入后，ATS 先软启并确认版本、NOR、SPI，再独立软启 503。盘安全退出后做一次本地全长。

**PASS 条件。** 五轮分别具备成功写入回执、顺序启动、唯一事务号、双端 3,393,986 B 和 CRC32 6abe20cd、零重发及保护证据。首次异常冻结。

**回传什么。** 各轮原始目录、进度、中文报告、机器报告和 SHA-256 清单。
'''


def download_timing(folder):
    flash = folder / 'uma-flash'
    fields = {}
    for file, pattern, name in (
            ('adownload.log', rb'<COM7> all finished\. total time: ([0-9.]+)s', 'vendor_write_seconds'),
            ('adownload.log', rb'SDK post-result wait seconds=([0-9.]+)', 'sdk_drain_seconds'),
            ('session.log', rb'Elapsed since (?:adownload|SDK) launch: ([0-9.]+)s', 'download_launch_to_start_confirmation_seconds')):
        path = flash / file
        if path.is_file():
            hits = re.findall(pattern, path.read_bytes())
            if len(hits) == 1:
                fields[name] = float(hits[0])
    return fields


def rounds_at(root):
    return [root / f'R{index}' for index in range(1, 6)]


def round_details(folder, result):
    ordered = folder / 'ordered'
    original = series.load(ordered / 'recovery-report.json')
    for name, fields in (
            ('ats-ready.json', dict(version=board.VERSION, nor=True, spi=True, from_writer=False)),
            ('uma-ready.json', dict(usb='normal', model='UMA503-V7', rx_dma_boot=True)),
            ('msc-exit.json', dict(present=False))):
        require(series.load(ordered / name) == fields, f'{folder.name}: {name} differs')
    intents = [series.load(ordered / f'{name}.once.json') for name in ('ats-boot', 'uma-boot', 'local')]
    require([(item['port'], item['command']) for item in intents] ==
            [(4, 'dbg reboot'), (5, 'AT+CFUN=1,1'), (4, 'app p4local')], 'ordered action intent mismatch')
    require(intents[0]['time_ns'] < intents[1]['time_ns'] < intents[2]['time_ns'], 'ordered action intent time mismatch')
    raw = (ordered / 'board-uart.tsv').read_bytes().split(b'\n')
    offset = 0
    for port, token in ((4, b'dbg reboot'), (4, board.VERSION.encode()),
                        (4, b'fs (/NOR:) init success'), (4, b'spi2_rc=0'),
                        (6, b'SPI DMA READY'), (6, b'SPI BOOT SYNC V2 ready'), (4, b'app p4local')):
        for offset in range(offset, len(raw)):
            fields = raw[offset].split(b'\t', 2)
            if len(fields) == 3 and fields[1] == str(port).encode() and token in fields[2]:
                offset += 1
                break
        else:
            raise ValueError(f'{folder.name}: ordered UART marker missing: {token!r}')
    return dict(result, ordered_seconds=original['seconds'], **download_timing(folder))


def record_round(folder, result, report, seen):
    details = round_details(folder, result)
    tid = details['local']['tid']
    require(tid not in seen, 'duplicate transaction across rounds')
    seen.add(tid)
    report['rounds'].append(details)
    report['successful_rounds'] = len(report['rounds'])
    if series.counts_for_series(details):
        report['consecutive_passes'] += 1
        return True
    return False


def existing_write(folder, uma):
    if not (folder / 'uma-install.once.json').is_file():
        return 'no-write-intent', None
    try:
        return 'app-only-complete', series.write_receipt(folder, uma)
    except (OSError, ValueError, KeyError):
        return 'write-unconfirmed', None


def replay(root, uma, report):
    seen = set()
    for folder in rounds_at(root):
        if not (folder / 'round-result.json').is_file():
            write, auto = existing_write(folder, uma)
            report.update(stage=folder.name, write=write, downloader_auto_start=auto,
                          failure_timing=download_timing(folder))
            local = folder / 'ordered/local-uart.tsv'
            if local.is_file():
                report['independent_local'] = series.recovery.replay_transfer(local.read_bytes())
            final = folder / 'ordered/final-readback.json'
            if final.is_file():
                readback = series.load(final)
                require(readback.get('local') == report.get('independent_local') and readback.get('records') == 199,
                        'terminal readback receipt differs')
                report['independent_readback'] = readback
            return 3
        if not record_round(folder, series.replay_round(folder, uma), report, seen):
            report['stage'] = folder.name
            return 3
    return 0


def execute_rounds(root, expected, adapters, report, progress, *, resume=False):
    uma = adapters[3]
    seen = set()
    for folder in rounds_at(root):
        report['stage'] = folder.name
        if resume and (folder / 'round-result.json').is_file():
            result = series.replay_round(folder, uma)
        else:
            if resume:
                require(series.resume_allowed(folder), 'no untouched ordered check for existing write')
                require(existing_write(folder, uma)[0] == 'app-only-complete', 'original write unconfirmed')
                uma.check_idle()
                require(uma.usb_state(board.UMA_USB) == 'normal', 'runtime USB unavailable; hold original write')
            try:
                result = series.run_round(source, folder, expected, adapters, resume,
                                          progress=lambda stage: progress(folder.name, stage), require_auto=True)
            except (OSError, RuntimeError, ValueError, KeyError, AssertionError, KeyboardInterrupt):
                write, auto = existing_write(folder, uma)
                report.update(write=write, downloader_auto_start=auto, failure_timing=download_timing(folder))
                receipt = folder / 'ordered/recovery-report.json'
                if receipt.is_file():
                    report['ordered_failure'] = series.load(receipt)
                raise
            if resume:
                record_round(folder, result, report, seen)
                report['operator_resumed'] = True
                report['reason'] = '已完成原写入轮次的顺序复验，连续验收已中断'
                return 3
        if not record_round(folder, result, report, seen):
            report['reason'] = '本轮缺少下载器自启凭证或已人工续验，连续验收已中断'
            return 3
        progress(folder.name, 'accepted')
    return 0 if not resume else 3


def manifest(archive, files, name):
    create_text(archive / name, ''.join(f'{digest(path)}  {path.relative_to(archive).as_posix()}\n'
                                        for path in sorted(files)))


def verify_archived_hashes(archive):
    pairs = [(prefix + 'SHA256SUMS.txt', prefix + 'EVIDENCE_SHA256SUMS.txt') for prefix in ('', 'RESUME_')]
    if archive.name == 'L192':
        pairs = [('R1_RESUME_SHA256SUMS.txt', None), ('R1_FINAL_READBACK_SHA256SUMS.txt', None)]
    for summary, raw in pairs:
        if (archive / summary).is_file():
            evidence = series.audit.Evidence(archive, summary)
            for name in evidence.pins:
                evidence.read(name)
            if raw:
                require(raw in evidence.pins, 'evidence manifest is not pinned')
        if raw and (archive / raw).is_file():
            evidence = series.audit.Evidence(archive, raw)
            for name in evidence.pins:
                evidence.read(name)


def archive_result(root, report, mode, start):
    archive = root.parent
    prefix = '' if mode == 'run' else 'RESUME_'
    tick = time.perf_counter()
    # Capture the raw evidence inventory before the reporting files are created.
    evidence = [path for path in root.rglob('*') if path.is_file() and path.name != 'series.lease']
    manifest(archive, evidence, prefix + 'EVIDENCE_SHA256SUMS.txt')
    report['seconds']['evidence_archive'] = round(time.perf_counter() - tick, 6)
    report['seconds']['invocation_through_evidence_archive'] = round(time.perf_counter() - start, 6)
    machine = archive / (prefix + 'REPORT.json')
    human = archive / (prefix + 'RESULTS.md')
    series.audit.persist_once(machine, report)
    lines = [f'# {archive.name} 五轮验收结果', '',
             f"成功 {report['successful_rounds']}/5，连续通过 {report['consecutive_passes']}/5，退出码 {report['exit_code']}。",
             f"进度停在 {report['stage']}。", '']
    if report.get('reason'):
        lines += [f"现场记录已保留。停止原因 {report['reason']}", '']
    for item in report['rounds']:
        lines += [f"- {item['round']} 事务 {item['local']['tid']}，3,393,986 B，CRC32 6abe20cd，零重发。",
                  f"  预检、烧录和启动 {json.dumps(item['seconds'])}，顺序验收 {json.dumps(item['ordered_seconds'])}。"]
    lines += ['', f"完整计时和状态见 [{machine.name}]({machine.name})。", '']
    create_text(human, '\n'.join(lines))
    manifest(archive, [archive / 'BOARD_TEST.md', archive / 'INPUT_SHA256SUMS.txt',
                       archive / (prefix + 'EVIDENCE_SHA256SUMS.txt'), machine, human], prefix + 'SHA256SUMS.txt')


@contextlib.contextmanager
def bench_lease():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create(None, False, r'Global\P4UMAOneclickBench')
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        require(error != 183, 'one-click bench already leased')
        yield
    finally:
        close(handle)


def live(mode, group, report, start):
    live_archive = registered_group(phase, group)
    root = live_archive / 'tmp'
    require(root.is_dir() and root.resolve() == root, 'group tmp directory required')
    if mode == 'run':
        require(not any(root.iterdir()), 'new group tmp must be empty')
    with bench_lease(), (root / 'series.lease').open('a+b') as lease:
        lease.seek(0)
        msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        intent = root / 'oneclick.once.json'
        resume = mode == 'resume'
        if resume:
            require(intent.is_file() and (live_archive / 'BOARD_TEST.md').is_file(), 'original group run required')
            original = series.load(intent)
            require(original['archive'] == group and original['mode'] == 'run', 'original group intent differs')
            verify_archived_hashes(live_archive)
            require(all(folder.is_dir() and (folder / 'ordered').is_dir() and folder.resolve() == folder and
                        (folder / 'ordered').resolve() == folder / 'ordered' for folder in rounds_at(root)), 'round paths differ')
            require(not (root / 'oneclick-resume.once.json').exists(), 'recovery already attempted')
        else:
            require(not any(path.name != 'series.lease' for path in root.iterdir()) and
                    not any(path.name != 'tmp' and path.name != 'plan.txt' for path in live_archive.iterdir()),
                    'group already contains evidence')
        tick = time.perf_counter()
        expected, _, report['inputs'] = offline_inputs()
        require(report['inputs']['downloader_present'], 'approved adownload executable missing')
        report['seconds']['input_preflight'] = round(time.perf_counter() - tick, 6)
        if resume:
            require(original['inputs']['packages'] == report['inputs']['packages'], 'original package identity differs')
            series.audit.persist_once(root / 'oneclick-resume.once.json', {'archive': group, 'mode': mode})
        else:
            series.audit.persist_once(intent, {'archive': group, 'mode': mode, 'inputs': report['inputs']})
            create_text(live_archive / 'BOARD_TEST.md', operation_sheet(group))
            create_text(live_archive / 'INPUT_SHA256SUMS.txt', ''.join(
                f"{item['sha256']}  {item['path']}\n" for item in report['inputs']['packages']))
            for folder in rounds_at(root):
                (folder / 'ordered').mkdir(parents=True)
                series.audit.persist_once(folder / 'ordered/path-check.json', {'directory_ready': True})
        tag = 'resume-' if resume else ''
        try:
            with contextlib.ExitStack() as stack:
                stream = stack.enter_context((root / (tag + 'progress.jsonl')).open('x', encoding='utf-8'))
                console = stack.enter_context((root / (tag + 'console.log')).open('x', encoding='utf-8'))
                def progress(round_name, stage):
                    event = dict(round=round_name, stage=stage, elapsed_seconds=round(time.perf_counter()-start, 6),
                                 utc=datetime.now(timezone.utc).isoformat())
                    print(json.dumps(event), file=stream, flush=True)
                    print(json.dumps(event), file=sys.__stdout__, flush=True)

                with contextlib.redirect_stdout(ConsoleTee(console, progress, report)):
                    progress('series', 'bench-preflight')
                    adapters = board.adapters(series.UMA)
                    adapters[3].check_idle()
                    require(adapters[3].usb_state(board.UMA_USB) == 'normal', 'expected 503 runtime USB')
                    code = execute_rounds(root, expected, adapters, report, progress, resume=resume)
                    progress('series', 'archive')
        except (OSError, RuntimeError, ValueError, KeyError, AssertionError, KeyboardInterrupt) as exc:
            report['reason'] = str(exc) or type(exc).__name__
            code = 3
        report['exit_code'] = code
        report['decision'] = 'accepted' if code == 0 else 'freeze'
        if code:
            report['consecutive_passes'] = 0
        if code == 0:
            report['stage'] = 'complete'
        archive_result(root, report, mode, start)
        return code


class ConsoleTee:
    ORDERED_STAGES = {'ats-first', 'uma-second', 'fat-and-eject', 'ats-remount', 'local-once', 'post-local'}

    def __init__(self, archive, progress, report):
        self.archive = archive
        self.progress = progress
        self.report = report

    def write(self, text):
        self.archive.write(text)
        if text in self.ORDERED_STAGES:
            self.progress(self.report['stage'], text)
        return sys.__stdout__.write(text)

    def flush(self):
        self.archive.flush()
        sys.__stdout__.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('inspect', 'run', 'resume', 'replay'))
    parser.add_argument('--authorize')
    parser.add_argument('--evidence')
    args = parser.parse_args(argv)
    start = time.perf_counter()
    report = dict(mode=args.mode, stage='input-preflight', rounds=[], successful_rounds=0,
                  consecutive_passes=0, rounds_required=5, seconds={})
    try:
        if args.mode in ('run', 'resume'):
            require(args.authorize and args.evidence is None, 'explicit board group authorization required')
            report['group'] = args.authorize
            code = live(args.mode, args.authorize, report, start)
        else:
            require(args.authorize is None, 'authorization flag applies only to board modes')
            _, uma, report['inputs'] = offline_inputs()
            report['seconds']['input_preflight'] = round(time.perf_counter()-start, 6)
            code = 0
            if args.mode == 'replay':
                group = args.evidence or 'L194'
                group_number(group)
                archive = phase / group if group in ('L192', 'L194') else registered_group(phase, group)
                root = (archive / 'tmp').resolve(strict=True)
                require(root == archive.resolve() / 'tmp', 'replay tmp path mismatch')
                report['group'] = group
                verify_archived_hashes(root.parent)
                code = replay(root, uma, report)
            report['decision'] = 'verified' if code == 0 else 'freeze'
    except (OSError, RuntimeError, ValueError, KeyError, AssertionError, subprocess.SubprocessError) as exc:
        report.update(decision='freeze', reason=str(exc) or type(exc).__name__)
        code = 3
    report['exit_code'] = code
    if code:
        report['consecutive_passes'] = 0
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return code


if __name__ == '__main__':
    sys.exit(main())
