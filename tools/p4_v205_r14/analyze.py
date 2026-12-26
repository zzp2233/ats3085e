"""R14 offline DMA accounting. Read archived UART data only."""
import sys,re,json,csv
from pathlib import Path
STAGES=('entry','precheck','tx_copy','tx_config','start_cs','active','ack','rx_copy','exit','poll_gap')
def parse(h,p,mode):
    def one(pattern,data):
        m,=re.findall(pattern,data)
        return tuple(map(int,m))
    t,ms=one(rb'P4R8 LOCAL tid=(\d+) mode=ready-'+(b'1s' if mode=='A' else b'off')+rb' ms=(\d+) groups=71 skip=70 ret=0',h)
    tid=str(t).encode()
    assert b'1.00_2612261619' in h
    assert h.count(b'P4 PACK SHORT tid=')==p.count(b'SPI STREAM DONE tid=')==1
    assert b'P4 PACK SHORT tid='+tid+b' hz=8000000 bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd ret=0 PASS' in h
    p=p[p.rindex(b'P4TAB SCTLR='):]
    assert b'P4R10 RX precheck=32 full=512 slots=10 unpack=4' in p and b'want=B AES tables=HEAP' in p
    assert b'SPI STREAM DONE tid='+tid+b' bytes=3393986 crc32=6abe20cd' in p
    assert all(b'SPI BOOT SYNC PASS tid='+tid in d for d in (h,p))
    assert not re.search(rb'FIRST_FAULT|SPI11 (STOP|FAIL)|SPI DMA fail|RECEIVE -|RX_RELOAD_TIMEOUT|SPI11 DMA fail|ror=1|tur=1|RESYNC required|P4R7 IDLE ret=|SPI HTTPS',h[h.index(b'SPI BOOT SYNC PASS'):]+p[p.index(b'SPI BOOT SYNC PASS'):])
    assert b'SPI11 DMA close blocks=7793 stop=0/0 rx_starts=1' in h
    assert p.count(b'P4 PACK DMA rx_rem=512 tx_rem=488 ror=0 tur=0')==71
    assert len(re.findall(rb'SPI DMA PACK_LAST rx_rem=1024 .*?ror=0 tur=0',p))==71
    ready,dma=one(rb'P4R8 INNER tid='+tid+rb' burst=0 n=636 nor=\d+ prep=\d+ ready=(\d+) dma=(\d+) max=\d+',h)
    cost,extra=one(rb'P4R11 DMA tid='+tid+rb' batches=636 overflow=0 read65=(\d+) extra=(\d+) ret=0',h)
    rows=[list(map(int,m)) for m in re.findall(rb'P4R11 SEG i=(\d+) n=(\d+) cy=(\d+) max=(\d+) frame=(\d+) slow=(\d+) slowcy=(\d+)',h)]
    assert len(rows)==10
    for j,(k,n,cy,peak,frame,slow,slowcy) in enumerate(rows):
        assert k==j and n==(636 if j==8 else 6360)
        assert 0<peak<=cy and 0<=slow<=n and 32001*slow<=slowcy<=cy
        assert (peak>32000)==(slow>0) and slowcy<=peak*slow
        assert frame<7070 and frame%100>=10
    residual=sum(m[2] for m in rows[:9])-32*dma
    assert 0<=residual<=636*31 and rows[9][2]<=rows[5][2],residual
    sw,nest=one(rb'P4R12 RUN tid='+tid+rb' switches=(\d+) nest=(\d+) err=0 open=0',h)
    tasks=[(int(i),s.decode(),*map(int,v)) for i,s,*v in re.findall(rb'P4R12 TASK id=(\d+) name=(\S+) n=(\d+) cy=(\d+) max=(\d+) frame=(\d+) slow=(\d+)',h)]
    irqs=[list(map(int,v)) for v in re.findall(rb'P4R12 IRQ i=(\d+) n=(\d+) cy=(\d+) max=(\d+) frame=(\d+)',h)]
    hits=[list(map(int,v)) for v in re.findall(rb'P4R12 HIT i=(\d+) n=(\d+) sw=(\d+) away=(\d+) irq=(\d+) paway=(\d+) pirq=(\d+) who=(\d+)',h)]
    assert len(hits)==10 and tasks and irqs
    assert len(irqs)==h.count(b'P4R12 IRQ ') and len(tasks)==h.count(b'P4R12 TASK ')
    assert [v[0] for v in tasks]==list(range(1,len(tasks)+1))
    assert len(set(x[0] for x in irqs))==len(irqs)
    for j,n,count,off,q,peak_off,peak_irq,who in hits:
        assert n==rows[j][5] and count<=n and 0<=who<=len(tasks)
    assert list(range(10))==[v[0] for v in hits]
    assert 0<sum(x[2] for x in tasks)<sw
    assert sum(v[3] for v in tasks)+sum(v[2] for v in irqs)<=32*dma+residual
    assert re.findall(rb'P4 PACK tid='+tid+rb' first=(\d+) checked=(\d+) bad=0 ret=0',p)==[(str(i*100).encode(),str(min(i*10+10,707)).encode()) for i in range(71)]
    assert b'P4 FILE10 CLOCK tid='+tid+b' req=8000000 data_hosc=8000000 data_reg=00000003 pair_hosc=4000000 pair_reg=00000007 ret=0' in h
    return dict(switches=sw,nested=nest,tasks=tasks,irqs=irqs,hits=hits,tid=t,local_ms=ms,ready_us=ready,dma_us=dma,rounding_us=residual/32,read65_cy=cost,extra_us=extra/32,rows=rows)

