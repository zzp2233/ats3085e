"""Offline execution of linked Thumb code. No host sockets or UART."""
import argparse
import os
import struct
from pathlib import Path
from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                               UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP)
from reference import encrypt, N

R = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]


class Arm:
    def __init__(self, path, driver=False):
        self.u = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.mem_map(0x10000000, 0x200000)
        u.mem_map(0x2ff00000, 0x200000)
        with (path/'zephyr/zephyr.elf').open('rb') as f:
            elf = ELFFile(f)
            syms = {s.name: s for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
            self.s = {k: v['st_value'] & ~1 for k,v in syms.items()}
            self.sizes = {k: v['st_size'] for k,v in syms.items()}
            for seg in elf.iter_segments():
                if seg['p_type']=='PT_LOAD' and seg['p_filesz']:
                    u.mem_write(seg['p_vaddr'], seg.data())
        self.stack = self.s['_k_thread_stack_p208_worker']
        u.mem_write(self.stack,b'\x9d'*8192)
        self.fail = None
        self.tick = 0
        for op in ('z_impl_k_mutex_lock','z_impl_k_mutex_unlock','memcpy','memmove','memcmp',
                   'memset','strlen','strcmp','strncmp','strchr','p208_seed','aes_cypher',
                   'sys_clock_cycle_get_32','k_uptime_get_32','z_impl_k_uptime_get',
                   'sys_clock_tick_get','z_tick_get','p208_check'):
            if driver and op in ('aes_cypher','p208_seed'): continue
            if op in self.s:
                u.hook_add(UC_HOOK_CODE,self.hook,op,begin=self.s[op],end=self.s[op])

    def hook(self,u,pc,size,op):
        a,b,n = [u.reg_read(r) for r in R[:3]]
        def string(addr):
            data = bytearray()
            while True:
                val = u.mem_read(addr+len(data),1)[0]
                if not val: return bytes(data)
                data.append(val)
        ret = 0
        if op in ('memcpy','memmove'):
            if n: u.mem_write(a,bytes(u.mem_read(b,n)))
            ret = a
        elif op=='memset':
            if n: u.mem_write(a,bytes([b&255])*n)
            ret = a
        elif op=='strlen': ret = len(string(a))
        elif op=='strchr':
            i = string(a).find(bytes([b&255]))
            ret = a+i if i>=0 else 0
        elif op in ('memcmp','strcmp','strncmp'):
            x,y = [u.mem_read(k,n) if op=='memcmp' else string(k)[:n if op=='strncmp' else None] for k in (a,b)]
            ret = (x>y)-(x<y)
        elif op=='p208_seed':
            u.mem_write(b,os.urandom(n))
            if self.fail=='rng': ret = -5
        elif op=='sys_clock_cycle_get_32':
            self.tick += 32
            ret = self.tick
        elif op=='aes_cypher':
            addr, length = struct.unpack('<II',u.mem_read(u.reg_read(UC_ARM_REG_SP),8))
            assert length in (16,32) and 0<n<=1024 and n%16==0
            if self.fail=='dma': ret = -5
            else: u.mem_write(a,encrypt(bytes(u.mem_read(addr,length)),bytes(u.mem_read(b,n))))
        elif op=='p208_check':
            if self.fail=='cancel': ret = -125
        else: u.reg_write(R[1],0)
        u.reg_write(R[0],ret&0xffffffff)
        u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR))

    def call(self,op,*args):
        u = self.u
        sp = self.stack+8192-32
        u.reg_write(UC_ARM_REG_SP,sp)
        if len(args)>4: u.mem_write(sp,struct.pack('<%dI'%(len(args)-4),*args[4:]))
        for r,v in zip(R,args): u.reg_write(r,v)
        stop = 0x101f0000
        u.reg_write(UC_ARM_REG_LR,stop|1)
        try:
            u.emu_start(self.s[op]|1,stop,timeout=420000000)
            assert u.reg_read(UC_ARM_REG_PC)==stop
        except Exception:
            print('stopped',op,hex(u.reg_read(UC_ARM_REG_PC)),hex(u.reg_read(UC_ARM_REG_LR)))
            raise
        return struct.unpack('<i',struct.pack('<I',u.reg_read(R[0])))[0]

    def words(self,name,n):
        return struct.unpack('<%dI'%n,self.u.mem_read(self.s[name],4*n))

    def test(self,mode,case,fail=None):
        self.fail = fail
        for k in ('perf','hw'): self.u.mem_write(self.s[k],bytes(self.sizes[k]))
        self.u.mem_write(self.s['backend'],struct.pack('<I',mode))
        assert self.call('p208_arena_init')==0
        if case=='kat': rc = self.call('p208_kat')
        elif case in (4096,16384): rc = self.call('p208_gcm',case,N)
        else: rc = self.call('p208_session',case)
        fields = self.words('perf',17)
        dma = self.words('hw',5)
        if case in (3,4) and not fail:
            counts = self.words('perf',46+6)[-3:]
            print('body counters',counts)
            assert counts==[(0,0,0),(212954,0,3407264),(4144,3314,3407264)][mode]
        mem = self.words('memory',10)
        clean = self.call('p208_arena_clean')
        used = len(bytes(self.u.mem_read(self.stack,8192)).lstrip(b'\x9d'))
        print(mode,case,fail,'rc',rc,'perf',*fields,'DMA',*dma,'pools',*mem,'stack',used,'clean',clean,flush=True)
        assert clean==0 and used<8192 and mem[3:5]==mem[8:10]==(0,0)
        if fail:
            assert rc!=0
            return
        assert rc==0 and bool(mode)==bool(dma[0])
        if case==0: assert fields[9:14]==(1,1,17156,0,2) and fields[6] and fields[7]
        if case in (1,2): assert fields[12]==1
        if case in (3,4): assert fields[:5]==(N,829,2498,829,N+829*29) and fields[8]==fields[4]
        if case in (4096,16384): assert fields[0]==N and fields[16]
        if case in (0,3,4,4096,16384,'kat') and mode==2: assert dma[3]


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('path',type=Path)
    ap.add_argument('--mode',type=int, choices=range(3))
    ap.add_argument('--full',type=int,nargs='+',choices=[3,4,4096,16384])
    args = ap.parse_args()
    assert __debug__
    arm = Arm(args.path)
    for mode in range(3) if args.mode is None else [args.mode]:
        for case in args.full or ['kat',0,1,2,8]: arm.test(mode,case)
    if not args.full:
        for failure in ('rng','cancel','dma'): arm.test(2,0,failure)
    print('ARM offline PASS (clock, OS, entropy and SE modelled)')
