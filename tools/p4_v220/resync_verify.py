"""Offline DONE-only INIT resync checks, using guarded keyless and live ARM binaries."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from verify import Device, b
from loss_build import verify

RESYNCED = -1012


class Replay(Device):
    codes = ()
    late = False
    partial_http = 0
    partial_bytes = 0

    def hook(self, u, pc, size, op):
        if op == 'legacy' and not u.reg_read(b.R[3]):
            spec = self.string(u.reg_read(b.R[1]))
            if '/init\n' in spec:
                self.nonces.append(spec.split('X-Device-Nonce: ')[1].splitlines()[0])
                order = self.inits - int(self.late)
                if 0 <= order < len(self.codes):
                    length, dst, cap, got, http = self.words_at(u.reg_read(b.UC_ARM_REG_SP),5)
                    self.post(spec, bytes(u.mem_read(u.reg_read(b.R[2]),length)))
                    u.mem_write(got,b.pack(self.partial_bytes))
                    u.mem_write(http,b.pack(self.partial_http))
                    u.reg_write(b.R[0],self.codes[order] & 0xffffffff)
                    u.reg_write(b.UC_ARM_REG_PC,u.reg_read(b.UC_ARM_REG_LR))
                    return
        super().hook(u,pc,size,op)


def model(folder):
    verify(folder/'model',False,None)
    with TemporaryDirectory(dir=folder) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        def fresh(case='done',name='completed',codes=(RESYNCED,)):
            volume = root/name
            volume.mkdir(exist_ok=True)
            d = Replay(folder/'model/zephyr/zephyr.elf',ctx,ca,case,
                       folder/'current/peer/image/app.elf',volume)
            d.codes = codes
            d.nonces = []
            return d

        def check(d,expected,retry=False,stable=True):
            def snapshot():
                return {p.name:p.read_bytes() for p in d.volume.iterdir()}
            before = snapshot()
            actual = d.execute()
            assert actual == expected,(actual,d.events)
            hits = [e for e in d.events if e[0]=='INIT_RESYNC']
            assert hits == ([('INIT_RESYNC',-1002,1)] if retry else []),d.events
            assert not [e for e in d.events if e[0]=='RETRY_INIT']
            assert len(set(d.nonces)) == d.inits
            if stable:
                assert before == snapshot()
            print('PASS',d.volume.name,d.case,d.codes,actual,'retry',int(retry),
                  'stable' if stable else 'setup',flush=True)

        check(fresh('legacy',codes=()), (0,0,1,2,1),stable=False)
        for mode in ('done','reconcile_done'):
            check(fresh(mode),(0,0,0,2,0),True)
        legacy = fresh()
        legacy.u.mem_write(b.IO+36,b.pack(0))
        check(legacy,(0,0,0,2,0),True)
        for rc in (RESYNCED,-1001,-1002,-1004):
            check(fresh(codes=(RESYNCED,rc)),(-1002 if rc==RESYNCED else rc,0,0,2,0),True)
        for field in ('partial_http','partial_bytes'):
            d = fresh()
            setattr(d,field,1)
            check(d,(-1002,0,0,1,0))
        check(fresh(codes=(-1002,)),(-1002,0,0,1,0))
        check(fresh('uploaded'),(-1009,0,0,2,0),True)
        wrong = fresh()
        wrong.wrong_session = True
        check(wrong,(-1004,0,0,2,0),True)
        check(fresh('legacy','unbound'),(-1002,0,0,1,0),stable=False)
        pending = fresh('legacy','pending')
        pending.late = True
        check(pending,(-1002,0,1,2,0),stable=False)
        check(fresh('legacy','pending'),(-1002,0,0,1,0))
        processing = fresh('legacy','processing',())
        processing.processing = True
        check(processing,(-1004,0,1,2,1),stable=False)
        check(fresh('legacy','processing'),(-1002,0,0,1,0))


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    if not __debug__:
        parser.error('assertions required')
    model(parser.parse_args().folder.resolve())