from statistics import mean,median
ORDER='BAABABBA'
def sample(h,p,mode):
    d=parse(h,p,mode)
    assert d['nested']==0
    def events(name):
        return [dict((k,int(v) if v.isdigit() else v) for k,v in re.findall(r'(\w+)=([\w-]+)',line))
                for line in re.findall(r'P4R14 '+name+r' ([^\r\n]*)',h.decode('ascii','ignore'))]
    boot,=events('BOOT')
    pre,=events('PRE')
    off,=events('OFF')
    run,=events('RUN')
    tm,=events('TIME')
    assert boot['default']=='off' and run['mode']==mode and run['rtc']=='unused'
    assert run['tid']==tm['tid']==d['tid']
    assert tm['total']==tm['enter']+tm['transfer']+tm['exit']
    assert run['setup']==run['clean']==run['invalid']==off['fault']==off['invalid']==0
    assert run['effective']==int(mode=='A') and run['period']==1000*run['effective']
    assert 0<pre['req']<=1000 and pre['focus']==off['focus']==1 and pre['layout']>=1
    terminal=h.index(b'P4 PACK SHORT tid=')
    assert h.index(b'P4R14 WAKE')<h.index(b'P4R8 LOCAL')<terminal<h.rindex(b'P4R14 STATUS')
    states=events('STATUS')
    assert len(states)>=3 and states[0]['ms']-boot['ms']>=10000
    assert states[-1]['ms']-off['ms']>=10000 and states[-2]['ms']<=pre['ms']
    assert off['ms']-pre['ms']==tm['total']
    for s in [boot,pre,off,*states,*events('WAKE')]:
        assert s['active']==s.get('fault',0)==0
        for k in ('cb','work','paint'):
            assert s[k]==(0 if s['ms']<=pre['ms'] else run[k])
    assert run['cb']==run['work']==run['paint']
    if mode=='A':
        assert run['paint']>0 and abs(tm['transfer']/1000-run['cb'])<=1.2
    else:
        assert run['paint']==0
    host,=re.findall(rb'P4 PACK HOST tid='+str(d['tid']).encode()+rb' NOR_us=(\d+) prep_us=(\d+) ready_us=(\d+) dma_us=(\d+)',h)
    pair,=re.findall(rb'P4R8 INNER .*? nor=(\d+) prep=(\d+)',h)
    ui=[v for v in d['tasks'] if v[1]=='ui_service']
    assert len(ui)<=1
    result=dict(local_ms=d['local_ms'],total_ms=tm['total'],transfer_ms=tm['transfer'],switch_ms=tm['enter']+tm['exit'],
                nor_us=int(pair[0]),prep_us=int(pair[1]),ready_us=d['ready_us'],dma_us=d['dma_us'],
                switches=d['switches'],ui_ms=ui[0][3]/32000 if ui else 0)
    result.update(zip(('host_nor_us','host_prep_us','host_ready_us','host_dma_us'),map(int,host)))
    # poll_gap overlaps active. Keep all stages independent.
    for name,row in zip(STAGES,d['rows']):
        result[name+'_slow_ms']=row[-1]/32000
    return result

def report(folder):
    rows=[]
    for i,mode in enumerate(ORDER,1):
        name=f'L{i:02}'
        h,p=[(folder/name/f'COM{port}_capture.log').read_bytes() for port in (4,6)]
        try:
            row=sample(h,p,mode)
        except Exception:
            print(name,mode,'excluded: review transport and clock evidence separately')
            raise
        print(name,mode,row)
        rows.append(row)
    for key in rows[0]:
        v=[r[key] for r in rows]
        pairs=[(v[i]-v[i+1])*(1 if ORDER[i]=='A' else -1) for i in range(0,8,2)]
        print(key,'A-B pairs',pairs,'round means',mean(pairs[:2]),mean(pairs[2:]),'median/min/max',median(pairs),min(pairs),max(pairs))
        for mode in 'AB':
            vals=[x for m,x in zip(ORDER,v) if m==mode]
            print(mode,'round means',mean(vals[:2]),mean(vals[2:]),'median/min/max',median(vals),min(vals),max(vals))
    print('Review both rounds, spread, wake and UI notes before drawing conclusions.')
if __name__=='__main__':
    if not __debug__:raise RuntimeError('assertions required')
    report(Path(sys.argv[1]))
