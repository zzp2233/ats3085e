"""Run the final ARM driver against synthetic DMA and SE registers."""
from collections import Counter
from pathlib import Path
import struct
import sys
from emulate import Arm, R, UC_HOOK_CODE, UC_ARM_REG_PC, UC_ARM_REG_LR

SE = 0x40020000
DEV = 0x30080000
DMA = 0x4001c000
API = ['config','reload','start','stop','status','request','free']


class Test(Arm):
    def __init__(self,path,fault):
        super().__init__(path,driver=True)
        self.count = Counter()
        self.fail = fault
        u = self.u
        u.mem_map(0x40000000,0x100000)
        u.mem_write(DEV+8,struct.pack('<I',DEV+32))
        for i,key in enumerate(API):
            addr = DEV+256+i*4
            u.mem_write(DEV+32+i*4,struct.pack('<I',addr|1))
            u.mem_write(addr,b'\x70\x47')
            u.hook_add(UC_HOOK_CODE,self.hook,key,begin=addr,end=addr)
        for key in ('z_impl_device_get_binding','acts_clock_peripheral_enable',
                    'acts_clock_peripheral_disable','acts_reset_peripheral'):
            u.hook_add(UC_HOOK_CODE,self.hook,key,begin=self.s[key],end=self.s[key])

    def hook(self,u,pc,size,op):
        self.count[op] += 1
        nth = self.count[op]
        rc = 0
        if op=='z_impl_device_get_binding':
            rc = DEV
        elif op=='sys_clock_cycle_get_32':
            self.tick += 400000
            rc = self.tick
            if self.fail!='reset' and u.mem_read(SE,1)[0]&2:
                u.mem_write(SE,b'\x08')
        elif op=='z_impl_k_mutex_lock':
            if self.fail=='lock': rc = -16
        elif op in API:
            if op=='request': rc = 5-nth
            if op+str(nth)==self.fail: rc = -5
            addr = DMA+(u.reg_read(R[1])+1)*256
            if op=='start' and self.fail in ('busy','stuck'):
                u.mem_write(addr+4,b'\x01')
            if op=='stop' and self.fail!='stuck': u.mem_write(addr+4,b'\0')
            if op=='start' and self.fail=='residual': u.mem_write(addr+28,b'\x08')
        elif not op.startswith('acts_'):
            return super().hook(u,pc,size,op)
        u.reg_write(R[0],rc&0xffffffff)
        u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR))

    def run(self):
        f = self.fail
        if f=='entropy':
            assert self.call('p208_seed',0,DEV+1024,8)!=0
            assert self.words('entropy_failed',1)==(1,) and self.count['z_impl_k_mutex_unlock']==1
        else:
            def submit(): return self.call('aes_cypher',DEV+2048,DEV+1024,16,0,DEV+3072,16,0,1)
            rc = submit()
            assert (rc==0)==(f=='success'),(rc,f)
            unsafe = f in ('stuck','stop1','stop2','reset')
            got = {'lock':0,'request1':0,'request2':1}.get(f,2)
            assert self.words('hw',18)[6:8]==(got,0 if unsafe else got)
            assert self.words('hw',18)[17]==unsafe
            assert self.count['free']==(0 if unsafe else got)
            if unsafe:
                assert submit()!=0 and self.call('se_trng_init')!=0
                assert self.count['request']==2
            if f=='success': assert submit()==0 and self.count['free']==4
            if f in ('busy','reset'): assert self.words('hw',10)[9]==1
        print('ARM driver model PASS',f)


if __name__=='__main__':
    assert __debug__
    for fault in 'success lock request1 request2 config1 config2 start1 start2 stop1 stop2 busy stuck residual reset entropy'.split():
        Test(Path(sys.argv[1]),fault).run()
