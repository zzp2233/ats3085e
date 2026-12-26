"""R12 offline DMA accounting. Read archived UART data only."""
import sys,re,json,csv
from pathlib import Path
STAGES=('entry','precheck','tx_copy','tx_config','start_cs','active','ack','rx_copy','exit','poll_gap')
def parse(h,p):
    def one(pattern,data):
        m,=re.findall(pattern,data)
        return tuple(map(int,m))
    t,ms=one(rb'P4R8 LOCAL tid=(\d+) mode=ready ms=(\d+) groups=71 skip=70 ret=0',h)
    tid=str(t).encode()
    assert b'1.00_2612261255' in h
    assert h.count(b'P4 PACK SHORT tid=')==p.count(b'SPI STREAM DONE tid=')==1
    assert b'P4 PACK SHORT tid='+tid+b' hz=8000000 bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd ret=0 PASS' in h
    p=p[p.rindex(b'P4TAB SCTLR='):]
    assert b'P4R10 RX precheck=32 full=512 slots=10 unpack=4' in p and b'want=B AES tables=HEAP' in p
    assert b'SPI STREAM DONE tid='+tid+b' bytes=3393986 crc32=6abe20cd' in p
    assert all(b'SPI BOOT SYNC PASS tid='+tid in d for d in (h,p))
    assert not re.search(rb'FIRST_FAULT|SPI11 (STOP|FAIL)|SPI DMA fail|RECEIVE -|RX_RELOAD_TIMEOUT|SPI11 DMA fail|ror=1|tur=1|RESYNC required|P4R7 IDLE ret=|SPI HTTPS',h+p)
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
def report(folder):
    d=parse(*[(folder/name).read_bytes() for name in ('COM4.log','COM6.log')])
    print({k:v for k,v in d.items() if k not in ('rows','irqs','tasks','hits')})
    print('TASK',d['tasks'],'IRQ',d['irqs'],'HIT',d['hits'])
    for j,n,cy,peak,frame,slow,slowcy in d['rows']:
        print(STAGES[j],round(cy/32000,3),'ms peak',round(peak/32,2),'us frame',frame,'slow',slow,round(slowcy/32000,3),'ms')
    return d
if __name__=='__main__':
    for folder in sys.argv[1:]:report(Path(folder))
