"""Read saved UART bytes only. One software reset and one START_SHORT per log pair."""
import csv,re,statistics,sys
from pathlib import Path
PREFIX='P4_V2_0_R10_V2.0.5_'
ORDER='ABBABAAB'
TAG={'A':b'P4R9 RX precheck=32 full=512 slots=10',
     'B':b'P4R10 RX precheck=32 full=512 slots=10 unpack=4'}
FAULT=rb'FIRST_FAULT|SPI11 (STOP|FAIL)|SPI DMA fail|RECEIVE -|RX_RELOAD_TIMEOUT|SPI11 DMA fail|ror=1|tur=1|RESYNC required|P4R7 IDLE ret='

def require(ok,why):
    if not ok: raise ValueError(why)

def one(expr,buf):
    matches=re.findall(expr,buf)
    require(len(matches)==1,(expr,len(matches)))
    return matches[0]

def sample(h,p,mode):
    start=p.rfind(b'P4TAB SCTLR=',0,p.rfind(TAG[mode]))
    require(start>=0 and TAG[mode] in p,'missing peer startup')
    while True:
        prev=p.rfind(b'P4TAB SCTLR=',0,start)
        if prev<0 or b'SPI BOOT SYNC V2 ready' in p[prev:start]:break
        start=prev
    old,p=p[:start],p[start:]
    require(h.count(b'1.00_2612252224')>=1 and b'launcher enter' in h,'R8 host')
    for k in (TAG[mode],b'P4R8 TIME tick_ms=5 deferred=1',b'P4R7 IDLE guard=',b'PASS why=ok',
              b'want=B AES tables=HEAP',b'SPI DMA READY',b'SPI11 DESC_MEMTEST PASS channels=29,30',
              b'SPI BOOT SYNC V2 ready'):
        require(k in p,k)
    require(re.search(rb'P4 PACK layout [^\r\n]+ok=1',p),'DMA layout')
    require(not re.search(FAULT,h+p) and b'SPI HTTPS' not in p,'fault or HTTPS in trial')
    require(h.count(b'P4 PACK SHORT tid=')==p.count(b'SPI STREAM DONE tid=')==1,'one run required')
    tid=one(rb'P4 PACK SHORT tid=(\d+) hz=8000000 bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd ret=0 PASS',h)
    for buf in (h,p):one(rb'SPI BOOT SYNC PASS tid='+tid+rb'\b',buf)
    one(rb'P4 FILE10 CLOCK tid='+tid+rb' req=8000000 data_hosc=8000000 data_reg=00000003 pair_hosc=4000000 pair_reg=00000007 ret=0',h)
    one(rb'P4 FILE10 PUT tid='+tid+rb' hz=8000000 mode=3 credits=707 invalid=0 ret=0',h)
    one(rb'SPI STREAM DONE tid='+tid+rb' bytes=3393986 crc32=6abe20cd writes=\d+',p)
    one(rb'P4 PACK TIME tid='+tid+rb' batches=707 ',p)
    groups=re.findall(rb'P4 PACK tid='+tid+rb' first=(\d+) checked=(\d+) bad=0 ret=0',p)
    require([(int(i),int(n)) for i,n in groups]==[(100*i,min(707,10*i+10)) for i in range(71)],'group rows')
    require(p.count(b'P4 PACK DMA rx_rem=512 tx_rem=488 ror=0 tur=0')==71,'DMA rows')
    require(len(re.findall(rb'SPI DMA PACK_LAST rx_rem=1024 .*?ror=0 tur=0',p))==71,'boundary')
    ms=int(one(rb'P4R8 LOCAL tid='+tid+rb' mode=ready ms=(\d+) groups=71 skip=70 ret=0',h))
    inner=one(rb'P4R8 INNER tid='+tid+rb' burst=0 n=636 nor=(\d+) prep=(\d+) ready=(\d+) dma=(\d+) max=(\d+)',h)
    return [mode,tid.decode(),ms,*map(int,inner),old.count(b'SPI11 STOP'),old.count(b'P4R7 IDLE ret=')]

def compare(rows):
    require(''.join(r[0] for r in rows)==ORDER,'order')
    gains=[]
    for i in (0,4):
        group=rows[i:i+4]
        for m in 'AB':
            v=[r[2] for r in group if r[0]==m]
            print(i//4+1,m,'ms',v,'mean',statistics.mean(v),'range',max(v)-min(v))
        gains.append(statistics.mean(r[2] for r in group if r[0]=='A')-
                     statistics.mean(r[2] for r in group if r[0]=='B'))
    print('A minus B ms',gains)
    print('Review timing and reset evidence before any PUT' if min(gains)>0 else 'STOP: no consistent benefit')
    return gains

if __name__=='__main__':
    folder=Path(sys.argv[1])
    rows=[]
    for i,m in enumerate(ORDER,1):
        name=PREFIX+f'L{i:02}_{m}'
        rows.append(sample(*[(folder/(name+'_'+p+'.log')).read_bytes() for p in ('COM4','COM6')],m))
    with (folder/(PREFIX+'offline.csv')).open('x',newline='') as f:
        w=csv.writer(f)
        w.writerow('run mode tid ms inner_nor_us inner_prep_us inner_ready_us inner_dma_us inner_max_us old_stop old_short'.split())
        for i,row in enumerate(rows,1):w.writerow([i,*row])
    compare(rows)
