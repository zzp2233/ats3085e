"""Integrate already synchronized, calibrated dual-rail samples. No hardware I/O."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

FIELDS = ['timestamp_us', 'phase', 'ats_V', 'ats_mA', 'uma_V', 'uma_mA']
PHASES = ('idle', 'wake', 'handshake', 'upload')


def integrate(rows, max_gap_us):
    if max_gap_us <= 0:
        raise ValueError('a positive instrument gap limit is required')
    by_phase = {}
    previous = None
    count = 0
    for line, row in enumerate(rows, 2):
        if len(row) != len(FIELDS):
            raise ValueError(f'wrong channel count at line {line}')
        when, phase = int(row[0]), row[1]
        volts_a, ma_a, volts_b, ma_b = map(float, row[2:])
        values = (ma_a, volts_a*ma_a, ma_b, volts_b*ma_b)
        if not phase or min(volts_a, volts_b) <= 0 or not all(map(math.isfinite, values)):
            raise ValueError(f'invalid sample at line {line}')
        if previous is not None:
            start, name, prior = previous
            dt = when - start
            if not 0 < dt <= max_gap_us:
                raise ValueError(f'nonmonotonic or missing samples at line {line}')
            # A boundary sample terminates the old phase and starts the next.
            bucket = by_phase.setdefault(name, {'duration_us':0})
            bucket['duration_us'] += dt
            for channel, offset in [('ats', 0), ('uma', 2)]:
                stats = bucket.setdefault(channel, dict(peak_mA=prior[offset], mC=0., mJ=0.))
                stats['peak_mA'] = max(stats['peak_mA'], prior[offset], values[offset])
                for unit, i in [('mC', offset), ('mJ', offset+1)]:
                    stats[unit] += (prior[i]+values[i])*dt/2e6
        previous = (when, phase, values)
        count += 1
    if not set(PHASES) <= by_phase.keys():
        raise ValueError('missing one or more complete required intervals')
    for bucket in by_phase.values():
        for channel in ('ats','uma'):
            stats = bucket[channel]
            stats['mean_mA'] = stats['mC']*1e6/bucket['duration_us']
    return dict(scope='integrals_only', samples=count, max_gap_us=max_gap_us, phases=by_phase)


def report(path, max_gap_us):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        def lines():
            for raw in f:
                digest.update(raw)
                yield raw.decode('utf-8-sig')
        records = csv.reader(lines())
        if next(records, []) != FIELDS:
            raise ValueError('expected synchronized dual-rail CSV with header '+','.join(FIELDS))
        data = integrate(records, max_gap_us)
    return dict(data, source_sha256=digest.hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--max-gap-us', required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(report(args.csv, args.max_gap_us), indent=2, allow_nan=False))
