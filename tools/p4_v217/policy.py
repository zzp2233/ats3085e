"""Exercise only the public selector and authority functions of the W52 ELF."""
import struct
import sys
from real import BUILD, CERT, HOST, ELFFile, report
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_LR, UC_ARM_REG_SP, UC_ARM_REG_PC


def verify():
    path = BUILD/'zephyr/zephyr.elf'
    report(path)
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.mem_map(0x10000000,0x200000)
    cpu.mem_map(0x2ff00000,0x200000)
    arg, stop = 0x300c0000, 0x101f0000
    with path.open('rb') as f:
        e = ELFFile(f)
        sym = {s.name:s for s in e.get_section_by_name('.symtab').iter_symbols() if s['st_value']}

        def addr(name):
            return sym[name]['st_value']

        def copy(a,n):
            f.seek(next(e.address_offsets(a,n)))
            b = f.read(n)
            cpu.mem_write(a,b)
            return b

        def call(name,a=0,b=0):
            cpu.reg_write(UC_ARM_REG_SP,arg+0x1000)
            cpu.reg_write(UC_ARM_REG_LR,stop|1)
            cpu.reg_write(UC_ARM_REG_R0,a)
            cpu.reg_write(UC_ARM_REG_R1,b)
            cpu.emu_start(addr(name)|1,stop,count=4096)
            assert cpu.reg_read(UC_ARM_REG_PC) == stop
            return cpu.reg_read(UC_ARM_REG_R0)

        def rom_strcmp(u, pc, length, ctx):
            a,b = (bytes(u.mem_read(u.reg_read(r),128)).split(b'\0')[0]
                   for r in (UC_ARM_REG_R0,UC_ARM_REG_R1))
            u.reg_write(UC_ARM_REG_R0,int(a != b))
            u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR))

        pc = addr('strcmp') & ~1
        cpu.hook_add(UC_HOOK_CODE,rom_strcmp,begin=pc,end=pc)
        for name in ('p4_v217_profile','p4_v217_allowed','p4_v217_select'):
            raw = copy(addr(name)&~1,sym[name]['st_size'])
            if name == 'p4_v217_select':
                assert copy(int.from_bytes(raw[-4:],'little'),10) == b'--ats-tls\0'
        p = call('p4_v217_profile')
        # Load only the anchor and the destination fields of the profile.
        ca, size, host, port = struct.unpack('<4I',copy(p+8,16))
        assert ca == addr('p217_root_der') and size == (CERT/'object_root.der').stat().st_size
        assert port == 443 and copy(host,len(HOST)+1) == HOST.encode()+b'\0'
        cpu.mem_write(addr('job217'),struct.pack('<I',p))
        for argc,opt,expected in ((3,None,0),(4,'--ats-tls',1),(4,'--ats-tlsX',-22),
                                   (4,'--packed4',-22),(4,None,-22),(5,'--ats-tls',-22)):
            if opt:
                cpu.mem_write(arg,opt.encode()+b'\0')
            assert call('p4_v217_select',argc,arg if opt else 0) == expected & 0xffffffff
        for name,port,expected in ((HOST,443,1),(HOST,8443,0),(HOST,80,0),(HOST+'.bad',443,0),
                                   ('offline.invalid',8443,0),(HOST+'.',443,0),('127.0.0.1',443,0)):
            cpu.mem_write(arg,name.encode()+b'\0')
            assert call('p4_v217_allowed',arg,port) == expected
        print('PASS linked selector 6/6, authority 7/7, pinned UCA pointer. ROM strcmp modeled. No signing or upload invoked.')


if __name__ == '__main__':
    if not __debug__:
        sys.exit('Assertions required')
    verify()
