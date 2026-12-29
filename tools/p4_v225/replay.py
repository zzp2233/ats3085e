"""Run the linked 8 MHz ring firmware against synthetic DMA and sockets."""
import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v219'))
import ring_schedule_review as schedule


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ats_build', type=Path)
    parser.add_argument('uma_build', type=Path)
    parser.add_argument('mode', choices=('full', 'pressure', 'eof', 'faults', 'transport', 'direct', 'work'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    ats, uma = args.ats_build.resolve(), args.uma_build.resolve()
    live = schedule.live
    live.Upload = schedule.Upload
    live.Peer, live.FullPeer = schedule.Peer, schedule.FullPeer
    live.CAP, live.mismatch = schedule.compact.CAP, schedule.compact.mismatch
    schedule.compact.FastReply = schedule.FastPeer
    if args.mode in ('direct', 'work'):
        image = live.compare.check_peer(uma)
        if args.mode == 'work':
            measure_unpack(image)
        else:
            for case in ('normal', 'again', 'short', 'error', 'zero', 'over', 'duplicate', 'wrong_fetch',
                         'timeout', 'corrupt', 'no_clocks', 'end', 'end_short', 'end_again', 'end_error',
                         'no_ready', 'error_timeout', 'error_guard', 'error_boundary'):
                schedule.direct(image, case)
    else:
        for path in (ats/'model/zephyr/zephyr.elf', uma/'image/app.elf'):
            print(hashlib.sha256(path.read_bytes()).hexdigest(), path, flush=True)
        live.main(ats, args.mode, peer_dir=uma)


def measure_unpack(image):
    board = schedule.session(image)
    cpu = board.cpu
    v = schedule.v
    stamp = board.sym['p4_stamp219'] & ~1
    counts = []
    count = None

    def instruction(c, pc, size, _):
        nonlocal count
        if pc == stamp:
            tag = c.reg_read(v.R)
            if tag == 0:
                assert count is None
                count = 0
                return
            if tag == 1:
                assert count is not None
                counts.append(count)
                count = None
        if count is not None:
            count += 1

    payload = bytes((i*37 + i//256) & 255 for i in range(4637))
    q = schedule.request(2, 0, len(payload))
    board.start([q, q])
    assert board.index == 4 and not board.error
    hook = cpu.hook_add(v.unicorn.UC_HOOK_CODE, instruction)
    schedule.step(board, schedule.batch(schedule.GEN, payload, 0))
    cpu.hook_del(hook)
    assert board.index == 0 and len(counts) == 1 and count is None
    schedule.step(board, schedule.m.frame(schedule.m.FETCH, schedule.GEN, 2, 1, bytes(4)))
    schedule.step(board, schedule.m.frame(102, schedule.GEN, 2, 1))
    assert not board.error and board.sink == payload
    board.call('stop217')
    assert board.sockets == board.closes and board.allocs == board.frees and not board.scratch
    print(f'PASS linked UMA unpack-window ARM instructions={counts[0]} bytes={len(payload)}')


if __name__ == '__main__':
    main()
