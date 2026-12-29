"""Run the response masks in the keyless ARM model against an independent ledger."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from loss_build import verify
from verify import Device, b


class Ledger(Device):
    def post(self, spec, body):
        raw = super().post(spec, body)
        if self.completes and '/init\n' in spec and not self.processing:
            data = json.loads(raw)
            data['result']['syncStatus'] = 'SYNC_SUCCESS'
            raw = json.dumps(data).encode()
        return raw


def run(folder, ids, peer):
    model = folder/'model'
    verify(model, False, ids)
    elf = model/'zephyr/zephyr.elf'
    with TemporaryDirectory(dir=folder) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)

        def fresh(test, recording, case='legacy'):
            b.ID = recording
            volume = root/test
            volume.mkdir(exist_ok=True)
            return Ledger(elf, ctx, ca, case, peer, volume)

        def check(d, expected, marker=''):
            result = d.execute()
            hits = [e for e in d.events if e[0].startswith('DROP_')]
            assert result == expected, (result, d.events)
            assert [e[:2] for e in hits] == ([(marker,200)] if marker else [])
            assert d.legacy <= 1 and d.completes <= 1
            if d.legacy:
                assert d.legacy_bytes == [(0, len(d.data), b.SHA(d.data))]
            if hits:
                assert d.flow.index('legacy') < d.flow.index('init', 1)
                if marker == 'DROP_COMPLETE_ACK':
                    assert d.flow[-2:] == ['complete','init']
                else:
                    assert ('PUT_RECONCILE', -1001, len(d.data)) in d.events
            assert ('SYNC_SUCCESS' in [e[0] for e in d.events]) == (result[0] == 0)
            print('PASS',d.volume.name,d.case,result,d.flow,hits,flush=True)

        for test, recording, marker, queries in (
                ('put',ids[0],'DROP_PUT_ACK',2),('complete',ids[1],'DROP_COMPLETE_ACK',3)):
            check(fresh(test,recording),(0,0,1,queries,1),marker)
            # A new CPU reads the journal and anchor saved by the previous invocation.
            check(fresh(test,recording,'done'),(0,0,0,1,0))
        check(fresh('other','20200101000000'), (0,0,1,2,1))
        check(fresh('newroute',ids[0],'good'), (0,1,0,2,1))
        pending = fresh('pending',ids[1])
        pending.processing = True
        check(pending,(-1009,0,1,3,1),'DROP_COMPLETE_ACK')
        check(fresh('pending',ids[1],'reconcile_full'),(-1009,0,0,1,0))
        check(fresh('pending',ids[1],'reconcile_done'),(0,0,0,1,0))
        ambiguous = fresh('ambiguous',ids[0])
        ambiguous.drop_after_first = True
        check(ambiguous,(-1002,0,1,2,0),'DROP_PUT_ACK')
        check(fresh('ambiguous',ids[0]),(-1009,0,0,1,0))
        check(fresh('ambiguous',ids[0],'reconcile_full'),(0,0,0,1,1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('put_id')
    parser.add_argument('complete_id')
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    run(args.folder.resolve(), (args.put_id, args.complete_id),
        args.folder.resolve()/'current/peer/image/app.elf')
