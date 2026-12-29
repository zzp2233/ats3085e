"""Audit consecutive W52 offline local streams and both cumulative counters."""
from collections import defaultdict
import argparse
import json
from pathlib import Path
import re


def check(condition, message):
    if not condition:
        raise ValueError(message)


def audit(root, rounds=12):
    warm = root.name=='L100'
    prior_pairs=prior_blocks=0
    if warm:
        check((root/'start.lock').read_text().startswith('12 local only warm after L99 '),'wrong baseline')
        previous=root.parents[1]/'V2.0.20/L99/events.tsv'
        prior,=re.findall(r'SPI PAIR SLAVE pairs=(\d+) blocks=(\d+)',previous.read_text())
        prior_pairs,prior_blocks=map(int,prior)
        last=int(re.search(r'SPI STREAM DONE tid=(\d+)',previous.read_text())[1])
    data=defaultdict(list)
    stamps=[]
    for row in (root/'events.tsv').read_text(encoding='ascii').splitlines():
        num,stamp,port,line=row.split('\t')
        data[int(num)].append((int(port),line))
        stamps.append(int(stamp))
    check(list(data)==list(range(1,rounds+1)),'incomplete or reordered series')
    tids=set()
    total=0
    for i,rows in data.items():
        at=0
        def require(port,pattern):
            nonlocal at
            check(at<len(rows) and rows[at][0]==port,'unexpected port or missing evidence')
            match=re.fullmatch(pattern,rows[at][1])
            check(match is not None,'expected '+pattern)
            at+=1
            return match
        if i==1 and not warm:
            sync=rows[:2]
            check({p for p,line in sync}=={4,6} and all(line.startswith('SPI BOOT SYNC PASS tid=') for _,line in sync),
                  'boot sync')
            at=2
        done=require(6,r'SPI STREAM DONE tid=(\d+) bytes=3393986 crc32=6abe20cd')
        tid=done[1]
        check(tid not in tids and (warm or i!=1 or all(line.endswith('='+tid) for _,line in sync)),'stale transaction')
        if warm:
            check(int(tid)==last+i,'unexpected transaction after warm start')
        tids.add(tid)
        blocks=7793 if i==1 and not warm else 7790
        total+=blocks
        require(4,f'SPI PAIR HOST pairs=360 blocks={blocks}')
        require(4,f'W52 LOCAL tid={tid} bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd')
        require(4,r'P4 STACK local unused=\d+')
        require(4,'W52 LOCAL ret=0 PASS')
        require(6,f'SPI PAIR SLAVE pairs={prior_pairs+360*i} blocks={prior_blocks+total}')
        check(at==len(rows),'unexpected event')
    heaps=[]
    stack=[]
    for when in ('before','after-1','after-6','after-12'):
        txt=(root/(when+'.txt')).read_text(encoding='ascii')
        shell=re.findall(r'shell_uart \(real size 4096\):\s+unused (\d+)',txt)
        check(len(shell)==1,'missing stack measurement')
        stack.append(int(shell[0]))
        heap=[int(s) for s in re.findall(r'(\d+) allocated bytes',txt)]
        check(len(heap)==4,'missing heap measurements')
        heaps.append(heap)
    check(heaps.count(heaps[0])==4,'heap did not return to baseline')
    check((root/'passed.txt').read_text().startswith(f'{rounds} local paired streams, LTE attached, P4 recovery log and head unchanged'),
          'no post-run readback')
    return dict(rounds=rounds,total_bytes=3393986*rounds,pairs=360*rounds,blocks=total,
                visible_interval_sec=round((max(stamps)-min(stamps))/1e9,3),
                shell_remaining=stack,allocated=heaps[0])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args=parser.parse_args()
    print(json.dumps(audit(args.root),indent=2))
