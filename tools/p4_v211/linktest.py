"""Drive both ARM ELFs at PAIR and packed DMA boundaries. No physical I/O.
Clock, leases, TLS record bytes, DMA, cache and RTOS are simulated. Neither
overlap nor throughput can be inferred from this functional test.
"""
import sys, struct, zlib
from pathlib import Path
from wiretest import Board, U32, R, LR, PC, SP, UC_HOOK_CODE, M, generation

a=Board(Path(sys.argv[1]),True)
u=Board(Path(sys.argv[2]),False)
c=u.cpu
c.mem_map(0xd401c000,4096)
u.var('p4_file10_tail',0x81004000)
u.var('boot211',71)
for key in ('lc_stable_boundary ld_alias_conflict ld_cache_clean ld_cache_invalidate '
            'ld_ready_publish um_uart_print lc_stop_ack.constprop.0 lc_reset_ssp lc_load '
            'lc_arm lc_fault_mode lc_profile_now um_get_memory_free_size um_get_min_memory_free_size '
            'ld_wake_stop ld_release boundary211').split():
    u.hook(key,0)
u.hook('lc_guards',1)
u.hook('OsaGetTaskInfo',1)
tick=0xffffff00
u.hook('OsaGetTicks',lambda cpu:tick)
live=[]
def alloc(cpu):
    assert cpu.reg_read(R)==9600 and not live
    live.append(0x81010000)
    cpu.mem_write(live[0]-4,b'WALL'+bytes(9600)+b'WALL')
    return live[0]
def release(cpu):
    assert cpu.reg_read(R)==live[0]
    assert c.mem_read(live[0]-4,4)==c.mem_read(live.pop()+9600,4)==b'WALL'
    return 0
u.hook('malloc',alloc)
u.hook('free',release)

def snapshot(cpu):
    rx,src,dst,rc=struct.unpack('<4I',cpu.mem_read(u.s['lc_rx_desc'],16))
    tx,ts,td,tc=struct.unpack('<4I',cpu.mem_read(u.s['p4_packed_tx_desc'],16))
    cpu.mem_write(cpu.reg_read(R),struct.pack('<17I',0,0,rc,tc-64,0,0,0,0,0,src,dst,ts+64,td,0,0,rx,tx))
    return 0
u.hook('lc_snapshot',snapshot)
# Suspend the peer on each physical grant. Resume only after every slot
# has been filled from bytes emitted by the host, including the SEAL.
grantpc=u.s['grant211']&~1
c.hook_add(UC_HOOK_CODE,lambda cpu,*args:cpu.emu_stop(),None,begin=grantpc,end=grantpc)
slots=[]
half=None
def resume(start):
    global slots
    c.emu_start(start|1,0x810ff000,count=5000000)
    if c.reg_read(PC)==grantpc:
        slots=[9] if c.reg_read(R+1)&0x40000000 else list(range(9 if c.reg_read(R) else 10))
    else:
        assert c.reg_read(PC)==0x810ff000 and c.reg_read(R)==int(ending and not slots), (i,hex(c.reg_read(PC)),hex(c.reg_read(R)))

flight=None
lease=True
ending=False
def exchange(cpu):
    global tick,half,flight,ending
    p=bytes(cpu.mem_read(cpu.reg_read(R+1),512))
    phase=cpu.reg_read(R+3)
    assert lease
    if phase==1:
        assert flight is None and slots
        flight=p
        return 0
    if phase==2:
        assert p==flight
        flight=None
    else:
        assert phase==0 and flight is None
    if slots:
        reply=bytes(c.mem_read(u.s['p4_packed_tx']+64,1024)[::2])
        slot=slots.pop(0)
        buf=bytearray([0x5a]*1152)
        buf[64:1088:2]=p
        c.mem_write(u.s['p4_packed_rx']+slot*1152,bytes(buf))
        if not slots:
            c.reg_write(R,0)
            resume(c.reg_read(LR))
    else:
        reply=bytes(c.mem_read(u.s['lc_tx1']+64,512))
        if half is None:
            half=p
        else:
            assert half==p
            half=None
            tick+=1
            ending=p[2]==104 and read("id")==0 and read("passed")==20
            for name in ('ld_rx','lc_rx1'):
                c.mem_write(u.s[name]+64,p)
            c.reg_write(SP,0x810f0000)
            c.reg_write(LR,0x810ff001)
            resume(u.s['pair211'])
    cpu.mem_write(cpu.reg_read(R+2),reply)
    return 0

def park(cpu):
    global lease
    assert flight is None and bool(cpu.reg_read(R))==lease
    lease=not lease
    return 16
