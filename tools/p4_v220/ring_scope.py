"""Offline DL16 D2/D3/D5 decoder for V219 memory219. No device or UART access."""
from argparse import ArgumentParser
from bisect import bisect_left
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median, quantiles

from spi_scope import cs_edges, span

MODES = {'1':1, '2':2, '16':16, 'full':708}


def pattern(mode, boot, compact=False):
    # frame.c: pair217 for OPEN and its IDLE drain, one initial ARM pair,
    # then ten DATA and four independently authorized chunks at 8 MHz.
    groups = []
    if boot:
        groups.extend((name,0,4,1) for name in ('BOOT','BOOT_QUERY_1','BOOT_QUERY_2'))
    groups.extend((name,0,4,2) for name in ('OPEN','OPEN_DRAIN','ARM'))
    batches = ({'1':2, '2':3, '16':17, 'full':732} if compact else MODES)[mode]
    for batch in range(1,batches+1):
        groups.append(('DATA',batch,8,10))
        groups.extend(('FETCH'+str(i),batch,8,1) for i in range(1 if compact else 3))
        groups.append(('END' if batch == batches else 'NEXT',batch,8,1))
    groups.extend((name,0,4,2) for name in ('CLOSE','CLOSE_DRAIN'))
    return [(name,batch,mhz,grant,slot) for grant,(name,batch,mhz,count) in enumerate(groups,1)
            for slot in range(1,count+1)]


def stats(values):
    return dict(count=len(values),min=round(min(values),3),mean=round(mean(values),3),
                median=round(median(values),3),max=round(max(values),3))


def channels(meta):
    cfg = json.loads(meta.read_text(encoding='utf-8-sig'))
    rate = int(cfg['frequencyHz'])
    if rate < 20000000 or cfg.get('format','bin') != 'bin':
        raise ValueError('need bit-packed binary at >=20 MS/s')
    records = {row['channel']:row for row in cfg['bin']}
    if set(records) != {2,3,5} or len(cfg['bin']) != 3:
        raise ValueError('expected only D2 CS, D3 SCLK and D5 READY')
    issues = []
    if cfg.get('status') != 'complete' or cfg.get('actualStopMode','natural') != 'natural':
        issues.append('capture_interrupted')
    files, bits, proofs = {}, {}, {}
    for c in (2,3,5):
        candidates = [p for p in (meta.parent/f'channel_{c}.bin',meta.parent/f'channel_{c}.bin.partial')
                      if p.is_file()]
        if len(candidates) != 1:
            raise ValueError(f'expected exactly one binary file for D{c}')
        p = files[c] = candidates[0]
        length = p.stat().st_size
        valid = int(records[c]['validBits'])
        if valid <= 0 or length == 0:
            raise ValueError(f'no valid bits on D{c}')
        if p.suffix == '.partial' or length != records[c]['bytes'] or length != (valid+7)//8:
            issues.append(f'D{c}_partial')
        bits[c] = min(length*8,valid)
        digest = sha256()
        with p.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1048576),b''):
                digest.update(chunk)
        proofs[str(c)] = dict(file=p.name,valid_bits=bits[c],sha256=digest.hexdigest())
    if len(set(bits.values())) != 1:
        issues.append('unequal_lengths')
    return cfg,rate,files,min(bits.values()),proofs,issues


def clocks(file, start, stop, rate):
    # Include the sample preceding CS, count only edges inside [start, stop).
    width = stop-start
    bits = span(file,start-1,stop)
    rise = (bits >> 1) & ~bits
    fall = bits & ~(bits >> 1) & ((1 << width)-1)
    count = bin(rise).count('1')
    first = (rise & -rise).bit_length()-1
    last = rise.bit_length()-1
    hz = round(rate*(count-1)/(last-first)) if count > 1 else 0
    return dict(rising=count,falling=bin(fall).count('1'),hz=hz,
                first_rise=start+first if count else None,last_rise=start+last if count else None)


