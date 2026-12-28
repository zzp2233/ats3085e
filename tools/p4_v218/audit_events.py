"""Recompute a registered prefix from redacted events and immutable per-run samples."""
import argparse
import csv
import re
from pathlib import Path
from statistics import median

from capture import Line, clock_check, markers
from review import FIELDS, TIMES, measure, require


def audit(path, row):
    lines=[]
    for text in path.read_text(encoding='ascii').splitlines():
        if not re.match(r'^\d+\t',text):
            continue
        ns,port,content=text.split('\t',2)
        lines.append(Line(int(port),int(ns),content.encode('ascii')))
    # Importing live.py would bind this offline verifier to two local SDK trees.
    ats=[e.data.decode('ascii') for e in lines if e.port==4]
    expected=[
        'P4 FILE begin id='+row['test_id']+r' bytes=3393986 part_size=\d+',
        'P4 V217 PUT route='+('LEGACY' if row['route']=='A' else 'ATS_TLS'),
        r'P4 STAGE INIT code=2\d\d value=\d+',
        'P4 FILE PROGRESS uploaded=0 contiguous=0 total=3393986 pending=1 done=0',
        'P4 STAGE PART_RANGE code=0 value=3393986',
        'P4 STAGE PUT code='+row['http']+' value=0',
        r'P4 STAGE INIT code=2\d\d value=\d+',
        'P4 FILE PROGRESS uploaded=3393986 contiguous=3393986 total=3393986 pending=0 done=0',
        r'P4 STAGE COMPLETE code=2\d\d value=\d+',
        'P4 STAGE SYNC_SUCCESS code=0 value=3393986',
        'P4 FILE result id='+row['test_id']+' bytes=3393986 ret=0 PASS']
    business=[s for s in ats if re.match(r'P4 (?:FILE (?:begin|result|PROGRESS)|V217 PUT route|'
                                          r'STAGE (?:INIT|PART_RANGE|PUT|COMPLETE|SYNC_SUCCESS) )',s)]
    require(len(expected)==len(business) and all(re.fullmatch(p,s) for p,s in zip(expected,business)),
            'ordered business evidence')
    require(not any('RETRY_INIT' in s or 'PUT_RECONCILE' in s for s in ats),'retry')
    if row['route']=='B':
        require(ats.count('P4 STAGE PUT_HTTP code='+row['http']+' value=3393986')==1,'B final byte count')
    stamps,jitter=clock_check(markers(lines,row['route']))
    require(stamps==[int(row[k]) for k in TIMES] and jitter<=50,'intervals or clock error')
    return jitter


def check_gate(folder, row):
    gates = [path for path in folder.glob(folder.name + '_*_gate.log') if 'registered, attached;' in path.read_text()]
    require(len(gates) == 1, 'missing or ambiguous completed gate')
    data = gates[0].read_text()
    for value in ('1.00_2612282236', 'NOR 32/32', 'COM6 R10, DMA READY, BOOT SYNC',
                  'same BOOT/PAIR tid=', 'pairs=360 blocks=7793', 'CRC32=6abe20cd resent=0 PASS',
                  'lower_dBm=' + row['rsrp_dbm']):
        require(value in data, 'offline gate: ' + value)
    host = re.search(r'COM4 twelve live calibration markers max interval discrepancy ([\d.]+) ms', data)
    modem = re.search(r'COM6 offline QUIET intervals=(\d+) .*? max=([\d.]+)', data)
    require(host and modem and int(modem[1]) >= 70 and max(float(host[1]), float(modem[2])) <= 50,
            'UART calibration')


def initial_failure_code(text, alias, route):
    """Only a complete, ordered failure before the first PUT permits advancing."""
    evidence = re.findall(r'^\d+\t([46])\t((?:P4 |V218 ).*)$', text, re.M)
    if len(evidence) != 7 or any(port != '4' for port, _ in evidence):
        return None
    start, begin, selected, source, init, result, end = [entry for _, entry in evidence]
    code = re.fullmatch(r'P4 STAGE INIT code=(-\d+) value=0', init)
    if (route in ('A', 'B') and re.fullmatch(r'V218 H START t=\d+', start) and
            re.fullmatch('P4 FILE begin id=' + re.escape(alias) + r' bytes=3393986 part_size=\d+', begin) and
            selected == 'P4 V217 PUT route=' + ('LEGACY' if route == 'A' else 'ATS_TLS') and
            source == 'P4 STAGE SOURCE code=0 value=3393986' and code and
            result == f'P4 FILE result id={alias} bytes=3393986 ret={code[1]} FAIL' and
            re.fullmatch(r'V218 H END t=\d+', end)):
        return code[1]
    return None


