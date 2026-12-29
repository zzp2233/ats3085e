"""Recompute V2.0.25 batch timing from archived CS/SCK/READY captures."""
import argparse
from bisect import bisect_left
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean, median, quantiles
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v220'))
from spi_scope import cs_edges, span

ARCHIVE = ROOT/'artifacts/board_test/V2/P4_V2_0'


def stats(values):
    return dict(min=min(values), mean=mean(values), median=median(values),
                p95=quantiles(values, n=20, method='inclusive')[18], max=max(values))


def scope(folder, *, rates_mhz=(4, 8), require_cycles=True):
    meta, = folder.rglob('capture.json')
    cfg = json.loads(meta.read_text(encoding='utf-8-sig'))
    if cfg['status'] != 'complete' or cfg.get('actualStopMode') != 'natural':
        raise ValueError(f'incomplete capture {meta}')
    rate = cfg['frequencyHz']
    files = {i: meta.parent/f'channel_{i}.bin' for i in (2, 3, 5)}
    channels = {row['channel']: row for row in cfg['bin']}
    lengths = {channels[i]['validBits'] for i in files}
    n, = lengths
    for i, path in files.items():
        if path.stat().st_size != channels[i]['bytes'] or path.stat().st_size != (n+7)//8:
            raise ValueError(f'invalid channel length {path}')
    ready = [at for at, _ in cs_edges(files[5], n)]
    groups, frames = [], []
    start = None
    for at, level in cs_edges(files[2], n):
        if not level:
            start = at
            continue
        if start is None:
            continue
        if at-start > rate//100:
            raise ValueError(f'CS low too long at {at}')
        bits = span(files[3], start-1, at)
        rises = (bits >> 1) & ~bits
        falls = bits & ~(bits >> 1) & ((1 << (at-start))-1)
        if bin(rises).count('1') != 4096 or bin(falls).count('1') != 4096:
            raise ValueError(f'invalid 512-byte window at {at}')
        hz = rate*4095/(rises.bit_length()-(rises & -rises).bit_length())
        mhz = min(rates_mhz, key=lambda rate: abs(hz-rate*1e6))
        if abs(hz-mhz*1e6) > 20000:
            raise ValueError(f'unexpected clock {hz:g} Hz at {at}')
        frame = (start, at, mhz)
        if not frames or bisect_left(ready, start) != bisect_left(ready, frames[-1][1]):
            groups.append([])
        groups[-1].append(frame)
        frames.append(frame)
        start = None

    def geometry(group):
        rates = {frame[2] for frame in group}
        return (next(iter(rates)) if len(rates) == 1 else 0, len(group))

    rows = []
    for i in range(1, len(groups)-4):
        cycle = groups[i:i+4]
        if list(map(geometry, cycle)) != [(8, 10), (8, 1), (8, 1), (8, 10)]:
            continue
        flat = sum(cycle[:3], [])
        before, after = [], []
        for left, right in zip(cycle, cycle[1:]):
            end, begin = left[-1][1], right[0][0]
            transitions = ready[bisect_left(ready, end):bisect_left(ready, begin)]
            if len(transitions) != 1:
                break
            before.append(transitions[0]-end)
            after.append(begin-transitions[0])
        if len(before) != 3:
            continue
        period = cycle[-1][0][0]-flat[0][0]
        cs_low = sum(end-begin for begin, end, _ in flat)
        data_gaps = sum(r[0]-l[1] for l, r in zip(cycle[0], cycle[0][1:]))
        if period != cs_low + data_gaps + sum(before) + sum(after):
            raise ValueError('cycle interval does not reconcile')
        values = dict(period=period, cs_low=cs_low, intra_data=data_gaps,
                      data_to_ready=before[0], ack1_to_ready=before[1], ack2_to_ready=before[2],
                      ready_to_ack1=after[0], ready_to_ack2=after[1], ready_to_data=after[2])
        rows.append(dict(start_us=flat[0][0]*1e6/rate,
                         **{key: value*1e6/rate for key, value in values.items()}))
    if require_cycles and len(rows) < 2:
        raise ValueError(f'insufficient full 8 MHz DATA/ACK cycles in {meta}')
    return dict(meta=str(meta.relative_to(ROOT)) if meta.is_relative_to(ROOT) else str(meta),
                inputs_sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (meta, *files.values())},
                samples=n, frequency_hz=rate, frames=dict(Counter(str(f[2]) for f in frames)),
                grants=dict(Counter(f'{mhz}MHz_{count}' for mhz, count in map(geometry, groups))),
                cycles=len(rows), timing_us={key: stats([row[key] for row in rows])
                                              for key in rows[0] if key != 'start_us'} if rows else {}, rows=rows)


def historical():
    phase = ARCHIVE/'V2.0.18'
    rows = []
    with (phase/'live-L91.csv').open(newline='', encoding='utf-8-sig') as stream:
        for offset, row in enumerate(csv.DictReader(stream)):
            trial = f'L{91+offset}'
            events = [line.split('	', 2) for line in (phase/trial/'events.tsv').read_text().splitlines()
                      if line.count('	') >= 2]
            source, = [int(at) for at, _, msg in events if msg.startswith('P4 STAGE SOURCE code=0')]
            init = next(int(at) for at, _, msg in events if msg.startswith('P4 STAGE INIT code=200'))
            rows.append(dict(trial=trial, route=row['route'],
                             initial_ms=(init-source)/1e6,
                             body_ms=int(row['body1_ms'])-int(row['body0_ms']),
                             total_ms=int(row['end_ms'])-int(row['start_ms'])))
    if len(rows) != 8:
        raise ValueError('expected all eight historical trials')
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path, nargs='?')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.capture:
        result = scope(args.capture.resolve())
    else:
        names = {f'L{num}': ROOT/f'.local/spi_scope/L{num}/body' for num in (92, 93, 95, 98)}
        names.update({trial: ARCHIVE/stage/trial/'tmp/query-scope'
                      for stage, trial in (('V2.0.23', 'L127'), ('V2.0.24', 'L133'))})
        result = dict(windows=historical(),
                      recent_windows={trial: json.loads((ARCHIVE/stage/trial/'windows.json').read_text())
                                      for stage, trial in (('V2.0.23', 'L127'), ('V2.0.24', 'L133'))},
                      captures={trial: scope(folder) for trial, folder in names.items()})
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)


if __name__ == '__main__':
    main()
