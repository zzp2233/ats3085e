"""Offline review of saved UART and instrument files. Never opens a port."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

LOGS = Path('C:/Users/PC/Documents/log/20261226')
RECORDS = {
    'L45':'COM4_2026_12_29.11.20.15.561.txt',
    'L46':'COM4_2026_12_29.11.39.20.680.txt',
    'L47':'COM4_2026_12_29.12.01.24.314.txt',
}
WARNINGS = {
    'display_engine':'dev de_acts not found',
    'key_adc':'adckey devices open failed',
    'audio':'stream_type [4] initialize failed (ret=-12)',
    'sd_ota':'failed to init sdcard ota',
    'alarm':'failed to get config ALARM_INFO',
}


def scan_log(path):
    raw = path.read_bytes()
    stack = {}
    warnings = {}
    results = []
    for lineno, line in enumerate(raw.decode('utf-8', 'replace').split('\n'), 1):
        match = re.search(r'P4 STACK (\w+) unused=(\d+)', line)
        if match:
            stack.setdefault(match[1], []).append([lineno, int(match[2])])
        for name, text in WARNINGS.items():
            if text in line:
                warnings.setdefault(name, []).append(lineno)
        result = re.search(r'P4 FILE result id=\d+ bytes=\d+ ret=(-?\d+) (PASS|FAIL)', line)
        if result:
            results.append([lineno, int(result[1]), result[2]])
    if not stack or not results:
        raise ValueError(f'incomplete log {path.name}')
    return dict(file=path.name, sha256=hashlib.sha256(raw).hexdigest(), shell_bytes=stack,
                minimum=min(n for values in stack.values() for _, n in values),
                warnings=warnings, results=results)


def historical_current(path):
    """Inspect the lone export's timebase and channel coverage before using it."""
    with path.open(encoding='utf-8-sig', newline='') as f:
        rows = csv.DictReader(f)
        first = next(rows)
        previous = int(first['timestamp_us'])
        count, longest, gaps = 1, 0, 0
        start = previous
        end = first
        for end in rows:
            t = int(end['timestamp_us'])
            if t <= previous:
                raise ValueError('non-increasing instrument clock')
            longest = max(longest, t-previous)
            gaps += t-previous > 2000
            previous = t
            count += 1
    return dict(file=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                columns=list(first), start=first['clock_time'], end=end['clock_time'],
                samples=count, duration_us=previous-start, longest_interval_us=longest,
                intervals_over_2ms=gaps, status='EXCLUDED',
                reason='2026-12-27, single unnamed current rail, no simultaneous voltage or test association')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs', type=Path, default=LOGS)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = dict(scope='historical_only', dual_rail_power='NOT_RUN', concurrent_endurance='NOT_RUN',
                  samples={k:scan_log(args.logs / name) for k, name in RECORDS.items()})
    if (args.logs/'current_export.csv').exists():
        report['excluded_export'] = historical_current(args.logs/'current_export.csv')
    with args.output.open('x', encoding='utf-8') as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report))
