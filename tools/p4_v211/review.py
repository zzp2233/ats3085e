"""Read-only L27 field review. --export exclusively creates review/L27_02 once."""
import argparse
import csv
import json
import re
import zipfile
import zlib
from pathlib import Path

import analyze as a
import bench as b
import recovery
from bench import OUT, ROOT, digest, need

LOGS = OUT/'logs'
FIELD = LOGS/'L27_02'
REPORT = OUT/'review/L27_02'
OLD = OUT/'evidence/capture'
PRIOR = OUT.parent/'V2.0.10/logs/L26_01/fresh_03'
CAPTURE_SHA = '3de08cc996d6c19aaf9e4493b032f1f9b17d134733799916bf82772eadb00ce6'
FIELD_SHA = '89444fc8c3f8abe441dd0fa7fe73d3b9cd679f1e5453f334f2d5a8ea5ddef5b8'
L26_SHA = 'f78f9093efbe4558b2d2e26c9d8d9f5ab727a93316304c7da1dfde570b9bf084'
PUBLIC = ('analyze.py','BOARD_TEST.md','VERIFY.md','BUILD.md','memory.csv')


def check_list(path, root, pinned=None, previous=False):
    data=path.read_bytes()
    if pinned:
        need(digest(data)==pinned, 'pinned inventory '+path.name)
    names=set()
    for line in data.decode('utf8').splitlines():
        h,name=line.split('  ',1)
        source=(OLD if previous and name in PUBLIC else root)/name
        need(name not in names and root in source.resolve().parents and
             digest(source.read_bytes())==h,'hash '+name)
        names.add(name)
    return names


def originals():
    need(len(check_list(OLD/'SHA256SUMS.txt', OUT, CAPTURE_SHA, True))==117,'capture inventory')
    need(len(check_list(OUT/'recovery.sha256',ROOT,recovery.INDEX))==20,'download and first segment')
    need({p.name for p in LOGS.iterdir()}=={'L27_01','L27_02','L27.install','L27.recover'}
         and (LOGS/'L27.recover').read_bytes()==recovery.RESERVATION,'log history')
    recovery.prior(LOGS/'L27_01')
    b.receipt(None,ROOT/'.local/bench-capture'/recovery.TRACE)
    for folder in (LOGS/'L27_01',FIELD):
        names=check_list(folder/'SHA256SUMS.txt',folder,FIELD_SHA if folder==FIELD else None)
        pre=check_list(folder/'segments.sha256',folder)
        need(pre=={'pre_A.log','pre_U.log'},'pre segments')
        names.add('SHA256SUMS.txt')
        archive=folder/(a.LABEL+'_LOGS.zip')
        need({p.name for p in folder.iterdir()}==names|pre|{archive.name},'unexpected files')
        with zipfile.ZipFile(archive) as z:
            need(len(z.namelist())==len(names) and set(z.namelist())==names and
                 all(z.read(n)==(folder/n).read_bytes() for n in names),'ZIP membership or bytes')
    need(digest((FIELD/(a.LABEL+'_LOGS.zip')).read_bytes())==
         'f8f01efb2d4cd8cfa8ab5b6b684db98446d2bc80f54e39e54f0dfb44f653272c','field ZIP')
    for s in 'AU':
        data=a.ANSI.sub(b'',(FIELD/('pre_'+s+'.log')).read_bytes())
        if s=='A':
            marker=('P4V211 READY A '+a.identity('A')+' !').encode()
            need(data.count(marker)==1 and data.count(b'L27 active=')==1 and b.IDLE in data.splitlines(),
                 'pre identity or idle')
            data=data.replace(marker,b'')
        need(not a.FATAL.search(data) and not re.search(rb'P4V|p4pipebench\s+(all|stop)',data),'prior job')
    a.inventory(FIELD)
    return {s:(FIELD/n).read_bytes() for s,n in a.FILES.items()}


