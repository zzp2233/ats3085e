"""Exercise L89 keyless ATS pre-sealing against the final L87 peer."""
import argparse
from pathlib import Path
import tempfile

import ring_compact_review as compact
from ring_compact_review import live, b, m


class Upload(compact.Upload):
    def begin(self):
        self.early = self.writes = self.aes = self.captured = 0
        self.staging = False
        super().begin()
        if not getattr(self, 'overlap_hooks', False):
            for name in ('p4_tls_preseal219', 'capture219'):
                pc = self.s[name]
                self.u.hook_add(b.ats.UC_HOOK_CODE, self.observe, name, begin=pc, end=pc)
            self.overlap_hooks = True

    def observe(self, cpu, pc, size, name):
        if name == 'capture219':
            n = cpu.reg_read(b.R[2])
            assert self.park and 29 < n <= 4637
            self.captured += 1
            return
        assert not self.staging and self.bus and self.park and not self.remaining
        assert self.hz == 8000000
        assert self.board.error or self.board.suspended and self.board.index == 0
        self.staging = True
        self.early += 1

    def hook(self, cpu, pc, size, name):
        if getattr(self,'staging',False):
            assert self.park and not self.remaining
            if name == 'mbedtls_ssl_write':
                self.writes += 1
            elif name == 'aes_cypher':
                self.aes += 1
            elif name == 'p4_v217_lease':
                assert not cpu.reg_read(b.R[0])
                self.staging = False
            else:
                assert name not in ('p4_v217_grant', 'p4_v217_block', 'p4_v217_rate')
        return super().hook(cpu, pc, size, name)

    def report(self):
        row = super().report()
        assert not self.staging
        assert self.captured == row['body_records']
        assert self.early == self.writes == self.captured-1, (self.early,self.writes,self.captured)
        assert self.aes >= self.early
        row.update(presealed=self.early, staged_ssl_writes=self.writes, staged_aes_calls=self.aes)
        return row


class Inject(Upload):
    fault = ''
    injected = False

    def observe(self, cpu, pc, size, name):
        super().observe(cpu, pc, size, name)
        if name == 'capture219' and self.staging and self.fault == 'short_bio':
            self.injected = True
            cpu.reg_write(b.R[2], cpu.reg_read(b.R[2])-1)
        if name == 'p4_tls_preseal219' and self.fault == 'cached_bytes':
            self.injected = True
            self.damage = 'cached_bytes'

    def hook(self, cpu, pc, size, name):
        if not self.injected and getattr(self, 'early', 0):
            if ((self.staging and name == self.fault) or
                    (not self.staging and name == self.fault == 'p4_v217_grant')):
                self.injected = True
                cpu.reg_write(b.R[0], (-5)&0xffffffff)
                cpu.reg_write(b.UC_ARM_REG_PC, cpu.reg_read(b.UC_ARM_REG_LR))
                return
        return super().hook(cpu, pc, size, name)


def failures(out, peer):
    elf, peer = live.inspect(out, peer_dir=peer)
    m.Board = live.FullPeer
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        for fault in ('source','mbedtls_ssl_write','short_bio','p4_v217_lease','p4_v217_grant','cached_bytes'):
            folder = root/fault
            folder.mkdir()
            d = Inject(elf, ctx, ca, 'good', peer, folder, 65537)
            d.fault = fault
            result = d.execute()
            assert d.injected and d.early==1 and result[0] and result[1:3]==(1,0) and not d.completes
            assert d.proofs == [(0,4608,b.SHA(d.data[:4608]))], (fault,d.proofs)
            assert not any(d.u.mem_read(d.s['pipe219'],d.sizes['pipe219']))
            retry = Upload(elf,ctx,ca,'legacy',peer,folder,65537)
            rc, puts, legacy, _, complete = retry.execute()
            assert rc and not (puts or legacy or complete)
            print('PASS',fault,result,'peer received exactly 4608 B, pipeline cleared, no PUT replay', flush=True)
    print('PASS overlap',out.name.upper(),'synthetic TLS and SDK')


def main(out, mode):
    peer = out.parent/'l87/release_final'
    assert b.SHA((peer/'image/app.elf').read_bytes()) == 'dbd31a459e3c071a93ff36e6b30b8692465ac12fe42f257fd157c67b51a5d785'
    cache = (out/'model/CMakeCache.txt').read_text(encoding='utf8')
    for name in ('OVERLAP','COMPACT'):
        assert 'P4_V219_'+name+':BOOL=ON' in cache
    compact.Upload = live.Upload = Upload
    live.CAP, live.mismatch = compact.CAP, compact.mismatch
    if mode == 'overlap':
        failures(out, peer)
    elif mode == 'compact':
        compact.malformed(out, peer)
    else:
        live.main(out, mode, peer_dir=peer)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('mode', choices=('smoke','mismatch','faults','full','eof','pressure',
                                         'physical','transport','deadlines','compact','overlap'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    main(args.out.resolve(), args.mode)
