"""Connect both linked ARM images at the 512-byte boundary. No hardware I/O."""
import binascii,struct,sys,hashlib
from emulate import Uc,UC_ARCH_ARM,UC_MODE_THUMB,UC_HOOK_CODE,PC,LR,SP,R,ELFFile
from unicorn import UC_MODE_MCLASS
from pathlib import Path
from receiver import generation,PAIR
U32=lambda n:struct.pack('<I',n)
def crc(p):return struct.pack('<H',binascii.crc_hqx(p,65535))
class Board:
    def __init__(self,path,ats):
        self.ats=ats
        self.cpu=c=Uc(UC_ARCH_ARM,UC_MODE_THUMB|(UC_MODE_MCLASS if ats else 0))
        for addr in ((0x10000000,0x2ff00000) if ats else (0x7e000000,0x80300000)):c.mem_map(addr,0x200000)
        c.mem_map(0x81000000,0x100000)
        self.s={}
        with path.open('rb') as f:
            e=ELFFile(f)
            for x in e.get_section_by_name('.symtab').iter_symbols():
                if x['st_value'] and (x.name not in self.s or x.name in ('tx','rx') and x['st_size']==512):
                    self.s[x.name]=x['st_value']
            for seg in e.iter_segments():
                if seg['p_type']=='PT_LOAD' and seg['p_filesz']:c.mem_write(seg['p_vaddr'],seg.data())
    def hook(self,name,fn):
        pc=self.s[name]&~1
        def cb(u,a,size,_):
            ret=fn(u) if callable(fn) else fn
            u.reg_write(R,ret&0xffffffff);u.reg_write(PC,u.reg_read(LR))
        self.cpu.hook_add(UC_HOOK_CODE,cb,None,begin=pc,end=pc)
    def call(self,name,*args):
        c=self.cpu
        c.reg_write(SP,0x810f0000);c.reg_write(LR,0x810ff001)
        for i,v in enumerate(args):c.reg_write(R+i,v)
        try:c.emu_start(self.s[name]|1,0x810ff000,count=1000000)
        except Exception:
            print(name,hex(c.reg_read(PC)),hex(c.reg_read(LR)));raise
        assert c.reg_read(PC)==0x810ff000
        return struct.unpack('<i',U32(c.reg_read(R)))[0]
    def var(self,k,v):self.cpu.mem_write(self.s[k],U32(v))

def main(aelf,uelf,out):
    a=Board(aelf,True);u=Board(uelf,False)
    for name in 'lc_stable_boundary ld_alias_conflict ld_cache_clean ld_cache_invalidate ld_ready_publish um_uart_print malloc OsaSemaphoreAcquire OsaSemaphoreRelease'.split():u.hook(name,0)
    u.hook('lc_guards',1);u.hook('OsaGetTicks',100)
    a.hook('token',0);a.hook('sys_clock_cycle_get_32',320)
    a.hook('memset',lambda c:c.mem_write(c.reg_read(R),bytes([c.reg_read(R+1)])*c.reg_read(R+2)) or c.reg_read(R))
    a.hook('memcpy',lambda c:c.mem_write(c.reg_read(R),bytes(c.mem_read(c.reg_read(R+1),c.reg_read(R+2)))) or c.reg_read(R))
    frames=[]
    def pair(p):
        for slot in ('ld_rx','lc_rx1'):u.cpu.mem_write(u.s[slot]+64,p)
        return u.call('pair209')
    def transfer(c):
        frame=bytes(c.mem_read(c.reg_read(R),512))
        frames.append(frame)
        if not len(frames)%2:
            assert frame==frames[-2]
            c.mem_write(a.s['rx'],bytes(u.cpu.mem_read(u.s['lc_tx1']+64,512)))
            ret=pair(frame)
            assert ret==0,(ret,frame[:32].hex())
        return 0
    a.hook('transfer',transfer)
    a.var('run',39);u.var('boot209',77)
    assert a.call('invoke',96,480,10,0x2090007)==0
    cap=frames[0]
    assert len(frames)==4 and cap[2]==96 and frames[2][2]==104 and crc(cap[:76])==cap[510:]
    assert struct.unpack_from('<15I',cap,16)==(PAIR,209,39,0,0,1,96,0,480,10,0,0,0,0,0x2090007)
    reply=bytes(a.cpu.mem_read(a.s['rx'],512))
    assert reply[2]==106 and crc(reply[:480])==reply[510:]
    assert struct.unpack_from('<I',reply,16+10*4)[0]==9600
    assert pair(frames[2])==0 and pair(cap)==0
    for pos in (0,1,3,7,30,510):
        bad=bytearray(cap);bad[pos]^=1
        assert pair(bytes(bad))==-72
    for pos in (16,20):
        bad=bytearray(cap);bad[pos]^=1;bad[510:]=crc(bad[:76])
        assert pair(bytes(bad))<0
    a.var('gen',generation(39,1));a.var('id',1);a.var('window',2);a.var('seq',0)
    assert a.call('invoke',97,0,0,0)==0
    answer=bytes(a.cpu.mem_read(a.s['a'],464))
    assert struct.unpack_from('<i',answer,100)[0]==-12 and struct.unpack_from('<I',answer,56)[0]==1
    a.var('gen',generation(39,1)^1)
    assert a.call('invoke',98,0,0,0)==0
    assert struct.unpack('<i',a.cpu.mem_read(a.s['a']+100,4))[0]==-33
    a.var('gen',generation(39,1));assert a.call('invoke',100,0,0,0)==0
    print('ELF PAIR OK: ATS invoke -> UMA pair209 -> ATS ACK; FETCH replay, CRC, version, malloc failure, stale generation, cancel')
    out.write_text('\n'.join(n+' '+hashlib.sha256(b).hexdigest()+' '+b.hex() for n,b in [('CAP',cap),('FETCH',frames[2]),('REPLY',reply)])+'\n')
if __name__=='__main__':main(*map(Path,sys.argv[1:]))
