"""Run existing matrix assertions using isolated build products; no physical I/O."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v217'))
import business as b
import handoff

def main(out, suite):
    b.ROOT = out/'regression'/suite
    (b.ROOT/'.local/t217').mkdir(parents=True, exist_ok=True)
    b.m.ELF = out/'peer/image/app.elf'
    b.m.Board = handoff.LivePeer
    elf = out/'v217/zephyr/zephyr.elf'
    if suite == 'business':
        b.main(elf, b.CASES)
    elif suite == 'handoff':
        b.m.Board = handoff.Peer
        b.W52 = handoff.Handoff
        b.CASES.update(init_failed=(-1002,0,1,0), release_lost=(-1002,0,1,0))
        b.main(elf, ['good','legacy','init_failed','release_lost','reply_eof','truncated_eof'])
    else:
        sys.path.insert(0, str(ROOT/'tools/p4_v218'))
        import test_arm
        test_arm.ROOT = out/'timing'
        test_arm.run()

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('out', type=Path)
    parser.add_argument('suite', choices=['business','handoff','timing'])
    args = parser.parse_args()
    assert __debug__
    main(args.out.resolve(), args.suite)
