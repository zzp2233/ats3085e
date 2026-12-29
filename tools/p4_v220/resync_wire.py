"""Run the guarded keyless ARM RESYNC and INIT path with synthetic SPI replies."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
import struct

from verify import b, Device, handoff


class Wire(handoff.Handoff,Device):
    def platform(self,u,pc,size,name):
        a, arg, dst, _ = (u.reg_read(r) for r in b.R)
        rc = 0
        if name == 'sfile_control' and arg == handoff.FINISH:
            # This profile puts resync_needed at byte 200, paired at 205.
            assert a == self.sender_addr and bytes(u.mem_read(a+205,2)) == bytes([1,0])
            u.mem_write(a+200,b'\x01')
            rc = -77
        elif name == 'spi_acts_spi2_circular_transfer':
            tx = bytes(u.mem_read(arg,512))
            op = tx[2]
            tid, _, request = struct.unpack_from('<IIH',tx,4)
            assert tid == handoff.TID and request > 0
            n = len(self.frames)
            assert n < 4 and op == (17 if n==0 else 4)
            self.frames.append(request)
            assert len(set(self.frames)) == 1
            slot_error = self.fault.endswith(str(n))
            cookie = 0x5253594e ^ int(self.fault.startswith('cookie') and slot_error)
            payload = struct.pack('<B14xI',17,cookie)
            seq = request + int(self.fault.startswith('request') and slot_error)
            reply = bytearray(b.m.frame(7,tid,0,seq,payload,direction=0xca))
            if self.fault.startswith('crc') and slot_error:
                reply[510] ^= 1
            u.mem_write(dst,bytes(reply))
        elif name in ('sfile_wait_ready','spi_acts_spi2_circular_close','swap_ready_end') and (
                len(self.frames) == 4 and name == self.fault):
            rc = -110
        else:
            return super().platform(u,pc,size,name)
        u.reg_write(b.R[0],rc & 0xffffffff)
        u.reg_write(b.UC_ARM_REG_PC,u.reg_read(b.UC_ARM_REG_LR))


def run(root):
    elf = root/'model/zephyr/zephyr.elf'
    peer = root/'current/peer/image/app.elf'
    with TemporaryDirectory(dir=root) as work:
        folder = Path(work)
        volume = folder/'state'
        volume.mkdir()
        ctx,ca = b.fixture(folder,'RSA',chain=True)
        assert Device(elf,ctx,ca,'legacy',peer,volume).execute() == (0,0,1,2,1)
        before = {p.name:p.read_bytes() for p in volume.iterdir()}
        b.m.Board = handoff.Peer
        for fault in ('none','cookie2','cookie3','crc2','crc3','request2','request3',
                      'sfile_wait_ready','spi_acts_spi2_circular_close','swap_ready_end'):
            d = Wire(elf,ctx,ca,'done',peer,volume)
            d.frames = []
            d.fault = fault
            actual = d.execute()
            expected = (0,0,0,2,0) if fault=='none' else (-1002,0,0,1,0)
            assert len(d.frames) == 4 and actual == expected,(fault,actual,d.frames,d.events)
            assert ('INIT_RESYNC' in [e[0] for e in d.events]) == (fault == 'none')
            assert before == {p.name:p.read_bytes() for p in volume.iterdir()}
            print('PASS ARM RESYNC',fault,actual,'4 frames, stable journal and head',flush=True)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    if not __debug__:
        parser.error('assertions required')
    run(parser.parse_args().root.resolve())