def failure(folder, row):
    text = (folder/'events.tsv').read_text(encoding='ascii')
    business = re.findall(r'^\d+\t4\t(P4 .+)$', text, re.M)
    alias = row['test_id']
    route = 'LEGACY' if row['route'] == 'A' else 'ATS_TLS'
    require(len(business) >= 3 and re.fullmatch('P4 FILE begin id=' + re.escape(alias) +
            r' bytes=3393986 part_size=\d+', business[0]), 'failure identity')
    require(business[1:3] == ['P4 V217 PUT route=' + route, 'P4 STAGE SOURCE code=0 value=3393986'],
            'route or source')
    starts = re.findall(r'^(\d+)\t4\tV218 H START t=\d+$', text, re.M)
    ends = re.findall(r'^(\d+)\t4\tV218 H END t=\d+$', text, re.M)
    require(row['result'] == 'FAIL' and len(starts) == 1 and row['start_ms'] == '0', 'failure START')
    require(not re.search(r'\tV218 (?:[AB] |H CONFIRM)', text), 'additional transfer evidence')
    require(all(row[key] == 'NA' for key in TIMES[1:-1]) and row['account'] == 'UNKNOWN' and
            all(row[key] == 'NA' for key in ('http', 'uploaded_B', 'contiguous_B', 'pending')),
            'unexpected transfer fields')
    if not ends:
        require(len(business) == 3 and row['end_ms'] == row['body_B'] == 'NA' and
                row['reason'] in ('EVIDENCE', 'OBSERVATION_TIMEOUT') and
                'EVIDENCE_FAILURE missing, reordered or duplicate marker' in text,
                'inspect incomplete business evidence')
        row['reason'] = 'OBSERVATION_TIMEOUT'
        print(alias, 'no observed END; PUT and accounting unknown')
        return
    require(len(ends) == 1 and (int(ends[0]) - int(starts[0])) // 1000000 == int(row['end_ms']),
            'failure END')
    code = initial_failure_code(text, alias, row['route'])
    require(code, 'initial INIT failure evidence')
    require(row['body_B'] in ('NA', '0') and row['reason'] in ('EVIDENCE', 'INITIAL_INIT_FAILED'),
            'initial INIT failure sample')
    row.update(body_B='0', reason='INITIAL_INIT_FAILED')
    print(alias, 'initial INIT', code, 'zero PUT; elapsed ms', row['end_ms'])


def main(archive, through, output):
    rows = []
    with (archive/'registration.csv').open(encoding='ascii', newline='') as stream:
        plan = list(csv.DictReader(stream))
    require(len(plan) == 8 and ''.join(item['route'] for item in plan) == 'ABBABAAB', 'plan')
    for i, item in enumerate(plan, 32):
        folder = archive/f'L{i}'
        require((item['round'], item['seq'], item['test_id']) ==
                (folder.name, str(i-31), 'V218-' + folder.name), 'registered identity')
        if i > through:
            require(not any((folder/name).exists() for name in ('events.tsv', 'sample.csv')),
                    'additional attempt outside selected prefix')
            continue
        with (folder/'sample.csv').open(encoding='ascii', newline='') as stream:
            sample = csv.DictReader(stream)
            require(sample.fieldnames == FIELDS, 'columns')
            row, = sample
        require(all(row[key] == item[key] for key in ('seq', 'test_id', 'route')) and
                row['source'] == 'LIVE', 'sample identity')
        check_gate(folder, row)
        if row['result'] == 'OK':
            jitter = audit(folder/'events.tsv', row)
            print(row['test_id'], row['route'], 'single PUT', row['http'],
                  'complete, sync, clock residual ms', round(jitter, 2))
        else:
            failure(folder, row)
        measure(row)
        rows.append(row)
    if output:
        with output.open('x', encoding='ascii', newline='') as stream:
            writer = csv.DictWriter(stream, FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    print('observed', len(rows), '/ 8; successful', sum(row['result'] == 'OK' for row in rows),
          'open delivery', sum(row['reason'] == 'OBSERVATION_TIMEOUT' for row in rows))
    if through < 39:
        print('no observations for', ', '.join('L%d' % i for i in range(through + 1, 40)))
    print('Descriptive only: observed complete transactions, registered adjacent pairs only.')
    for route in 'AB':
        successful = [measure(row) for row in rows if row['route'] == route and row['result'] == 'OK']
        for key in ('body_ms', 'total_ms', 'body_Mbps', 'total_Mbps'):
            values = [sample[key] for sample in successful]
            if values:
                precision = '.6f' if key.endswith('Mbps') else '.1f'
                print(route, key, 'n', len(values), 'min/median/max',
                      *(format(v, precision) for v in (min(values), median(values), max(values))))
    for index in range(0, len(rows) - 1, 2):
        pair = rows[index:index + 2]
        names = '/'.join(row['test_id'] for row in pair)
        if any(row['result'] != 'OK' for row in pair):
            print(names, 'no complete pair')
            continue
        arms = {row['route']: measure(row) for row in pair}
        differences = []
        for key in ('body_ms', 'total_ms', 'body_Mbps', 'total_Mbps'):
            delta = arms['A'][key] - arms['B'][key]
            differences.append(f'{key}={delta:.6f}' if key.endswith('Mbps') else f'{key}={delta}')
        print(names, 'A minus B', *differences)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('archive',type=Path)
    cli.add_argument('--through', type=int, choices=range(32, 40), default=39)
    cli.add_argument('--output', type=Path, help='write verified rows into a new CSV')
    args = cli.parse_args()
    main(args.archive, args.through, args.output)
