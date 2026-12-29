"""Registered V218 ABBABAAB series with guarded ring firmware and no ID replay."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from ring_live import (RUN, WORK, ROOT, INPUT, live, SIZE, AUDIO_SHA, ENTRY, digest, require,
                       audit_journal, state, run, lock_once, bench)
from capture import Line
from board_state import JOURNAL_LIMIT
import review

ARC = RUN.parent.parent/'V2.0.18'
def pair(install):
    if install == 90:
        return 89,90
    require(install in (77, 86, 87, 89), 'unknown peer installation')
    return (76 if install in (77,86) else install, 87 if install==89 else install)


def register(first,install,previous):
    ats, _ = pair(install)
    info = json.loads((RUN.parent/f'L{ats}/build.json').read_bytes())
    peer = next((WORK/o/'verified.pass').read_text().strip() for o in
                (f'L{install}-peer',f'L{install}-peer-recovery') if (WORK/o/'verified.pass').exists())
    base = json.loads(INPUT.read_bytes())
    log,_,media = state(previous)
    require(len(log)+32*ENTRY.size<=JOURNAL_LIMIT,'journal capacity')
    require((RUN.parent/f'L{previous}/timing.txt').exists(),'pilot incomplete')
    pilot = RUN.parent/f'L{previous}'
    require((pilot/'once.lock').read_text().split()[2:4]==[info['sha256'],peer] and
            json.loads((pilot/'ledger.json').read_bytes())['state']=='SYNC_SUCCESS','pilot pair')
    start = datetime.now(timezone.utc)-timedelta(seconds=8)
    rows = []
    for index,route in enumerate(live.ORDER):
        pen = first+index
        p = WORK/f'p4219{pen}.jsn'
        rid = (start+timedelta(seconds=index)).strftime('%Y%m%d%H%M%S')
        require(not (ARC/f'L{pen}').exists() and p.name not in media and rid.encode() not in log and
                all(rid.encode() not in f.read_bytes() for f in WORK.glob('*.jsn')),'duplicate')
        with p.open('xb') as f:
            f.write(json.dumps(dict(base,localFileId=rid),separators=(',',':')).encode())
        rows.append(dict(pen=pen,route=route,file=p.name,sha256=digest(p)))
    reg = dict(first=first,previous=previous,install=install,ats=info['sha256'],peer=peer,runs=rows)
    lock_once(ARC/f'registration-L{first}.json',json.dumps(reg,indent=2))


def sample(folder,entry,reg):
    n,route = entry['pen'],entry['route']
    alias = f'V218-L{n}'
    a,h,at,peer,tid,signal = (folder/'once.lock').read_text().split()
    require((a,h,at,peer)==(route,entry['sha256'],reg['ats'],reg['peer']) and tid.isdigit(),'run lock')
    rsrp = signal.split('=')[1]
    events = folder/'events.tsv'
    lines = [Line(int(p),int(ns),data) for ns,p,data in
             (s.split(b'\t',2) for s in events.read_bytes().splitlines() if s[:1].isdigit())]
    seen = [(e.port,e.data) for e in lines]
    row = dict.fromkeys(review.FIELDS,'NA')
    ats, peer_version = pair(reg['install'])
    row.update(seq=str(n-reg['first']+1),route=route,version=f'W52L{ats}-R10L{peer_version}',
               test_id=alias,approval='YES',source='LIVE',env='ring-single',sha256=AUDIO_SHA,
               input_B=str(SIZE),clock='MONO_MS',rsrp_dbm=rsrp,result='FAIL',reason='EVIDENCE',account='UNKNOWN')
    server = json.loads((folder/'ledger.json').read_bytes())
    rid = json.loads((WORK/entry['file']).read_bytes())['localFileId']
    log,head,_ = state(n)
    before = state(n-1 if n!=reg['first'] else reg['previous'])[0]
    require(log.startswith(before),'journal history')
    if live.before_put_failure(events,row):
        require((server['state']=='SYNCING' and server['uploaded']==server['continuous']==0)
                or (server['absent'] and server['state'] is None),'unknown admission')
        require(len(log)==len(before)+ENTRY.size and ENTRY.unpack(log[-ENTRY.size:])[1].rstrip(b'\0')==rid.encode()
                and ENTRY.unpack(log[-ENTRY.size:])[3]==0,'failure record')
        row.update(reason='INITIAL_INIT_FAILED',body_B='0')
        row['_timing'] = [(e.port,e.ns,e.data) for e in lines if b'V218 ' in e.data]
        row = live.failed_sample(row,seen,route)
    else:
        require(len(log)==len(before)+4*ENTRY.size and server['state']=='SYNC_SUCCESS' and
                server['uploaded']==server['continuous']==SIZE,'completion')
        audit_journal(log,head,rid)
        status = live.verify(seen,route,alias.encode())
        stamps,err = live.clock_check(live.markers(lines,route))
        require(err<=bench.LIMIT_MS and (folder/'timing.txt').read_text().startswith(f'ms={stamps} '),'timing')
        row.update(result='OK',reason='NONE',body_B=str(SIZE),http=status,account='CONFIRMED',
                   uploaded_B=str(SIZE),contiguous_B=str(SIZE),pending='0',**dict(zip(review.TIMES,map(str,stamps))))
    review.measure(row)
    dst = folder/'sample.csv'
    if not dst.exists():
        live.write_sample(dst,row)
    with dst.open() as f:
        require(list(csv.DictReader(f))==[row],'sample changed')
    return row


def execute(first,send):
    reg = json.loads((ARC/f'registration-L{first}.json').read_bytes())
    require(reg['first']==first and ''.join(x['route'] for x in reg['runs'])==live.ORDER,'registration')
    rows,prior = [],[]
    ats, _ = pair(reg['install'])
    require(json.loads((RUN.parent/f'L{ats}/build.json').read_bytes())['sha256']==reg['ats'],'registered W52')
    for i,entry in enumerate(reg['runs']):
        n = first+i
        folder = ARC/f'L{n}'
        require(entry['pen']==n and entry['file']==f'p4219{n}.jsn' and
                digest(WORK/entry['file'])==entry['sha256'],'binding')
        if not (folder/'once.lock').exists():
            require(send,'incomplete')
            try:
                run(n,n-1 if i else reg['previous'],ats,ROOT/f'.local/v219/l{ats}/w52',
                    reg['peer'],entry['route'],reg['install'],True,prior)
            except ValueError:
                if not (folder/'ledger.json').exists():
                    raise
        row = sample(folder,entry,reg)
        print(n,row['result'],row['reason'],flush=True)
        rows.append(row)
        prior.append(int(row['rsrp_dbm']))
    path = ARC/f'live-L{first}.csv'
    if not path.exists():
        with path.open('x',encoding='ascii',newline='') as f:
            w = csv.DictWriter(f,review.FIELDS)
            w.writeheader()
            w.writerows(rows)
    with path.open() as f:
        require(list(csv.DictReader(f))==rows,'summary changed')
    with path.open() as f:
        return review.report(review.review(f,first))


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action',choices=['register','run','review'])
    cli.add_argument('first',type=int)
    cli.add_argument('--peer-install',type=int)
    cli.add_argument('--previous',type=int)
    args = cli.parse_args()
    require(__debug__ and args.first>=78,'series range')
    if args.action=='register':
        require(args.first>args.previous>=args.peer_install>=76,'pilot selection')
        register(args.first,args.peer_install,args.previous)
    else:
        raise SystemExit(execute(args.first,args.action=='run'))
