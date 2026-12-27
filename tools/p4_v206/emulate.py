"""Synthetic MemoryBIO peer for linked ARM code. No sockets or board keys."""
from build import E,A
from elftools.elf.elffile import ELFFile
import ssl,os,time,tempfile,subprocess,struct,json,sys,importlib.util,socket
from unicorn import Uc,UC_ARCH_ARM,UC_MODE_THUMB,UC_MODE_MCLASS,UC_HOOK_CODE
from unicorn.arm_const import *
from pathlib import Path
OPENSSL=Path('C:/Actions/ZEPHYR_SDK/1.10/Git/usr/bin/openssl.exe')
def target(name):
    return sorted(d for d in (E/'tmp').glob(name+'_*') if (d/'zephyr/zephyr.elf').exists())[-1]
def fixture(root,algo,chain=False):
    def openssl(s):
        subprocess.run([str(OPENSSL)]+s.split(),cwd=root,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
    (root/'ca.cnf').write_text('[req]\ndistinguished_name=d\n[d]\n[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n[leaf]\nbasicConstraints=CA:FALSE\nsubjectAltName=DNS:offline.invalid\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n')
    key='rsa:2048' if algo=='RSA' else 'ec -pkeyopt ec_paramgen_curve:prime256v1'
    openssl('req -config ca.cnf -new -x509 -extensions ca -nodes -days 2 -subj /CN=Evaluation -newkey '+key+' -keyout ca.tmp -out root.pem')
    openssl('req -config ca.cnf -new -nodes -subj /CN=offline.invalid -newkey '+key+' -keyout leaf.tmp -out req.tmp')
    if chain:
        openssl('req -config ca.cnf -new -nodes -subj /CN=Issuer -newkey '+key+' -keyout mid.tmp -out mid.req')
        openssl('x509 -req -in mid.req -CA root.pem -CAkey ca.tmp -set_serial 9 -days 1 -extfile ca.cnf -extensions ca -out mid.pem')
        openssl('x509 -req -in req.tmp -CA mid.pem -CAkey mid.tmp -set_serial 20 -days 1 -extfile ca.cnf -extensions leaf -out leaf.pem')
        with (root/'leaf.pem').open('ab') as out:out.write((root/'mid.pem').read_bytes())
    else:openssl('x509 -req -in req.tmp -CA root.pem -CAkey ca.tmp -set_serial 20 -days 1 -extfile ca.cnf -extensions leaf -out leaf.pem')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ctx.maximum_version=ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers('ECDHE-'+algo+'-AES128-GCM-SHA256')
    ctx.load_cert_chain(root/'leaf.pem',root/'leaf.tmp')
    return ctx,ssl.PEM_cert_to_DER_cert((root/'root.pem').read_text())
R=[UC_ARM_REG_R0,UC_ARM_REG_R1,UC_ARM_REG_R2,UC_ARM_REG_R3]
class Arm:
    def __init__(self,name):
        u=self.u=Uc(UC_ARCH_ARM,UC_MODE_THUMB|UC_MODE_MCLASS)
        u.mem_map(0x10000000,0x1e0000)
        u.mem_map(0x2ff60000,0xe4000)
        with (target(name)/'zephyr/zephyr.elf').open('rb') as f:
            elf=ELFFile(f)
            self.s={s.name:s['st_value']&~1 for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
            for p in elf.iter_segments():
                if p['p_type']=='PT_LOAD' and p['p_filesz']:u.mem_write(p['p_vaddr'],p.data())
        self.base=self.s['p206_stack']
        u.mem_write(self.base,b'\x9d'*8192)
        self.stack=self.base+8192
        self.stage=-1;self.profile=name;self.cap=49152
        self.snap=[]
        self.maxreq=0;self.oom=[];self.min_contiguous=49152;self.allocs=0
        self.bios=0
        self.sbrk=0
        for op in ('_sbrk','z_impl_k_mutex_lock','z_impl_k_mutex_unlock','memcpy','memmove','memcmp','memset','strlen','strcmp','strncmp','strchr','p206_send','p206_recv','p206_seed','mark','buffer_alloc_calloc'):
            if op in self.s:u.hook_add(UC_HOOK_CODE,self.hook,op,begin=self.s[op],end=self.s[op])
    def hook(self,u,pc,size,op):
        a,b,n=[u.reg_read(r) for r in R[:3]]
        if op=='_sbrk':
            self.sbrk+=a
            return
        if op=='buffer_alloc_calloc':
            self.maxreq=max(self.maxreq,a*b)
            self.allocs+=1
            if self.profile.endswith('3') or self.profile.endswith('4') or self.cap<49152:
                addr=struct.unpack('<I',u.mem_read(self.s['heap']+12,4))[0]
                blocks=[]
                while addr:
                    l,addr=struct.unpack('<I16xI',u.mem_read(addr+4,24))
                    blocks.append(l)
                    assert len(blocks)<500
                m=max(blocks,default=0)
                self.min_contiguous=min(m,self.min_contiguous)
                if m<((a*b+3)&~3): self.oom.append([self.stage,a*b,m,sum(blocks)])
            return
        if op=='mark':
            self.stage=a
            p=self.s['p206_heap']
            free=[]
            for _ in range(1200):
                magic,l,used,prev,nxt=struct.unpack('<5I',u.mem_read(p,20))
                assert magic==0xff00aa55
                if not used:free.append(l)
                if not nxt:break
                p=nxt
            self.snap.append([a,sum(free),max(free,default=0),self.used()])
            return
        def string(addr):
            data=bytearray()
            while True:
                val=u.mem_read(addr+len(data),1)[0]
                if not val:return bytes(data)
                data.append(val)
        ret=a
        if op.startswith('z_impl_k_mutex'):ret=0
        elif op in ('memcpy','memmove'):
            if n:u.mem_write(a,bytes(u.mem_read(b,n)))
        elif op=='memset':
            if n:u.mem_write(a,bytes([b&255])*n)
        elif op=='strlen':ret=len(string(a))
        elif op=='strchr':
            i=string(a).find(bytes([b&255]));ret=a+i if i>=0 else 0
        elif op in ('memcmp','strcmp','strncmp'):
            x,y=[u.mem_read(k,n) if op=='memcmp' else string(k)[:n if op=='strncmp' else None] for k in (a,b)]
            ret=(x>y)-(x<y)
        elif op=='p206_seed':
            u.mem_write(b,os.urandom(n));ret=0
        elif op=='p206_send':
            ret=min(137,n)
            self.inbox.write(bytes(u.mem_read(b,ret)))
            self.pump()
        elif op=='p206_recv':
            self.pump()
            part=self.outbox.read(min(n,103))
            if part:u.mem_write(b,part)
            ret=len(part) or -0x6900
        u.reg_write(R[0],ret&0xffffffff)
        u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR))
    def used(self):
        return len(bytes(self.u.mem_read(self.base,8192)).lstrip(b'\x9d'))
    def pump(self):
        try:
            self.peer.do_handshake()
            data=self.peer.read(16384)
            if data:
                assert len(data)==257 and not any(data)
                self.passes.append([self.peer.cipher()[0],self.peer.session_reused])
                self.peer.write(data if not self.large else bytes(16384))
                if self.bad:
                    x=bytearray(self.outbox.read());x[-1]^=1
                    self.outbox=ssl.MemoryBIO();self.outbox.write(bytes(x))
            else:self.newpeer()
        except ssl.SSLWantReadError:pass
        except ssl.SSLError as ex:self.alert=ex.reason
    def newpeer(self):
        self.inbox,self.outbox=ssl.MemoryBIO(),ssl.MemoryBIO()
        self.peer=self.ctx.wrap_bio(self.inbox,self.outbox,server_side=True)
    def call(self,op,*args):
        u=self.u
        sp=self.stack-64
        u.reg_write(UC_ARM_REG_SP,sp)
        for reg,val in zip(R,args):u.reg_write(reg,val)
        if len(args)>4:u.mem_write(sp,struct.pack('<%dI'%(len(args)-4),*args[4:]))
        stop=0x101d0000
        u.reg_write(UC_ARM_REG_LR,stop|1)
        try:
            u.emu_start(self.s[op]|1,stop,timeout=90000000)
            assert u.reg_read(UC_ARM_REG_PC)==stop
        except Exception:
            print('execution stopped',op,hex(u.reg_read(UC_ARM_REG_PC)),hex(u.reg_read(UC_ARM_REG_LR)),self.stage,self.snap)
            raise
        return u.reg_read(R[0])
    def run(self,ctx,der,case):
        self.ctx=ctx;self.bad=case=='tag';self.large=case=='large';self.alert=None
        self.passes=[];self.newpeer()
        self.u.mem_write(0x10190000,der)
        if case=='name':
            ptr=bytes(self.u.mem_read(0x10000000,0x190000)).index(b'offline.invalid\0')
            self.u.mem_write(0x10000000+ptr,b'changed.invalid\0')
        cap=32768 if case=='oom' else 49152
        self.cap=cap
        rc=self.call('p206_run',0x10190000,len(der),int(time.time())+(259200 if case=='date' else 0),cap)
        marks=[list(struct.unpack('<5I',self.u.mem_read(self.s['p206_marks']+20*i,20))) for i in range(12)]
        assert not any(self.u.mem_read(self.s['p206_heap'],49152))
        return dict(case=case,cap=cap,ca_der=len(der),rc=rc-(1<<32) if rc>>31 else rc,passes=self.passes,stack=self.used(),
                    alloc_count=self.allocs,oom=self.oom,min_before_alloc=self.min_contiguous if self.min_contiguous!=49152 else None,newlib_growth=self.sbrk,max_request=self.maxreq,marks=marks,snap=self.snap,alert=self.alert)

