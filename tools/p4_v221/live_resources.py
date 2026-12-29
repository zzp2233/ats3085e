"""Read-only, post-transaction W52 resource observations on a pinned pair."""
import argparse
from pathlib import Path
import json
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/p4_v220'))
from ring_live import state, RUN, ENTRY, require, digest, WORK


def review(first,last):
    require(76<=first<=last<=999,'range')
    rows = {}
    pair = None
    for i in range(first,last+1):
        label = f'L{i}'
        dirs = [RUN.parent.parent/f'V2.0.{stage}'/label for stage in (18,19)]
        path, = [d for d in dirs if d.is_dir()]
        route,manifest,ats,uma,_,_ = (path/'once.lock').read_text().split()
        require(manifest==digest(WORK/f'p4219{i}.jsn'),'manifest')
        if pair is None:
            pair = [ats,uma]
        require(pair==[ats,uma],'pair changed')
        result = json.loads((path/'ledger.json').read_bytes())
        text = (path/'resources.txt').read_text(encoding='ascii')
        stacks = re.findall(r'shell_uart \(real size 4096\):\s+unused (\d+)',text)
        heap = [int(x) for x in re.findall(r'(\d+) allocated bytes',text)]
        require(len(stacks)==1 and len(heap)==4,'incomplete sample')
        records = re.findall(rb'\bP4 STACK \w+ unused=(\d+)',(path/'diagnostic.tsv').read_bytes())
        points = [int(n) for n in records]+[int(stacks[0])]
        require(0<=min(points)<=max(points)<=4096,'stack range')
        journal,head,media = state(i)
        rows[label] = dict(route=route,confirmed=result['state']=='SYNC_SUCCESS',
                           stack_readings=len(points),shell_min=min(points),post_allocated=heap,
                           history=len(journal)//ENTRY.size,log_bytes=len(journal),files=len(media))
    baseline=rows[f'L{first}']['post_allocated']
    return dict(scope='post-transaction snapshots, reboot between trials',pair=pair,
                count=len(rows),minimum_shell=min(r['shell_min'] for r in rows.values()),
                stack_readings=sum(r['stack_readings'] for r in rows.values()),
                post_heaps_identical=all(r['post_allocated']==baseline for r in rows.values()),
                rows=rows)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first',type=int)
    parser.add_argument('last',type=int)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    result=review(args.first,args.last)
    if args.output:
        with args.output.open('x',encoding='ascii') as stream:
            print(json.dumps(result,indent=2),file=stream)
    print({k:v for k,v in result.items() if k not in ('rows','pair')})
