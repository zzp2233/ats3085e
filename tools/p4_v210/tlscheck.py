"""Exercise linked local trust and first TLS record, no board I/O.
Unicorn uses synthetic entropy and software AES. No throughput measurement.
"""
from wiretest import Board,Path,sys,R,PC
import random
def test(elf):
    a=Board(elf,True)
    c=a.cpu
    a.hook('memset',lambda c:c.mem_write(c.reg_read(R),bytes([c.reg_read(R+1)&255])*c.reg_read(R+2)) or c.reg_read(R))
    a.hook('memcpy',lambda c:c.mem_write(c.reg_read(R),bytes(c.mem_read(c.reg_read(R+1),c.reg_read(R+2)))) or c.reg_read(R))
    a.hook('memmove',lambda c:c.mem_write(c.reg_read(R),bytes(c.mem_read(c.reg_read(R+1),c.reg_read(R+2)))) or c.reg_read(R))
    a.hook('strlen',lambda c:c.mem_read(c.reg_read(R),4096).index(0))
    def compare(c):
        n=c.reg_read(R+2)
        x,y=[c.mem_read(c.reg_read(R+i),n) for i in (0,1)]
        return int(x>y)-int(x<y)
    a.hook('memcmp',compare)
    a.hook('strncmp',compare)
    def find(c):
        ptr=c.reg_read(R)
        p=c.mem_read(ptr,1024).split(b'\0')[0].find(bytes([c.reg_read(R+1)&255]))
        return 0 if p<0 else ptr+p
    a.hook('strchr',find)
    def copystr(c):
        n=c.reg_read(R+2)
        c.mem_write(c.reg_read(R),bytes(c.mem_read(c.reg_read(R+1),n)).split(b'\0')[0].ljust(n,b'\0'))
        return c.reg_read(R)
    a.hook('strncpy',copystr)
    heap=0x81010000
    def allocate(c):
        nonlocal heap
        addr=heap
        heap+=(c.reg_read(R+1)+7)&~7
        assert heap<0x81050000
        return addr
    a.hook('_malloc_r',allocate)
    a.hook('_free_r',0)
    rnd=random.Random(26)
    ticks=0
    def clock(_):
        nonlocal ticks
        ticks+=32
        return ticks
    a.hook('p208_seed',lambda u:u.mem_write(u.reg_read(R+1),rnd.randbytes(u.reg_read(R+2))) or 0)
    a.hook('p208_check',0)
    a.hook('sys_clock_cycle_get_32',clock)
    a.hook('z_impl_k_uptime_ticks',0)
    a.hook('p210_begin_stream',0)
    a.hook('p208_backend',0)
    observed=[]
    def record(u):
        assert u.reg_read(R+1)==4125 and bytes(u.mem_read(u.reg_read(R),3))==bytes([23,3,3])
        observed.append(True)
        u.emu_stop()
        return 0
    a.hook('p210_record',record)
    assert a.call('p208_arena_init')==0
    rc=a.call('p208_session',1)
    assert rc==0,rc
    assert a.call('p208_arena_clean')==0
    print('wrong hostname rejected, arena returned',flush=True)
    c.mem_write(a.s['perf'],bytes(80))
    try:rc=a.call('p208_session',3)
    except AssertionError:
        assert observed
        print('trusted fresh chain and first record PASS')
    else:raise RuntimeError(rc)
if __name__=='__main__':test(Path(sys.argv[1]))
