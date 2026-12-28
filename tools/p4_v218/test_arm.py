"""Run V218 single-PUT and authorization cases on keyless W52 ARM and actual R10 ARM."""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v217'))
import business as b
sys.modules['emulate'] = b.m.v7
from pair_live217 import LivePeer


def run():
    elf = ROOT/'.local/v218/uart/model/zephyr/zephyr.elf'
    cache = (elf.parents[1]/'CMakeCache.txt').read_text()
    assert 'P4_V218_MEASURE:BOOL=ON' in cache and 'P4_V217_LIVE:BOOL=OFF' in cache
    assert not (elf.parents[1]/'src/main/p4_local_key.h').exists()
    peer = next((b.UMA/'artifacts/board_test/V2/P4_V2_0/V2.0.18/live').glob('*R10_TIMING.elf'))
    assert b.SHA(peer.read_bytes()) == 'e8c9b9047b37450a4864be6dd27573437adffa3538ae87568ff4c84015e035c3'
    b.m.Board = LivePeer
    with tempfile.TemporaryDirectory(dir=elf.parents[2]) as tmp:
        ctx, ca = b.fixture(Path(tmp), 'RSA', chain=True)
    cases = dict(legacy=(True,1,2,1), good=(True,1,2,1), multi=(False,0,1,0),
                 offset=(False,0,1,0), done=(False,0,1,0), uploaded=(False,0,1,0),
                 lost=(False,1,1,0), busy=(False,1,1,0), stale=(False,1,2,0),
                 complete_lost=(False,1,2,1), destination=(False,0,1,0),
                 reconcile_pending=(False,0,1,0), reconcile_full=(True,0,1,1))
    for name, expected in cases.items():
        d = b.W52(elf, ctx, ca, name, 8193, peer)
        rc = d.call('p4_v217_upload', b.WORK, b.ats.SPEC, b.ats.RECORD, b.IO)
        actual = rc == 0, d.puts+d.legacy, d.inits, d.completes
        print(name, rc, *actual, flush=True)
        assert actual == expected and (rc==0) == any(e[0]=='SYNC_SUCCESS' for e in d.events)
        assert not d.bus and not d.board.live
    print('PASS',len(cases),'keyless W52 / R10 dual ARM; synthetic only')


if __name__ == '__main__':
    assert __debug__
    run()