def analyze(directory, mode=None, boot=None, *, compact=False):
    directory = Path(directory)
    if directory.is_file():
        meta = directory
    else:
        matches = list(directory.rglob('capture.json'))
        if len(matches) != 1:
            raise ValueError('specify a directory with exactly one capture.json')
        meta = matches[0]
    if mode is None:
        mode = next((p.name for p in meta.parents if p.name in MODES),None)
    if mode not in MODES:
        raise ValueError('specify --mode 1, 2, 16 or full')
    if boot is None:
        boot = mode == '1'
    expected = pattern(mode,boot,compact)
    cfg,rate,files,n,proofs,issues = channels(meta)
    def us(t):
        return round(1000000*t/rate,3)
    ready = [t for t,_ in cs_edges(files[5],n)]
    initial = span(files[5],0,1)
    def level(t):
        return initial ^ (bisect_left(ready,t+1) & 1)
    rows, errors, gaps = [], [], defaultdict(list)
    start = None
    clipped = span(files[2],0,1) == 0
    if clipped:
        issues.append('CS_already_low_at_capture_start')
    for t,high in cs_edges(files[2],n):
        if not high:
            start = t
            continue
        if start is None:
            continue
        i = len(rows)
        if i < len(expected):
            phase,batch,mhz,grant,slot = expected[i]
        else:
            phase,batch,mhz,grant,slot = 'EXTRA',None,0,None,None
        prev = rows[-1] if i else None
        gap_start = prev['cs_high'] if prev else 0
        edges = ready[bisect_left(ready,gap_start):bisect_left(ready,start)]
        active = ready[bisect_left(ready,start):bisect_left(ready,t)]
        row = dict(window=i+1,phase=phase,batch=batch,grant=grant,slot=slot,
                   cs_low=start,cs_high=t,cs_low_us=us(t-start),expected_hz=mhz*1000000,
                   gap_us=us(start-gap_start) if prev else None,ready=level(start),
                   ready_edges_before=len(edges),ready_edges_during=len(active),
                   ready_edge=edges[-1] if edges else None,
                   ready_to_cs_us=us(start-edges[-1]) if edges else None,
                   cs_to_ready_us=us(edges[0]-gap_start) if prev and edges else None)
        if t-start > rate//50:
            row.update(rising=None,falling=None,hz=None)
        else:
            row.update(clocks(files[3],start,t,rate))
        faults = []
        if phase == 'EXTRA':
            faults.append('unexpected_window')
        if row['rising'] != 4096 or row['falling'] != 4096:
            faults.append('clock_edges')
        if mhz and (not row['hz'] or abs(row['hz']-row['expected_hz']) > 20000):
            faults.append('clock_rate')
        if active:
            faults.append('ready_during_cs')
        if not prev and boot and row['ready'] != 1:
            faults.append('boot_ready_not_high')
        if prev and grant is not None:
            if len(edges) != int(slot == 1):
                faults.append('ready_missing' if not edges else 'ready_unexpected')
            if row['ready'] != (prev['ready'] ^ int(slot == 1)):
                faults.append('ready_level')
            key = prev['phase']+'->'+phase
            if not faults:
                gaps[key].append(row)
        row['faults'] = faults
        if faults:
            errors.append(dict(window=i+1,phase=phase,batch=batch,at_sample=start,reasons=faults))
        rows.append(row)
        start = None
    if start is not None:
        issues.append('unfinished_cs')
    if len(rows) < len(expected):
        phase,batch,_,grant,slot = expected[len(rows)]
        errors.append(dict(window=len(rows)+1,phase=phase,batch=batch,grant=grant,slot=slot,
                           at_sample=start,reasons=['truncated_window' if start else 'sequence_stopped']))
    gap_summary = {}
    for label,group in gaps.items():
        gap_summary[label] = {}
        for key in ('gap_us','cs_to_ready_us','ready_to_cs_us'):
            samples = [r[key] for r in group if r[key] is not None]
            if samples:
                gap_summary[label][key] = stats(samples)
    tail = rows[-1]['cs_high'] if rows else 0
    trailing = ready[bisect_left(ready,tail):]
    result = dict(mode=mode,boot=boot,capture_id=cfg.get('captureId'),sample_hz=rate,
                samples=n,duration_us=us(n),files=proofs,capture_issues=issues,
                capture_complete=not issues,windows=len(rows),expected_windows=len(expected),
                expected_grants=expected[-1][3],observed_grant_starts=sum(r['slot']==1 for r in rows),
                windows_by_rate=dict(Counter(str(r['expected_hz']) for r in rows)),
                ready_transitions=len(ready),ready_after_last=len(trailing),
                last_cs_to_ready_us=us(trailing[0]-tail) if trailing else None,
                open_cs_sample=start,tail_us=us(n-tail),first_error=errors[0] if errors else None,
                errors=errors,gaps=gap_summary,frames=rows,passed=not issues and not errors)
    if compact and result['passed']:
        starts = [r['cs_low'] for r in rows if r['phase'] == 'DATA' and r['slot'] == 1]
        periods = [us(b-a) for a, b in zip(starts, starts[1:])]
        result['batch_period_us'] = dict(**stats(periods),
            p95=round(quantiles(periods, n=20, method='inclusive')[18], 3) if len(periods) > 1 else periods[0])
    return result


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('directory',type=Path)
    cli.add_argument('--output',type=Path)
    cli.add_argument('--mode',choices=tuple(MODES))
    cli.add_argument('--boot',choices=('yes','no'))
    cli.add_argument('--compact', action='store_true')
    args = cli.parse_args()
    result = analyze(args.directory,args.mode,None if args.boot is None else args.boot=='yes', compact=args.compact)
    if args.output:
        data = json.dumps(result,indent=2)+'\n'
        if args.output.exists():
            if json.loads(args.output.read_text('utf8')) != result:
                raise ValueError('existing report differs')
        else:
            with args.output.open('x',encoding='utf8') as f:
                f.write(data)
        print(json.dumps({k:v for k,v in result.items() if k not in ('files','gaps','errors','frames')}))
    else:
        print(json.dumps(result))
    return 0 if result['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
