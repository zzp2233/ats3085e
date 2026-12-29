"""Recompute L144 from archived captures, UART and independent GET receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/p4_v225'))
from review_scope import ARCHIVE, historical, scope

RECENT = {'L127': 'V2.0.23', 'L128': 'V2.0.23', 'L133': 'V2.0.24'}
SIZE = 3_393_986
GRANT = re.compile(r'V219 READY (grants=.+)')
PROFILE = re.compile(r'V219R TIME (hz=.+)')
STAGED = re.compile(r'V219 overlap staged=(\d+) rc=0')


def input_hashes(*paths):
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def lines(path, port=None):
    for row in path.read_text(encoding='utf-8-sig', errors='replace').splitlines():
        if not row:
            continue
        if port is None:
            stamp, message = row.split(maxsplit=1)
        else:
            columns = row.split('	', 2)
            if len(columns) != 3 or columns[1] != str(port):
                continue
            stamp, _, message = columns
        yield int(stamp), message


def match_after(rows, pattern, after, before):
    selected = [(stamp, match) for stamp, message in rows if after < stamp < before
                and (match := pattern.fullmatch(message))]
    result, = selected
    return result


def fields(match):
    return {key: int(value) for key, value in (field.split('=') for field in match[1].split())}


def verify_server(folder):
    data = json.loads((folder / 'ledger.json').read_text(encoding='utf-8'))
    assert data['method'] == 'GET' and data['state'] == 'SYNC_SUCCESS'
    assert data['uploaded'] == data['continuous'] == SIZE and not data['absent']
    events = list(lines(folder / 'events.tsv', 4))
    for stage in ('PUT', 'COMPLETE'):
        assert sum(msg.startswith(f'P4 STAGE {stage} code=200 ') for _, msg in events) == 1
    return events


def aggregate(folder, events, recent):
    body1_ns, = [at for at, msg in events if re.fullmatch(r'V218 B BODY1 t=\d+', msg)]
    release_ns, = [at for at, msg in events if msg == 'P4 STAGE PUT_RELEASE code=0 value=1']
    assert body1_ns < release_ns
    if recent:
        path = folder / 'tmp/upload-uart.tsv'
        ats, uma = list(lines(path, 4)), list(lines(path, 6))
    else:
        path = folder / 'performance.tsv'
        ats = uma = list(lines(path))
    staged_at, staged = match_after(ats, STAGED, body1_ns, release_ns)
    profile_at, profile = match_after(uma, PROFILE, staged_at, release_ns)
    ready_at, ready = match_after(ats, GRANT, profile_at, release_ns)
    totals = fields(profile)
    unit_ms = 1000 * (1 << totals['shift']) / totals['hz']
    phases = {key: totals[key] * unit_ms for key in ('unpack','valid','copy','send','recv','reply','pub')}
    return dict(presealed=int(staged[1]), ready=fields(ready), uma=totals, uma_phases_ms=phases,
                uart_after_body1_ms={name: (stamp-body1_ns)/1e6 for name,stamp in
                                     [('staged',staged_at),('uma',profile_at),('ats',ready_at)]},
                inputs_sha256=input_hashes(path, folder/'events.tsv', folder/'ledger.json'))


def budgets(reference):
    clock_us = 12 * 4096 / 8
    typical = reference['timing_us']['period']['median']
    data_wire_us = 4608 * 8
    return {str(target): dict(batch_us=data_wire_us / target,
                              extra_over_8mhz_clock_us=data_wire_us / target - clock_us,
                              reduction_from_l140_us=typical - data_wire_us / target,
                              projected_cycle_at_12_8_mhz_us=typical-clock_us+12*4096/12.8,
                              needed_mhz_if_l140_nonclock_fixed=(12*4096/(data_wire_us/target-(typical-clock_us))
                                                                if data_wire_us/target > typical-clock_us else None))
            for target in (5, 6, 8)}


def frequency_projection(capture, target_mbps=5):
    timing = capture['timing_us']
    nominal_8mhz_clock_us = 12 * 4096 / 8
    extra_us = timing['period']['median'] - nominal_8mhz_clock_us
    remaining = 4608 * 8 / target_mbps - extra_us
    return dict(extra_us=extra_us, at_12_8mhz_us=extra_us+12*4096/12.8,
                required_mhz=12*4096/remaining if remaining > 0 else None)


def review():
    rows = {}
    older = ARCHIVE / 'V2.0.18'
    for window in historical():
        trial = window['trial']
        folder = older / trial
        events = verify_server(folder)
        rows[trial] = dict(windows_ms=window, receipt='SYNC_SUCCESS', evidence=input_hashes(folder/'ledger.json', folder/'events.tsv'))
        if window['route'] == 'B':
            rows[trial]['aggregate'] = aggregate(folder, events, False)
            rows[trial]['scope'] = scope(ROOT / '.local/spi_scope' / trial / 'body')
        else:
            rows[trial]['scope'] = None
    for trial, stage in RECENT.items():
        folder = ARCHIVE / stage / trial
        events = verify_server(folder)
        window_file = folder / 'windows.json'
        windows = json.loads(window_file.read_text(encoding='utf-8'))
        source_at = next(at for at, msg in events if msg.startswith('P4 STAGE SOURCE code=0 '))
        init_at = next(at for at, msg in events if msg.startswith('P4 STAGE INIT code=200 '))
        assert abs((init_at-source_at)/1e6-windows['host_ms']['first_init']) < 0.001
        rows[trial] = dict(windows_ms=windows, receipt='SYNC_SUCCESS',
                           aggregate=aggregate(folder, events, True),
                           scope=scope(folder / 'tmp/query-scope', rates_mhz=(2.3,4,8) if trial=='L128' else (4,8),
                                       require_cycles=trial != 'L128'))
    fixture = ARCHIVE / 'V2.0.25/L140'
    capture = scope(fixture / 'tmp/scope')
    uart = fixture / 'tmp/full-uart.tsv'
    fixture_rows = list(lines(uart, 4))
    _, ready = match_after(fixture_rows, GRANT, -1, sys.maxsize)
    ats_result = re.compile(r'V219R ATS run=([0-9a-f]+) seq=\d+ bytes=3393986 crc=4d12f801 ms=(\d+) rc=0 end=0')
    _, fixture_done = match_after(fixture_rows, ats_result, -1, sys.maxsize)
    assert sum(msg == f'V219R UMA run={fixture_done[1]} bytes={SIZE} crc=4d12f801 PASS'
               for _, msg in lines(uart, 6)) == 1
    reference = dict(scope=capture, ready=fields(ready), run_ms=int(fixture_done[2]), inputs_sha256=input_hashes(uart))
    projections = {trial: frequency_projection(row['scope']) for trial, row in rows.items()
                   if row['scope'] and row['scope']['cycles']}
    projections['L140'] = frequency_projection(capture)
    return dict(trials=rows, l140_off=reference, budget=budgets(capture),
                fixed_nonclock_projection_5mbps=projections)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    result = review()
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
    for name, row in (*result['trials'].items(), ('L140',result['l140_off'])):
        cap = row['scope']
        if cap and cap['cycles']:
            print(name, cap['cycles'], cap['frames'],
                  {key: round(value['median'], 3) for key, value in cap['timing_us'].items()})
        else:
            print(name, 'no DATA cycles', cap['frames'] if cap else 'no raw scope')
    print('PASS', len(result['trials']), 'GET receipts and L140 raw comparison')


if __name__ == '__main__':
    main()
