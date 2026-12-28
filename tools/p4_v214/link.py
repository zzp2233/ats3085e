"""Execute L30 TLS, SPI and stream code. No device, RTOS or time measurements."""
import io,struct,sys,re,hashlib
from pathlib import Path
from types import SimpleNamespace
T=Path(__file__).resolve().parent
sys.path[:0]=[str(T.parent/'p4_v212'),str(T.parent/'p4_v211')]
import offline as api
from wiretest import Board,R,PC,SP,LR,UC_HOOK_CODE,U32
if not __debug__: raise SystemExit('assertions required')
sys.addaudithook(api.deny_network)
args=sys.argv[1:]
bad=args[2] if len(args)>2 else ''
for path in args[:2]:
    print('ELF',path,hashlib.sha256(Path(path).read_bytes()).hexdigest(),flush=True)

class Master(api.Device):
    tick=100
    case=fail=''
    max_req=bulk=waits=0
    calls=set()
    def hook(self,u,pc,size,op):
        if op=='aes_cypher':
            assert not lease
            p=self.s['hw']+24
            grants,frees,mask=self.words_at(p,3)
            u.mem_write(p,api.pack(grants+2,frees+2,mask|9))
        if op in ('z_impl_k_uptime_ticks','z_impl_k_uptime_get','sys_clock_tick_get','z_tick_get'):
            u.reg_write(R,self.tick)
            u.reg_write(R+1,0)
            u.reg_write(PC,u.reg_read(LR))
            return
        if op=='z_impl_k_sleep':
            self.tick+=u.reg_read(R)-1
        if op=='sys_clock_cycle_get_32':
            u.reg_write(R,self.tick*32000)
            u.reg_write(PC,u.reg_read(LR))
            return
        return super().hook(u,pc,size,op)

a=Master(Path(args[0]),SimpleNamespace(stdout=io.BytesIO(bytes(8))))
a.cpu=a.u
a.hookfn=Board.hook.__get__(a)
def copystr(cpu):
    dst,src,n=[cpu.reg_read(R+j) for j in range(3)]
    cpu.mem_write(dst,bytes(cpu.mem_read(src,n)).split(b'\0')[0].ljust(n,b'\0'))
    return dst
a.hookfn('strncpy',copystr)
def fmt214(cpu):
    dst,cap,fmt,first=[cpu.reg_read(R+j) for j in range(4)]
    fmt=bytes(cpu.mem_read(fmt,192)).split(b'\0')[0]
    params=[first]+list(struct.unpack('<4I',cpu.mem_read(cpu.reg_read(SP),16)))
    data=fmt%tuple(params[:fmt.count(b'%')])
    assert len(data)<cap
    cpu.mem_write(dst,data+b'\0')
    return len(data)
a.hookfn('snprintk',fmt214)
u=Board(Path(args[1]),False)
c=u.cpu
c.mem_map(0xd401c000,4096)
u.var('p4_file10_tail',0x81004000)
u.var('boot214',71)
for key in ('lc_stable_boundary ld_alias_conflict ld_cache_clean ld_cache_invalidate '
            'ld_ready_publish lc_stop_ack.constprop.0 lc_reset_ssp lc_load '
            'lc_arm lc_fault_mode lc_profile_now ld_wake_stop ld_release boundary214.constprop.0').split():
    u.hook(key,0)
