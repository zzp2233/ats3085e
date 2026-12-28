"""Freeze the same bounded cases, frames and source identities on both boards."""
from pathlib import Path
import hashlib,json,sys
ROOT=Path(__file__).resolve().parents[2]
T=ROOT/'tools/p4_v209'
U=Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
UT=U/'tools/p4_v209'
APP=ROOT/'TAG_ZS3085E_241230/application/bt_watch_no_psram'
N=3393986
cases=[]
def add(name,kind,up=0,down=0,rate=0,win=2,fault='NONE'):
    cases.append(dict(id=len(cases)+1,name=name,kind=kind,up=up,down=down,rate=rate,win=win,
                      fault=fault,seconds=15 if fault!='NONE' else (120 if max(up,down)>=3393986 else 90),
                      expected={'CANCEL':-21,'TIMEOUT':-22,'FIN':-23,'RST':-24}.get(fault,0),
                      repeat=1,dependency='approved' if kind.startswith('C') else 'spi' if kind=='A' else 'no_loopback' if kind=='FALL' else 'loopback'))
add('probe','B',37,67)
bounds=[0,1,15,16,17,359,360,361,479,480,481,511,512,513,4095,4096,4097,4799,4800,4801,9599,9600,9601,16385]
for n in bounds:add('edge'+str(n),'A',n,n)
add('fragment','B',sum(bounds),sum(bounds),fault='FRAG')
for w in (1,2):add('sample'+str(w),'B',96000,win=w)
add('spiUp','A',N)
add('spiDown','A',0,N)
add('direct','DIRECT',N)
add('forward','B',N,win=0)
add('duplex','B',N,65536,win=0)
for r in (6,3,0):add('rate'+str(r) if r else 'forward2','B',N,rate=r,win=0)
for f in ('PAUSE','REVERSE','BOTH','CANCEL'):
    add(f.lower(),'B',384000 if f!='REVERSE' else 1024,196608 if f!='PAUSE' else 256,win=1,fault=f)
for i,r in enumerate((0,6,0)):add('tls'+str(i+1),'TLS',3418027,rate=r,win=0)
add('tlsSpi','FALL',3418027)
for f in ('SHORT','AGAIN','DROP','LOSTACK','CRC','DUP','CONFLICT','STALE','TIMEOUT','FIN','RST'):
    add(f.lower(),'B' if f in ('SHORT','AGAIN','FIN','RST') else 'A',14403,877,win=1,fault=f)
for i in range(3):add('reopen'+str(i+1),'B',4097+i,512+i)
add('recover','A',4801,481)
local=len(cases)
add('wanProbe','C',4096,512)
add('wanDirect','CDIRECT',N)
add('wanForward','C',N)
add('wan6','C',N,rate=6)
add('wanDown','C',32768,65536)
add('wanPause','C',384000,256,fault='PAUSE')
def digest(files):
    h=hashlib.sha256()
    for f in files:
        h.update(f.name.encode()+b'\0'+f.read_bytes())
    return h.hexdigest()
def freeze():
    rows=['{%du,"%s",K_%s,%du,%du,%du,%du,F_%s,%du,%d}'%tuple(list(c.values())[:10]) for c in cases]
    a=digest([T/'host.c',T/'wire.h',T/'manifest.py',T/'build.py',*[APP/'src/main'/x for x in ('spi_link_ready.h','spi_link_file_protocol.h','spi_link_file_batch_protocol.h','spi_link_swap.h')],APP/'CMakeLists.txt',APP/'p4_tls_bench.conf',
              *sorted(p for p in (T.parent/'p4_v208').glob('*') if p.suffix in ('.h','.c','.inc','.cmake')),
              APP/'src/main/system_app_main.c',ROOT/'TAG_ZS3085E_241230/zephyr/drivers/bluetooth/bt_drv.c',ROOT/'TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h'])
    u=digest([*sorted(UT.glob('*.inc')),UT/'wire.h',UT/'release.py',U/'startup/app_release/config/common/makefile.mk',
              U/'startup/app_release/app_main/app_main.c',*[U/'startup/app_release/demo'/x for x in ('demo_spi.c','spi_link_dma_circular.h','spi_link_p4_packed_rx.h','spi_link_file_protocol.h','spi_link_file_batch_protocol.h','spi_link_wake.h','spi_link_swap.h')]])
    assert (UT/'wire.h').read_bytes()==(T/'wire.h').read_bytes()
    # A host-only DMA scheduling fix keeps the deployed U image and wire ABI.
    # Any change to the shared plan, ABI or U source forces a new pair.
    anchor='5a8f7e18a3762718cfa72c03870c38bc67e92e31254b270359213b00ad64f37f'
    old=hashlib.sha256((anchor+u+str(cases)).encode()).hexdigest()[:8]
    pair=old if old=='6177876c' else hashlib.sha256((a+u+str(cases)).encode()).hexdigest()[:8]
    (T/'manifest.json').write_text(json.dumps(dict(pair=pair,A=a[:12],U=u[:12],ats_source=a,uma_source=u,proto=209,plan=1,local=local,cases=cases),indent=2)+'\n')
    (T/'pair209.h').write_bytes(('''#pragma once
#define PAIR_ID 0x%su
#define PROTO 209u
#define PAIR_TEXT "%s"
#define UID "%s"
#define AID "%s"
#define LOCAL_COUNT %d
#define CASE_COUNT %d
#define CASE_ROWS {\\
%s}
'''%(pair,pair,u[:12],a[:12],local,len(cases),',\\\n'.join(rows))).encode())
    print(pair,a[:12],u[:12],local,len(cases))
if __name__=='__main__':freeze()