def baseline():
    check_list(PRIOR/'SHA256SUMS.txt',PRIOR,L26_SHA)
    logs={s:(PRIOR/('P4_V2_0_V2.0.10_L26_COM'+n+'.log')).read_bytes() for s,n in [('A','4'),('U','6')]}
    for side,data in logs.items():
        for tag,body in [('END','pass=42 rc=0'),('IDLE','fatal=0 stop=0')]:
            need(data.count(('P4V210 %s %s r=4178503545 i=0 %s'%(tag,side,body)).encode())==1,'L26 terminal')
    values={}
    for i,name in ((37,'tls1'),(38,'raw1'),(40,'raw2'),(41,'tls2')):
        pattern=rb'P4V210 (\w+) A r=4178503545 i='+str(i).encode()+rb' g=\d+ ([^!\r\n]+) !'
        fields={tag:dict(x.split(b'=') for x in body.split()) for tag,body in re.findall(pattern,logs['A'])}
        need(fields[b'CASE'][b'name']==name.encode() and fields[b'CASE'][b'mode']==b'19','L26 mode')
        values[name]=int(fields[b'TIME'][b'proof'])
    need(max(values['tls1'],values['tls2'])==7809477 and max(values['raw1'],values['raw2'])==5968446,
         'L26 baseline')
    return values


def index_times(raw):
    """Map raw marker offsets to original chunk arrival times in a separate pass."""
    with (FIELD/'timing.csv').open(encoding='ascii',newline='') as f:
        header,*chunks=csv.reader(f)
    need(header==['time_ns','side','offset','size'] and chunks[-1][1:]==['END','0','0'],'index format')
    times=[int(row[0]) for row in chunks]
    need(times==sorted(times) and times[0]>0,'non-monotone arrival times')
    result={'end_ns':times[-1]}
    for side,stream in raw.items():
        marks={}
        for tag in ('BOOT','READY','BEGIN','END','IDLE'):
            marker=('P4V211 '+tag+' '+side+' ').encode()
            need(stream.count(marker)==1,'event multiplicity '+tag)
            marks[tag]=stream.index(b'!',stream.index(marker))
        if side=='A':
            marks['idle_status']=stream.index(b.IDLE)+len(b.IDLE)-1
            # Independent extraction of the literal three command fragments.
            echo=b'app p4pipebench [bat_drv][I][122]: current avg: 71ma\r\nall'
            need(stream.count(echo)==1,'exact captured echo')
            marks['echo_first']=stream.index(echo)
            marks['echo_last']=marks['echo_first']+len(echo)-1
        size=count=0
        events={}
        for ts,src,off,n in chunks[:-1]:
            need(src in 'AU' and len(src)==1 and int(n)>0,'chunk')
            if src!=side:continue
            need(size==int(off),'coverage '+side)
            for tag,pos in marks.items():
                if size<=pos<size+int(n):events[tag]=int(ts)
            size+=int(n)
            count+=1
        need(size==len(stream) and events.keys()==marks.keys(),'coverage end '+side)
        need(events['BOOT']<=events['READY']<=events['BEGIN']<=events['END']<=events['IDLE'],'event order')
        result[side]=dict(bytes=size,chunks=count,ns=events)
    actions=[line.split(' ',1) for line in (FIELD/'control.log').read_text('utf8').splitlines()]
    control={name:int(ts) for ts,name in actions}
    need([name for _,name in actions if name.startswith('COM4 sent ')]==['COM4 sent status','COM4 sent all'],
         'single send')
    x,y=result['A']['ns'],result['U']['ns']
    reserve=int((FIELD/'start.reserved').read_text())
    need(max(x['READY'],y['READY'])<=control['COM4 sent status']<=x['idle_status']<=reserve
         <=control['single all reserved']<=control['COM4 sent all']<=x['echo_first']==x['echo_last']
         <=min(x['BEGIN'],y['BEGIN']), 'command chronology')
    result['tail_ns']=times[-1]-max(x['IDLE'],y['IDLE'])
    need(result['tail_ns']>=10**10 and times[-1]<=control['dual IDLE tail complete'],'short tail')
    return result