u.hook('lc_guards',1)
u.hook('um_get_memory_free_size',900000)
u.hook('um_get_min_memory_free_size',870000)
u.hook('OsaGetTicks',lambda cpu:(0xffffff00+a.tick//5)&0xffffffff)
def task(cpu):
    cpu.mem_write(cpu.reg_read(R+1),api.pack(0,0,0xefefefef,0,cpu.reg_read(SP),0x810ee000,0x810effff,8192))
    return 0
c.mem_write(0x810ee000,b'\xef'*8192)
u.hook('OsaGetTaskInfo',task)
live=[]
def alloc(cpu):
    size=cpu.reg_read(R)
    assert size==18340 and not live,size
    live.append(0x81010000)
    cpu.mem_write(live[0]-4,b'WALL'+bytes(size)+b'WALL')
    return live[0]
def release(cpu):
    assert cpu.reg_read(R)==live[0]
    assert not any(c.mem_read(live[0],18340))
    assert c.mem_read(live[0]-4,4)==c.mem_read(live.pop()+18340,4)==b'WALL'
    return 0
u.hook('malloc',alloc)
u.hook('free',release)

def trace(cpu):
    fmt=bytes(cpu.mem_read(cpu.reg_read(R),256)).split(b'\0')[0].decode()
    assert fmt.startswith('P4V214')
    words=[cpu.reg_read(R+i) for i in range(1,4)]+list(struct.unpack('<16I',cpu.mem_read(cpu.reg_read(SP),64)))
    values=[]
    for j,k in enumerate(re.findall('%([ud])',fmt)):
        v=words[j]
        values.append(v-2**32 if k=='d' and v>=2**31 else v)
    print((fmt%tuple(values)).strip(),flush=True)
    return 0
u.hook('um_uart_print',trace)
a.hookfn('printk',trace)
def snapshot(cpu):
    rx,src,dst,rc=struct.unpack('<4I',cpu.mem_read(u.s['lc_rx_desc'],16))
    tx,ts,td,tc=struct.unpack('<4I',cpu.mem_read(u.s['p4_packed_tx_desc'],16))
    cpu.mem_write(cpu.reg_read(R),struct.pack('<17I',0,0,rc,tc-64,0,0,0,0,0,src,dst,ts+64,td,0,0,rx,tx))
    return 0
u.hook('lc_snapshot',snapshot)
grantpc=u.s['grant214.constprop.0']&~1
c.hook_add(UC_HOOK_CODE,lambda cpu,*args:cpu.emu_stop(),None,begin=grantpc,end=grantpc)
slots=[]
half=None
ending=False
lease=True
count=0
fault=False
def resume(start):
    global slots,fault
    c.emu_start(start|1,0x810ff000,count=5000000)
    if c.reg_read(PC)==grantpc:
        slots=list(range(10))
    else:
        assert c.reg_read(PC)==0x810ff000
        result=c.reg_read(R)
        if bad=='slot' and result==2**32-217:
            fault=True
        else:
            assert result==int(ending),(a.words('id',1),hex(result))

def exchange(cpu):
    global half,ending,count,lease,fault
    p=bytes(cpu.mem_read(cpu.reg_read(R+1),512))
    assert lease
    count+=1
    a.tick+=1
    if slots:
        reply=bytes(c.mem_read(u.s['p4_packed_tx']+64,1024)[::2])
        slot=slots.pop(0)
        buf=bytearray([0x5a]*1152)
        buf[64:1088:2]=p
        if not slot and bad=='slot': buf[96]^=1
        c.mem_write(u.s['p4_packed_rx']+slot*1152,bytes(buf))
        if not slots:
            c.reg_write(R,0)
            resume(c.reg_read(LR))
            if fault:return -5
    else:
        reply=bytes(c.mem_read(u.s['lc_tx1']+64,512))
        if half is None:
            half=p
        else:
            assert half==p
            half=None
            ending=p[2]==104 and a.words('id',1)==(0,) and a.words('passed',1)==(32,)
            for name in ('ld_rx','lc_rx1'):
                c.mem_write(u.s[name]+64,p)
            c.reg_write(SP,0x810f0000)
            c.reg_write(LR,0x810ff001)
            resume(u.s['pair214'])
            if bad=='answer' and p[2]==104 and int.from_bytes(reply[60:64],'little'):
                import binascii
                r=bytearray(reply)
                r[108]^=1
                r[510:]=struct.pack('<H',binascii.crc_hqx(r[:468],65535))
                reply=bytes(r)
                fault=True
    cpu.mem_write(cpu.reg_read(R+2),reply)
    return 0

def park(cpu):
    global lease
    assert not slots and half is None and bool(cpu.reg_read(R))==lease
    lease=not lease
    return 16
a.hookfn('p209_spi_mask',lambda cpu:24 if lease else 0)
a.hookfn('p209_tx_park',park)
a.hookfn('spi_acts_spi2_circular_transfer',exchange)
for name in ('token','rate','boot'):a.hookfn(name,0)
a.hookfn('spare214',1600)
a.u.mem_write(a.s['run'],U32(39))
try:
    rc=a.call('suite')
finally:
    print('VM state',a.words('id',1),a.words('req',11),'frames',count,'heap',live,'max_req',a.max_req,flush=True)
if bad:
    assert fault and rc and a.words('passed',1)==(0,) and a.words('broken',1)==(1,)
    assert not any(a.u.mem_read(a.s['arena'],81928))
    print('PASS rejected',bad,'first error',a.words('last_error',1))
else:
    assert not rc and not live and ending and not slots and half is None and lease,rc
    for key in ('arena','peer','batch','job','put_stack','blocks','counters'):
        assert not any(a.u.mem_read(a.s[key],a.sizes[key])),key
    print('PASS dual ARM, simulated DMA, AES, entropy, OS, stack queries, clocks. No physical evidence.')