def kat():
    # NIST GCM, AES-128, 96-bit IV, empty AAD, 16 zero bytes
    a=Arm('M1')
    p=a.s['p206_heap']
    ctx=a.base
    k=ctx+1024
    a.u.mem_write(k,bytes(256))
    a.call('mbedtls_memory_buffer_alloc_init',p,49152)
    a.call('mbedtls_gcm_init',ctx)
    assert a.call('mbedtls_gcm_setkey',ctx,2,k,128)==0
    assert a.call('mbedtls_gcm_crypt_and_tag',ctx,1,16,k,12,0,0,k,k+32,16,k+48)==0
    assert bytes(a.u.mem_read(k+32,32)).hex()=='0388dace60b6a392f328c2b971b2fe78ab6e47d42cec13bdf53a67b21257bddf'
    def decrypt():
        return a.call('mbedtls_gcm_auth_decrypt',ctx,16,k,12,0,0,k+48,16,k+32,k+80)
    assert decrypt()==0 and not any(a.u.mem_read(k+80,16))
    a.u.mem_write(k+48,b'\0')
    a.u.mem_write(k+80,b'\xaa'*16)
    assert decrypt()==(1<<32)-0x12 and not any(a.u.mem_read(k+80,16))
    a.call('mbedtls_gcm_free',ctx)
    a.call('mbedtls_memory_buffer_alloc_free')
    print('M1 ARM NIST AES-GCM encrypt/decrypt/tag rejection and zeroization PASS')