def independent(raw,rows):
    """Read the on-wire ASCII records directly, independently of analyze.records."""
    fields={}
    for side,stream in raw.items():
        found=re.findall(rb'P4V211 ([A-Z]+) ([AU]) ([^!\r\n]+) !',stream)
        need(len(found)==stream.count(b'P4V211 '),'broken record')
        for tag,src,body in found:
            need(src.decode()==side,'source mismatch')
            vals=dict(token.split('=',1) for token in body.decode().split())
            if 'r' not in vals:continue
            need(vals['r']=='29306419','run')
            key=(side,int(vals['i']),tag.decode())
            need(key not in fields,'duplicate record')
            fields[key]=vals
    def crc(n,seed):
        buf=bytes((k+seed)&255 for k in range(48000))
        return zlib.crc32((buf*(1+n//len(buf)))[:n])
    full={}
    for r in rows:
        i=r['id']
        x,y=(fields[s,i,'FLOW'] for s in 'AU')
        need(all(x[k]==y[k] for k in ('g','take','crc','down','dc')) and
             int(x['dc'])==crc(int(x['down']),93+29*i),'FLOW '+str(i))
        if not r['tls']:
            need(int(x['crc'])==crc(int(x['take']),0 if r['up']==3393986 else i*17),'pattern CRC')
        for side in 'AU':
            result=fields[side,i,'RESULT']
            need(int(result['rc'])==(-21 if i==13 else 0),'result')
            if i in (12,13):
                sink=fields[side,i,'SINK']
                need(int(sink['sc'])==crc(int(sink['eat']),i*17),'sink CRC')
        if r['name'] in ('tls1','tls2','serial','raw1','raw2'):
            proof=int(fields['A',i,'TIME']['proof'])
            need(proof==r['proof_us'] and int(x['take'])==(3418027 if r['tls'] else 3393986),'length')
            full[r['name']]=proof
    base=baseline()
    slow=max(full['tls1'],full['tls2'])
    serial=full['serial']
    old=max(base['tls1'],base['tls2'])
    bare=max(full['raw1'],full['raw2'])
    return dict(L26_us=base,L27_us=full,raw_slow_us=bare,tls_slow_us=slow,
                raw_Mbps=27151888/bare,tls_Mbps=27151888/slow,serial_Mbps=27151888/serial,
                raw_floor=27151888*2>=7*bare,tls_floor=27151888>=3*slow,
                faster=slow<serial and slow<old,delta_serial_us=serial-slow,delta_L26_us=old-slow,
                tls_spread_us=abs(full['tls1']-full['tls2']))


def review(export=False):
    b.offline()
    raw=originals()
    timing=a.acquisition(FIELD,raw)
    check=index_times(raw)
    need(timing['tail_ns']==check['tail_ns'] and timing['echo_ns']==[check['A']['ns']['echo_first']],
         'index disagreement')
    verdict,rows=a.analyze(raw,controlled=True,source=FIELD)
    need(verdict in ('PASS','PARTIAL') and len(rows)==20,'review '+verdict)
    metrics=independent(raw,rows)
    need((metrics['raw_floor'] and metrics['tls_floor'])==(verdict=='PASS'),'floor disagreement')
    summary=dict(original='INCOMPLETE',review=verdict,run=rows[0]['run'],generation=rows[0]['generation'],
                 acquisition=timing,independent_index=check,performance=metrics)
    data=json.dumps(summary,indent=2,sort_keys=True)+'\n'
    if export:
        REPORT.mkdir(parents=True,exist_ok=False)
        need(a.analyze(raw,REPORT,controlled=True,source=FIELD)==(verdict,rows),'export mismatch')
        with (REPORT/'audit.json').open('x',encoding='utf8',newline='\n') as f:f.write(data)
    else:
        need((REPORT/'audit.json').read_text('utf8')==data,'stored metrics')
        with (REPORT/'cases.csv').open(encoding='utf-8-sig',newline='') as f:
            need(list(csv.DictReader(f))==[{k:str(v) for k,v in r.items()} for r in rows],'stored cases')
    print(verdict,len(rows),'run',rows[0]['run'],'tail_ns',timing['tail_ns'])
    print(json.dumps(metrics,sort_keys=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--export',action='store_true')
    review(parser.parse_args().export)
