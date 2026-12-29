"""Execute both linked keyless firmware images. No host sockets or device I/O."""
from pathlib import Path
from types import SimpleNamespace
import io
import struct
import sys
import zlib

from ring import RingPeer, b, m, v
ats = b.ats
lengths = (4800,9600,76800,3393986)


class Peer(RingPeer):
    def __init__(self, elf):
        u = v.unicorn
        c = self.cpu = u.Uc(u.UC_ARCH_ARM, u.UC_MODE_THUMB)
        for base in (0x7e040000,0x80300000,0x81000000):
            c.mem_map(base,0x100000)
        with elf.open('rb') as f:
            e = v.ELFFile(f)
            self.sym = {x.name:x['st_value'] for x in e.get_section_by_name('.symtab').iter_symbols()}
            for seg in e.iter_segments():
                if seg['p_type']=='PT_LOAD' and seg['p_filesz']:
                    c.mem_write(seg['p_vaddr'],seg.data())
        assert not set('socket connect send getaddrinfo lwip_socket spi_https_open onenet_bootstrap_start'.split()).intersection(self.sym)
        self.live = self.scratch = self.tick = self.high = self.edges = 0
        self.fault = ''
        self.slots = self.token = self.proof = None
        for name in ('malloc free OsaGetTicks lc_stable_boundary ld_alias_conflict ld_cache_clean '
                     'ld_cache_invalidate p4_file10_prepare_ring p4_file10_resume_pair p4_pack_boundary '
                     'ld_ready_publish lc_profile_now um_uart_print lc_snapshot ld_maps_owned').split():
            pc = self.sym[name]&~1
            c.hook_add(u.UC_HOOK_CODE,self.hook,name,begin=pc,end=pc)
        for key in ('ld_rx','lc_rx1','ld_tx','lc_tx1'):
            c.mem_write(self.sym[key],bytes([0x5a if 'rx' in key else 0xa5])*640)
        c.mem_write(0x810ef000,b'\xb6'*4096)
        self.tx_source = self.sym['p4_packed_tx']+64
        self.tx_desc = self.sym['p4_packed_tx_desc']
        self.rx_desc = self.sym['lc_rx_desc']
        self.ssp = 0xd401c010
        self.prefetch = 128
        self.delta = None
        self.sample = 0
        for slot in range(10):
            c.mem_write(self.rx_desc+64*slot,struct.pack('<4I',self.rx_desc+64*((slot+1)%10),
                        self.ssp,self.sym['p4_packed_rx']+64+1152*slot,0x6001c400))
        c.mem_write(self.tx_desc,struct.pack('<4I',self.tx_desc,self.tx_source,self.ssp,0x9001c400))
        self.boot()

    def policy(self):
        for name in ('__wrap_spi_https_prepare','__wrap_spi_https_prepare_request'):
            assert self.call(name,0,0,0)==0
        assert self.call('__wrap_spi_https_open',0,0)==-1
        for run in (1,0x21800001,0x22000001,0x219a1200):
            for op in (m.CAP,m.OPEN,m.POLL,m.CLOSE,m.FETCH,m.CANCEL):
                q = m.request(run,op,1)
                if run==0x219a1200 and op==m.OPEN:
                    # A diagnostic run may only open a fixed fixture, never a target.
                    q=bytearray(q)
                    struct.pack_into('<III',q,44,1,0xc0000207,443)
                assert self.exchange(bytes(q))==(-1,b'')
                assert not self.word(self.sym['mem219'])
        assert not self.exchange(m.request(0x219a1200,m.OPEN,1))[0]
        assert self.word(self.sym['mem219'])==0x219a1200
        self.tick+=401
        self.call('tick217')
        assert not self.word(self.sym['mem219'])
        print('PASS fixed target policy, 24 forbidden requests, inactive-session timeout, HTTPS stubs')

    def boundary(self):
        self.slot = 0
        self.timeout = False
        for i in range(10):
            self.slot = i
            for n in range(4,129,4):
                self.prefetch = n
                assert not self.call('boundary219',i)
            assert self.call('boundary219',(i+1)%10)==-231
        for n in (0,2,67,129,132):
            self.prefetch = n
            assert self.call('boundary219',9)==-231
        self.prefetch = 128
        for k,bit,error in ((0,1,-206),(1,8,-230),(2,4,-231),(3,4,-231),(4,1,-231),
                (4,1<<14,-231),(4,1<<23,-231),(4,1<<20,-210),(5,2,-213),(6,4,-213),
                (7,1,-213),(8,1,-213),(9,4,-231),(10,4,-231),(11,4,-231),(12,4,-231),
                (15,64,-231),(16,64,-231)):
            self.delta=(k,bit)
            self.sample=0
            assert self.call('boundary219',9)==error,(k,bit,error)
        self.delta=None
        self.fault='alias'
        assert self.call('boundary219',9)==-203
        print('PASS boundary219 320 valid slot/prefetch combinations, 34 negative cases')

    def hook(self,c,addr,size,name):
        if name == 'ld_maps_owned':
            c.reg_write(v.R,int(self.inject!='boundary'))
            c.reg_write(v.PC,c.reg_read(v.LR))
            return
        if name == 'lc_snapshot':
            slot,n = self.slot,self.prefetch
            self.sample += 1
            values = [1<<31,1<<31,0x6001c400,0x9001c400-n,0x80,1,0x30c36,0x30,0x400,
                      self.ssp,self.sym['p4_packed_rx']+64+slot*1152,self.tx_source+n,
                      self.ssp,0,0,self.rx_desc+64*((slot+1)%10),self.tx_desc]
            if self.timeout:
                values[4] |= 1
                self.tick += 20
            elif self.delta and self.sample==2:
                values[self.delta[0]] ^= self.delta[1]
            c.mem_write(c.reg_read(v.R),struct.pack('<17I',*values))
            c.reg_write(v.PC,c.reg_read(v.LR))
            return
        if name == 'malloc':
            assert self.word(self.sym['mem219']) and c.reg_read(v.R)==5120
            self.live = 1
        if name == 'um_uart_print':
            fmt = bytes(c.mem_read(c.reg_read(v.R),64)).split(b'\0')[0]
            if fmt.startswith(b'V219R UMA run='):
                self.proof = tuple(c.reg_read(v.R+i) for i in range(1,4))
        if name == 'OsaGetTicks':
            c.reg_write(v.R,self.tick)
            c.reg_write(v.PC,c.reg_read(v.LR))
            return
        super().hook(c,addr,size,name)


