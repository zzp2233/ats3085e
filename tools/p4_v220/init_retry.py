"""Offline guarded W52 experiments for first-INIT and verification-INIT failures."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
from verify import Device, b
from loss_build import verify


class Fault(Device):
    # Inject only the return code seen by p4_upload_run. The server may have
    # processed INIT already. Use the regular model to validate the signed body.
    code = target = 0

    def hook(self, u, pc, size, op):
        if op == 'legacy' and not u.reg_read(b.R[3]) and self.inits+1 == self.target:
            spec = self.string(u.reg_read(b.R[1]))
            assert '/init\n' in spec
            length, = self.words_at(u.reg_read(b.UC_ARM_REG_SP),1)
            self.post(spec,bytes(u.mem_read(u.reg_read(b.R[2]),length)))
            self.tick += 12091
            u.reg_write(b.R[0],self.code & 0xffffffff)
            u.reg_write(b.UC_ARM_REG_PC,u.reg_read(b.UC_ARM_REG_LR))
            return
        super().hook(u,pc,size,op)


def run(folder):
    verify(folder/'model', False, ())
    with TemporaryDirectory(dir=folder) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        def fresh(name):
            volume = root/name
            volume.mkdir(exist_ok=True)
            return Fault(folder/'model/zephyr/zephyr.elf',ctx,ca,'legacy',
                         folder/'current/peer/image/app.elf',volume)

        for i in (1,2):
            for code in (-1001,-1002):
                name = f'init{i}_{code}'
                d = fresh(name)
                d.target, d.code = i, code
                actual = d.execute()
                delays = [e[2] for e in d.events if e[0] == 'RETRY_INIT']
                if code == -1001:
                    assert actual == (0,0,1,3,1) and delays == [1000]
                    assert d.legacy_bytes == [(0,len(d.data),b.SHA(d.data))]
                else:
                    assert actual == (-1002,0,i-1,i,0) and not delays
                    if i == 2:
                        again = fresh(name).execute()
                        assert again == (-1009,0,0,1,0)
                        print('PASS cold reentry without coverage',again)
                print('PASS',name,actual,d.flow,'backoff_ms',delays,flush=True)
        d = fresh('offline')
        d.offline_init = True
        out = d.execute()
        assert out == (-1006,0,0,d.inits,0) and 1 < d.inits <= 128
        assert any(e[0]=='NETWORK_LIMIT' for e in d.events)
        assert sum(e[2] for e in d.events if e[0]=='RETRY_INIT') == 180000
        print('PASS offline deadline',out)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    if not __debug__:
        parser.error('assertions required')
    run(parser.parse_args().folder.resolve())