def loop():
    path=A/'artifacts/board_test/V2/P4_V2_0/V2.0.3/receiver.py'
    spec=importlib.util.spec_from_file_location('receiver',path)
    rx=importlib.util.module_from_spec(spec);spec.loader.exec_module(rx)
    import threading
    for bad in [False,True]:
        with socket.socket() as srv,socket.socket() as client:
            srv.bind(('127.0.0.1',0));srv.listen(1)
            client.settimeout(10);client.connect(srv.getsockname())
            with srv.accept()[0] as s:
                s.settimeout(10)
                t=threading.Thread(target=rx.tcp,args=(s,bad))
                t.start()
                client.sendall(struct.pack('<III',0x543450,31,rx.N))
                for i in range(0,rx.N,701):client.sendall(rx.PAYLOAD[i:i+701])
                ack=rx.exact(client.recv,12)
                t.join()
                assert (ack==struct.pack('<III',0x413450,31,rx.N))== (not bad)
    for payload,err in [(rx.PAYLOAD[:-1],EOFError),(b'Z'+rx.PAYLOAD[1:],ValueError)]:
        import io
        try:rx.consume(io.BytesIO(payload).read,31)
        except err:continue
        raise AssertionError
    print('V2.0.3 receiver full/corrupt/truncated/wrong tid PASS')
def main():
    kat(); loop()
    results=[]
    for algo,chain in [('RSA',False),('ECDSA',False),('RSA',True)]:
        with tempfile.TemporaryDirectory(dir=E/'tmp') as tmp:
            ctx,der=fixture(Path(tmp),algo,chain)
            cases=[('M1','good')]
            if algo=='RSA' and not chain: cases.extend([('M1',s) for s in ('date','oom','tag','name')]+[('E1','good')])
            if algo=='RSA':cases.extend([(n,'good') for n in sys.argv[1:]])
            if chain:cases.extend([('E4','large'),('M4','prime256v1'),('M4','secp384r1')])
            for name,case in cases:
                if case in ('prime256v1','secp384r1'): ctx.set_ecdh_curve(case)
                r=Arm(name).run(ctx,der,case)
                r.update(algo=algo,intermediate=chain,profile=name)
                print(name,algo,chain,case,r['rc'],r['passes'],r['stack'],r['newlib_growth'],r['snap'][-2],r['oom'][:1],flush=True)
                assert r['marks'][11][0]==0 and r['snap'][-1][2]==r['cap']-32
                if case in ('good','large','prime256v1','secp384r1'):
                    if not r['rc']:assert [x[1] for x in r['passes']]==[False,True]
                    else:assert r['oom'] and name[-1] in '34'
                else: assert r['rc']<0
                results.append(r)
    (E/'arm.json').write_text(json.dumps(results,indent=2))
    print('All checks completed. Positive, rejection and capacity cases reported separately.')
if __name__=='__main__':main()