class Host(ats.Device):
    def __init__(self,elf,peer):
        super().__init__(elf, SimpleNamespace(stdout=io.BytesIO(bytes(8))))
        self.board = peer
        self.tick = 0
        for name in ('p4_v217_bus_begin p4_v217_bus_end p4_v217_grant p4_v217_lease '
                     'p4_v217_block p4_v217_rate printk').split():
            pc = self.s[name]
            self.u.hook_add(ats.UC_HOOK_CODE,self.hook,name,begin=pc,end=pc)

    def hook(self,c,pc,size,name):
        x,y = [c.reg_read(r) for r in b.R[:2]]
        peer = self.board
        rc = 0
        if name == 'p4_v217_bus_begin':
            self.park = False
            self.reply = None
            self.remaining = self.hz = self.blocks = self.grants = self.crc = self.length = 0
        elif name == 'p4_v217_bus_end':
            if peer.suspended:
                assert x
                peer.advance(peer.cpu.reg_read(v.PC),timeout=True)
                assert peer.error == -216
            if x:
                peer.call('stop217')
            else:
                assert not self.remaining and self.park and self.hz == 4000000
            rc = x
        elif name == 'p4_v217_lease':
            assert bool(x) != self.park
            self.park = bool(x)
            rc = 4
        elif name == 'p4_v217_rate':
            assert x in (4000000,8000000) and not self.park
            self.hz = x
        elif name == 'p4_v217_grant':
            assert not self.park and not self.remaining
            self.grants += 1
            if peer.error:
                rc = -1
            elif peer.suspended:
                assert self.hz == 8000000
                self.remaining = 10 if peer.index==4 else 1
            else:
                assert self.hz == 4000000
                self.remaining = 2
        elif name == 'p4_v217_block':
            assert self.remaining and not self.park
            self.remaining -= 1
            self.blocks += 1
            raw = bytes(c.mem_read(x,512))
            wire = bytes(512)
            if peer.suspended:
                index = peer.index
                wire = peer.miso
                if index == 4:
                    n = int.from_bytes(raw[14:16],'little')
                    self.crc = zlib.crc32(raw[16:16+n],self.crc)
                    self.length += n
                    if self.fault in ('corrupt','payload') and self.length==480:
                        slot = bytearray(raw)
                        slot[16] ^= 1
                        if self.fault == 'payload':
                            from binascii import crc_hqx
                            struct.pack_into('<H',slot,510,crc_hqx(slot[:16+n],65535))
                        raw = bytes(slot)
                    if self.fault == 'token':
                        wire = bytes(512)
                if self.fault == 'crc' and index == 2:
                    wire = wire[:472]+bytes([wire[472]^1])+wire[473:]
                peer.consume(raw)
                if not self.remaining:
                    peer.tick += 1
                    peer.advance(peer.cpu.reg_read(v.PC))
            elif self.remaining:
                self.first = raw
            else:
                assert self.first==raw
                if raw[2] == m.ARM:
                    peer.start([raw,raw])
                else:
                    err,ans = peer.pair(raw)
                    assert not err
                    wire = self.reply or bytes(512)
                    self.reply = ans if raw[2]!=m.IDLE else None
            c.mem_write(y,wire)
        elif name!='printk':
            return super().hook(c,pc,size,name)
        c.reg_write(b.R[0],rc&0xffffffff)
        c.reg_write(b.UC_ARM_REG_PC,c.reg_read(b.UC_ARM_REG_LR))

    def test(self,mode,fault='', *, compact=False):
        peer = self.board
        self.fault = peer.inject = fault
        peer.fault = 'scratch' if fault=='scratch' else ''
        run = 0x219a1200 | mode
        n = lengths[mode]
        expected = zlib.crc32(((bytes(range(256))*188)[:48000]*71)[:n])
        c = self.u
        c.mem_write(self.stack-4096,b'\xb6'*4096)
        c.reg_write(b.UC_ARM_REG_SP,self.stack)
        c.reg_write(b.UC_ARM_REG_LR,ats.BASE+0xf001)
        c.reg_write(b.R[0],run)
        c.emu_start(self.s['memory219']|1,ats.BASE+0xf000,count=650000000)
        assert c.reg_read(b.UC_ARM_REG_PC)==ats.BASE+0xf000,hex(c.reg_read(b.UC_ARM_REG_PC))
        ret = c.reg_read(b.R[0])
        assert not peer.scratch and not peer.word(peer.sym['mem219'])
        if fault:
            assert ret and not peer.proof
            print('PASS rejected',fault,'peer',peer.error,'blocks',self.blocks)
            return
        assert not ret and not peer.error,(ret,peer.error,self.blocks)
        assert peer.proof==(run,n,expected) and (self.length,self.crc)==(n,expected)
        payload = 4637 if compact else 4800
        batches = (n+payload-1)//payload
        assert self.blocks == 10 + (12 if compact else 14)*batches
        assert self.grants == 5 + (3 if compact else 5)*batches
        used = len(bytes(c.mem_read(self.stack-4096,4096)).lstrip(b'\xb6'))
        print('PASS',batches,n,hex(expected),'blocks',self.blocks,'grants',self.grants,
              'UMA stack',peer.stack(),'ATS stack',used,flush=True)


if __name__=='__main__':
    if not __debug__: raise RuntimeError('assertions required')
    host,peer = map(Path,sys.argv[1:3])
    def fresh():
        return Host(host/'zephyr/zephyr.elf',Peer(peer/'image/app.elf'))
    for test in sys.argv[3:]:
        if test=='boundary':
            Peer(peer/'image/app.elf').boundary()
        elif test=='policy':
            Peer(peer/'image/app.elf').policy()
        elif test=='faults':
            for fault in ('prepare','boundary','ready','guard','resume','corrupt','payload','token','crc','scratch'):
                fresh().test(1,fault)
        elif test=='all':
            h = fresh()
            for i in range(4):
                h.test(i)
        else: fresh().test(int(test))
