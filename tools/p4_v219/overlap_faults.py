"""Inject failures while one L89 body record is being prepared, offline only."""
import argparse
from pathlib import Path
import tempfile

from ring_overlap_review import Upload, compact, live, b, m


class Fault(Upload):
    hit = False

    def begin(self):
        super().begin()
        pc = self.s['pending25']
        self.u.hook_add(b.ats.UC_HOOK_CODE, self.hook, 'pending25', begin=pc, end=pc)

    def hook(self, cpu, pc, size, name):
        if name == 'pending25' and self.fault == 'early' and self.early == 1:
            assert not self.staging and self.captured == 2
            rc = 1
        elif getattr(self, 'staging', False) and name == self.fault:
            assert self.park and not self.remaining and self.early == 1
            if name == 'p4_v217_lease':
                assert not cpu.reg_read(b.R[0])
                self.staging = False
            rc = -5
        else:
            if name != 'pending25':
                return super().hook(cpu, pc, size, name)
            return
        assert not self.hit
        self.hit = True
        self.blocks_at_fault = self.blocks
        cpu.reg_write(b.R[0], rc & 0xffffffff)
        cpu.reg_write(b.UC_ARM_REG_PC, cpu.reg_read(b.UC_ARM_REG_LR))


def run(out):
    live.CAP = compact.CAP
    m.Board = live.FullPeer
    elf, peer = live.inspect(out, peer_dir=out.parent/'l87/release_final')
    assert b.SHA(peer.read_bytes()) == 'dbd31a459e3c071a93ff36e6b30b8692465ac12fe42f257fd157c67b51a5d785'
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)
        for fault in ('source', 'aes_cypher', 'early', 'p4_v217_lease'):
            folder = root/fault
            folder.mkdir()
            d = Fault(elf, ctx, ca, 'good', peer, folder, 65537)
            d.fault = fault
            result = d.execute()
            print(fault, result, d.flow, d.proofs[0][1], d.blocks-d.blocks_at_fault, flush=True)
            expected = -1010 if fault == 'p4_v217_lease' else -1009
            assert d.hit and d.early == 1 and result == (expected, 1, 0, 1, 0)
            assert d.lengths[4637] == 1 and d.proofs == [(0, 4608, b.SHA(d.data[:4608]))]
            assert not any(e[0] == 'SYNC_SUCCESS' for e in d.events)
            assert not any(d.u.mem_read(d.s['pipe219'], d.sizes['pipe219']))
            if fault == 'p4_v217_lease':
                assert d.blocks == d.blocks_at_fault and d.flow[-1] == 'fault'
            else:
                assert d.flow[-1] == 'bus_release'
    print('PASS no second body record, no replay, no fallback, no completion and staging erased')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    if not __debug__:
        parser.error('assertions required')
    run(parser.parse_args().out.resolve())
