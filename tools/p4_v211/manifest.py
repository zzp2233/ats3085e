"""Freeze the two local endpoints and a single ordered L27 run."""
import hashlib,json
from pathlib import Path
T=Path(__file__).resolve().parent
ROOT=T.parents[1]
U=Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
SDK=ROOT/'TAG_ZS3085E_241230'
APP=SDK/'application/bt_watch_no_psram'
N=3393986
cases=[]
def add(name,n,mode,down=0,fault='NONE',tls=0):
    cases.append(dict(id=len(cases)+1,name=name,tls=tls,up=n,down=down,mode=mode,fault=fault,seconds=100 if n>=N else 30))
for n in (0,1,481,9119,9120,9121):
    add('edge'+str(n),n,19,min(n,361))
for f in ('STALE','ORDER','CRC'):
    add(f.lower(),9121,19,361,f)
for f in ('DROP','CONFLICT','LIMIT','EXPIRE'):
    add(f.lower(),14403,20,0,f)
add('recover',4801,19,481)
for name,tls in [('tls1',1),('raw1',0),('serial',1),('raw2',0),('tls2',1)]:
    add(name,3418027 if tls else N,19,tls=tls)
add('last',9601,19,877)
def digest(paths):
    h=hashlib.sha256()
    for p in paths:
        h.update(p.name.encode()+b'\0'+p.read_bytes())
    return h.hexdigest()
def freeze(check=False):
    # Pair binds the frozen wire contract, plan and peer implementation.
    # The ATS image additionally embeds its own source ID in build211.h.
    common=[T/'wire.h',T/'manifest.py']
    u=digest(common+[T/'slave211.inc'])
    pair=hashlib.sha256((u+json.dumps(cases)).encode()).hexdigest()[:8]
    rows=['{%du,"%s",%du,%du,%du,%du,F_%s,%du}'%tuple(c.values()) for c in cases]
    manifest=dict(pair=pair,U=u[:12],contract=u,proto=211,plan=1,cases=cases)
    header=('#pragma once\n#define PAIR_ID 0x%su\n#define PROTO 211u\n#define PAIR_TEXT "%s"\n'
            '#define UID "%s"\n#define CASE_COUNT %d\n#define CASE_ROWS {\\\n%s}\n'
            %(pair,pair,u[:12],len(cases),',\\\n'.join(rows)))
    for p,buf in [(T/'contract.json',json.dumps(manifest,indent=2)+'\n'),(T/'pair211.h',header)]:
        if check:
            if p.read_bytes()!=buf.encode():raise RuntimeError('Stale '+p.name)
        else:p.write_bytes(buf.encode())
    print('L27',pair,u[:12],len(cases))
if __name__=='__main__':freeze()
