"""Freeze the two local endpoints and a single ordered L26 run."""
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
for n in (0,1,359,360,361,479,480,481,4095,4096,4097,4799,4800,4801,9599,9600,9601):
    add('edge'+str(n),n,20,n)
for f in ('DUP','CONFLICT','STALE','ORDER','CRC','DROP','CANCEL'):
    add(f.lower(),14403,20,877,f)
add('recover',4801,20,481)
for m in (9,19):
    for d in (-1,0,1):
        n=m*480+d
        add('ring'+str(n),n,m,361)
    add('bad'+str(m),m*480+13,m,0,'CRC')
    add('sample'+str(m),182400,m)
for name,m,tls in [('rawRef',20,0),('tls1',0,1),('raw1',0,0),('tlsRef',20,1),('raw2',0,0),('tls2',0,1)]:
    add(name,3418027 if tls else N,m,tls=tls)
add('last',9601,0,877)
def digest(paths):
    h=hashlib.sha256()
    for p in paths:
        h.update(p.name.encode()+b'\0'+p.read_bytes())
    return h.hexdigest()
def freeze(check=False):
    common=[T/'wire.h',T/'manifest.py']
    a=digest(common+[T/'host.c',T/'build.py',T/'identity.inc',APP/'CMakeLists.txt',APP/'p4_tls_bench.conf',
        *sorted(p for p in (T.parent/'p4_v208').glob('*') if p.suffix in ('.h','.c','.inc','.cmake')),
        *[APP/'src/main'/x for x in ('system_app_main.c','spi_link_ready.h','spi_link_file_protocol.h','spi_link_file_batch_protocol.h','spi_link_swap.h')],
        SDK/'zephyr/drivers/bluetooth/bt_drv.c',SDK/'zephyr/drivers/spi/spi_acts_spi2_circular.h'])
    app=U/'startup/app_release'
    ut=U/'tools/p4_v210'
    # The proposed increment is only an input to the digest until installed in U.
    slave=ut/'slave210.inc'
    if not slave.exists():slave=T/'slave210.inc'
    u=digest(common+[slave,ut/'release.py',app/'config/common/makefile.mk',app/'app_main/app_main.c',
        *[app/'demo'/x for x in ('demo_spi.c','spi_link_dma_circular.h','spi_link_p4_packed_rx.h','spi_link_file_protocol.h','spi_link_file_batch_protocol.h','spi_link_wake.h','spi_link_swap.h')]])
    pair=hashlib.sha256((a+u+json.dumps(cases)).encode()).hexdigest()[:8]
    rows=['{%du,"%s",%du,%du,%du,%du,F_%s,%du}'%tuple(c.values()) for c in cases]
    manifest=dict(pair=pair,A=a[:12],U=u[:12],ats_source=a,uma_source=u,proto=210,plan=1,cases=cases)
    header=('#pragma once\n#define PAIR_ID 0x%su\n#define PROTO 210u\n#define PAIR_TEXT "%s"\n'
            '#define UID "%s"\n#define AID "%s"\n#define CASE_COUNT %d\n#define CASE_ROWS {\\\n%s}\n'
            %(pair,pair,u[:12],a[:12],len(cases),',\\\n'.join(rows)))
    for p,buf in [(T/'manifest.json',json.dumps(manifest,indent=2)+'\n'),(T/'pair210.h',header)]:
        if check:
            if p.read_bytes()!=buf.encode():raise RuntimeError('Stale '+p.name)
        else:p.write_bytes(buf.encode())
    print('L26',pair,a[:12],u[:12],len(cases),'UMA installed' if slave.parent==ut else 'UMA pending')
if __name__=='__main__':freeze()
