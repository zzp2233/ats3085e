"""Execute linked V7 pump209 under Unicorn. Only 127.0.0.1 is reachable."""
from pathlib import Path
import socket,struct,sys,threading,hashlib
from elftools.elf.elffile import ELFFile
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'.local/epd_testlib'))
from unicorn import Uc,UC_ARCH_ARM,UC_MODE_THUMB,UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0 as R,UC_ARM_REG_LR as LR,UC_ARM_REG_SP as SP,UC_ARM_REG_PC as PC
from receiver import REMOTE,serve,generation,N,data,SHA,M
def execute(elf,c,fault=''):
    cpu=Uc(UC_ARCH_ARM,UC_MODE_THUMB)
    for addr in (0x7e040000,0x80300000,0x81000000):cpu.mem_map(addr,0x100000)
    with elf.open('rb') as f:
        e=ELFFile(f)
        sy={s.name:s['st_value'] for s in e.get_section_by_name('.symtab').iter_symbols()}
        for seg in e.iter_segments():
            if seg['p_type']=='PT_LOAD' and seg['p_filesz']:cpu.mem_write(seg['p_vaddr'],seg.data())
    def put(addr,v):cpu.mem_write(addr,struct.pack('<I',v))
    def rd(addr):return struct.unpack('<I',cpu.mem_read(addr,4))[0]
    run=37;i=c['id'];g=generation(run,i);buf=0x81001000;flow=sy['flow']
    direct=c['name']=='wanDirect'
    cap=48000 if direct else 9600
    start=0xfffffffe
    results=[]
    def receive():
        with listener.accept()[0] as peer:
            try:results.append(serve(peer,c,run))
            except EOFError:results.append('short')
    with socket.socket() as listener,socket.socket() as client:
        listener.bind(('127.0.0.1',0));listener.listen(1);listener.settimeout(4)
        endpoint=listener.getsockname()
        client.settimeout(4)
        for k,v in enumerate([sy['plan']+(i-1)*40,buf,buf+cap,cap,g,endpoint[1],start]):put(flow+4*k,v)
        for idx in (33,37):put(flow+4*idx,1)
        put(sy['ui'],i);put(sy['remote_ip'],0x7f000001)
        if not direct:
            source=data(N)
            cpu.mem_write(buf,source[:cap]);put(flow+23*4,cap)
        calls=again=closed=total=0
        def hook(u,addr,size,name):
            nonlocal calls,again,closed,total
            a,b,n=[u.reg_read(R+j) for j in range(3)]
            result=0
            if name=='OsaSemaphoreAcquire':
                if closed:u.emu_stop();return
            elif name=='OsaGetTicks':result=(start+total//1000)&0xffffffff
            elif name=='socket':result=3
            elif name=='connect':
                assert bytes(u.mem_read(b+2,6))==struct.pack('!HI',endpoint[1],0x7f000001)
                client.connect(endpoint)
            elif name=='select':result=1
            elif name=='um_get_soc_errno':result=11
            elif name=='send':
                calls+=1
                if calls==2:again+=1;result=-1
                elif calls==3 and fault=='zero':result=0
                else:
                    part=bytes(u.mem_read(b,min(n,4000)))
                    result=client.send(part)
                    if calls>1:
                        total+=result
                        if not direct:
                            old=rd(flow+23*4)
                            new=min(old+result,N)
                            u.mem_write(buf+old%cap,source[old:new])
                            put(flow+23*4,new)
            elif name=='recv':
                block=client.recv(min(n,4))
                if n==8 and fault=='wrong_tid':block=bytes(4)
                u.mem_write(b,block);result=len(block)
            elif name=='closesocket':client.close();closed+=1
            u.reg_write(R,result&0xffffffff);u.reg_write(PC,u.reg_read(LR))
        for name in 'OsaSemaphoreAcquire OsaGetTicks socket ioctlsocket connect getsockopt select um_get_soc_errno send recv closesocket'.split():
            pc=sy[name]&~1
            cpu.hook_add(UC_HOOK_CODE,hook,name,begin=pc,end=pc)
        t=threading.Thread(target=receive,daemon=True);t.start()
        cpu.reg_write(SP,0x810fe000)
        try:cpu.emu_start(sy['pump209']|1,0x810ff000,timeout=16000000,count=6000000)
        except Exception:
            print('PC',hex(cpu.reg_read(PC)),hex(cpu.reg_read(LR)),calls,total);raise
        t.join(5)
        err=struct.unpack('<i',cpu.mem_read(flow+39*4,4))[0]
        print('V7 ELF',c['name'],fault or 'full','calls',calls,'bytes',total,'error',err,'close',closed,flush=True)
        assert closed==1 and again==1 and rd(flow+36*4)==1
        assert err=={'':0,'wrong_tid':-58,'zero':-56}[fault]
        if fault!='zero':assert results[0]['sha256']==SHA and total==N
        assert rd(flow+26*4)==(0 if fault else N)

if __name__=='__main__':
    elf=Path(sys.argv[1])
    for f in ('','wrong_tid','zero'):execute(elf,REMOTE[1],f)
    execute(elf,REMOTE[2])
