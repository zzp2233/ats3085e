"""Read a mid-stream continuous-ring DL16 capture without assuming the first frame."""
from argparse import ArgumentParser
from bisect import bisect_left
from collections import Counter
import json
from pathlib import Path

from ring_scope import stats
from spi_scope import cs_edges,span


def analyze(folder, compact=False):
    meta, = folder.rglob('capture.json')
    cfg = json.loads(meta.read_text(encoding='utf-8-sig'))
    if cfg['status']!='complete' or cfg.get('actualStopMode','natural')!='natural':
        raise ValueError('incomplete capture')
    rate = cfg['frequencyHz']
    data = {r['channel']:r for r in cfg['bin']}
    n = min(data[i]['validBits'] for i in (2,3,5))
    def file(i):
        p = meta.parent / f'channel_{i}.bin'
        if p.stat().st_size!=data[i]['bytes'] or p.stat().st_size!=(data[i]['validBits']+7)//8:
            raise ValueError('invalid channel length')
        return p
    edges = [i for i,_ in cs_edges(file(5),n)]
    clocks = file(3)
    start = None
    frames = []
    for at,level in cs_edges(file(2),n):
        if not level:
            start = at
        elif start and at-start<=rate//100:
            bits = span(clocks,start-1,at)
            up = (bits>>1)&~bits
            down = bits&~(bits>>1)&((1<<(at-start))-1)
            if bin(up).count('1')!=4096 or bin(down).count('1')!=4096:
                raise ValueError(f'edge count at {at}')
            hz = rate*4095/(up.bit_length()-(up&-up).bit_length())
            mhz = round(hz/1e6)
            if mhz not in (4,8) or abs(hz-mhz*1e6)>20000:
                raise ValueError(f'clock rate at {at}')
            frames.append((start,at,mhz))
            start = None
        elif start:
            raise ValueError('CS timeout')
    groups = []
    for a,b,mhz in frames:
        if groups:
            last = groups[-1][-1][1]
            transitions = edges[bisect_left(edges,last):bisect_left(edges,a)]
            if len(transitions)>1:
                raise ValueError('ambiguous READY')
            if transitions:
                groups.append([])
        else:
            groups.append([])
        groups[-1].append((a,b,mhz))
    # Drop both edge groups. Bound each sample by two full DATA grants.
    core = groups[1:-1]
    counts = Counter((g[0][2],len(g)) for g in core)
    if set(counts)-{(4,2),(8,1),(8,10)} or any(len({x[2] for x in g})!=1 for g in core):
        raise ValueError('unexpected grant geometry')
    def cycles(singles):
        gaps = [[] for _ in range(singles+1)]
        starts = [[] for _ in gaps]
        times = []
        for j in range(len(core)-singles-1):
            segment = core[j:j+singles+2]
            if [len(g) for g in segment]!=[10]+[1]*singles+[10]:
                continue
            times.append((segment[-1][0][0]-segment[0][0][0])*1e6/rate)
            for i,g in enumerate(segment[:-1]):
                end = g[-1][1]
                ready = edges[bisect_left(edges,end)]
                gaps[i].append((ready-end)*1e6/rate)
                starts[i].append((segment[i+1][0][0]-ready)*1e6/rate)
        result = dict(cycles=len(times),cs_to_ready_us=[stats(g) for g in gaps if g])
        if compact:
            result.update(ready_to_cs_us=[stats(v) for v in starts if v],
                          period_us=stats(times) if times else None)
        return result
    report = dict(frequency=rate,samples=n,windows=len(frames),
                  grants={f'{mhz}MHz_{size}':c for (mhz,size),c in counts.items()})
    if compact:
        report.update(short=cycles(2),long=cycles(4))
    else:
        report.update(cycles(4))
    return report


if __name__=='__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('directory',type=Path)
    cli.add_argument('--output',type=Path)
    cli.add_argument('--compact',action='store_true')
    args = cli.parse_args()
    result = analyze(args.directory,args.compact)
    if args.output:
        with args.output.open('x',encoding='ascii') as f:
            json.dump(result,f,indent=2)
    print(json.dumps(result))