a.hook('p209_spi_mask',lambda cpu:24 if lease else 0)
a.hook('p209_tx_park',park)
a.hook('p211_dma',exchange)
a.hook('p211_remaining',lambda cpu:next(rem))
for key in ('token','rate','p208_check','z_impl_k_uptime_ticks'):
    a.hook(key,0)
a.hook('sys_clock_cycle_get_32',lambda cpu:tick*32)
a.hook('memset',lambda cpu:cpu.mem_write(cpu.reg_read(R),bytes([cpu.reg_read(R+1)&255])*cpu.reg_read(R+2)) or cpu.reg_read(R))
a.hook('memcpy',lambda cpu:cpu.mem_write(cpu.reg_read(R),bytes(cpu.mem_read(cpu.reg_read(R+1),cpu.reg_read(R+2)))) or cpu.reg_read(R))
def read(key,idx=0):
    return struct.unpack('<I',a.cpu.mem_read(a.s[key]+4*idx,4))[0]
def call(key,*args,expect=0):
    rc=a.call(key,*args)
    assert rc==expect,(i,key,args,rc)
def setup(i,mode):
    for k,v in dict(id=i,gen=generation(39,i) if i else 0,mode=mode,seq=0).items():
        a.var(k,v)
i=0
a.var('run',39)
call('invoke',96,480,10,0x2110013)
if '--tls' in sys.argv:
    u.var('served211',14)
for case in M['cases']:
    if '--tls' in sys.argv and case['id']!=15:continue
    i=case['id']
    setup(i,case['mode'])
    a.var('test',a.s['plan']+32*(i-1))
    a.cpu.mem_write(a.s['b'],bytes(376))
    parallel=case['name'] in ('tls1','tls2')
    a.cpu.mem_write(a.s['b']+23*4,U32(parallel))
    for op in (97,98):
        call('invoke',op,0,0,int(op==98))
        call('inspect')
    if case['fault']=='STALE':
        a.var('gen',read('gen')^1)
        call('invoke',98,0,0,0)
        assert read('a',17)==2**32-33
        a.var('gen',read('gen')^1)
    tls=case['tls']
    if tls:
        a.var('parks',0)
        a.var('restores',0)
        call('switch211',1)
    if '--tls' in sys.argv:
        from tlscheck import test
        from itertools import cycle
        rem=cycle(range(500,50,-50))
        test(None,a)
        call('p211_join')
        assert read('b',2)==18240 and read('b',32)==read('b',33)==20
        print('PASS actual mbedTLS GCM -> split SPI -> linked V7, two sealed windows. AES peripheral replaced by EVP.')
        sys.exit(0)
    seed=0 if case['up']==3393986 else 17*i
    block=bytes((seed+k)&255 for k in range(48000))
    data=(block*(1+case['up']//48000))[:case['up']]
    cancel=case['fault']=='EXPIRE'
    stride=4125 if tls else 4096
    for index,off in enumerate(range(0,len(data),stride)):
        buf=data[off:off+stride]
        if tls:
            a.cpu.mem_write(a.s['perf']+12,U32(index))
            for j in range(0,len(buf)-29,1024):
                assert not lease and not flight
                rem=iter([500,300,80])
                call('p211_launch')
                a.call('p211_sample')
                call('p211_join')
            buf=b'\x17\x03\x03'+buf[3:]
        a.cpu.mem_write(0x81050000,buf)
        call('p211_record',0x81050000,len(buf),expect=-21 if cancel and off==8192 else 0)
        if cancel and off==8192:break
    if tls:call('switch211',0)
    if not cancel:
        call('invoke',98,0,0,0)
        call('inspect')
        assert read('a',12)==1
    if tls:
        data=b''.join(b'\x17\x03\x03'+data[k+3:k+stride] for k in range(0,len(data),stride))
    if cancel:data=data[:9600]
    assert read('b',2)==len(data) and read('b',4)==zlib.crc32(data)
    assert read('b',32)==read('b',33)==2975*parallel and read('b',27)==8190*parallel
    assert read('a',15)==int(case['fault'] not in ('NONE','DROP'))
    pairs=read('b',11)
    assert pairs==struct.unpack('<I',c.mem_read(u.s['job211']+25*4,4))[0],(i,pairs)
    if tls:assert read('parks')==read('restores')==376+3349*parallel
    call('invoke',101,0,0,0)
    assert not read('a',17) and read('a',12) and not live and not slots and lease and flight is None
    print('OK',i,case['name'],len(data),'starts',read('b',32),'high',read('b',27),flush=True)
setup(0,0)
# Last FETCH releases the slave. No transaction can follow it.
a.var('passed',20)
ending=False
# Let the callback recognize the END FETCH specifically.
call('invoke',102,20,0,0)
assert read('a',17)==0
print('PASS 20 cases, linked host and peer, synthetic record bytes, no timing claims')
