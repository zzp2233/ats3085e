"""Offline PAIR compatibility and negative tests using actual UMA ARM code."""
import argparse
from pathlib import Path
from struct import pack_into

from compare import Board, check_peer, m
from test216 import arm, idle


def dual_cases(elf, enabled):
    q, slots = arm(1, 2, bytes(range(256))*16)
    fetch = m.request(1, m.FETCH, 2)

    def both(q2):
        return m.frame(m.ARM, 1 ^ 0x9e3779b9, 2, 1, q + q2)

    def fresh():
        board = Board(elf)
        board.begin(1)
        return board

    good = both(fetch)
    board = fresh()
    rc, second = board.pair(good, slots=slots)
    if not enabled:
        assert rc == -217 and not board.bursts and not board.tx
        idle(board)
        print('PASS unsupported compound request rejected before DATA')
        return
    first = bytes(board.cpu.mem_read(board.sym['lc_tx1']+64, 512))
    assert not rc and first == second and m.words(first[16:])[7] == 4096
    assert board.bursts == 1
    assert not board.pair(m.wire(q, True))[0]
    assert board.exchange(fetch) == (0, first[16:480])
    assert board.control(1, m.CANCEL)[22] == 1  # CANCEL after DATA is always pending
    idle(board)
    print('PASS independently generated first and second answers, cache and drain')
    for name, extra in [('seq',m.request(1,m.FETCH,3)), ('win',m.request(1,m.FETCH,2,win=1)),
                        ('op',q), ('gen',m.request(2,m.FETCH,2)),
                        ('ack',m.request(1,m.FETCH,2,ack=1)), ('length',fetch[:-1])]:
        board = fresh()
        assert board.pair(both(extra), slots=slots)[0] == -217
        assert not board.bursts and not board.tx
        idle(board)
        print('PASS invalid embedded', name)
    for fault in ('guard', 'ready', 'boundary', 'timeout', 'resume', 'prepare'):
        board = fresh()
        board.fault = fault
        assert board.pair(good, slots=slots)[0] < 0
        idle(board)
        print('PASS compound FILE10 rejected', fault)
    board = fresh()
    assert not board.pair(good, slots=slots)[0]
    tx = board.tx
    assert board.pair(good, slots=slots)[0] == -217 and board.tx == tx and board.bursts == 1
    idle(board)
    print('PASS duplicate ARM blocked without repeated writes')


def test(elf, enabled):
    poll = m.request(1, m.POLL, 2)
    fetch = m.request(1, m.FETCH, 2)

    def fresh():
        board = Board(elf)
        board.begin(1)
        rc, reply = board.pair(m.wire(poll))
        assert not rc and board.live and not m.words(reply[16:])[25]
        return board, reply

    def closed(board):
        assert not board.live and board.allocs == board.frees and not board.scratch

    board, original = fresh()
    assert not board.pair(m.wire(poll, True))[0]
    assert board.exchange(fetch) == (0, original[16:480])
    assert not board.control(1, m.CANCEL)[22]
    closed(board)
    print('PASS ordinary drain and FETCH')
    board, original = fresh()
    before = (board.tx, board.rx)
    rc, reply = board.pair(m.wire(fetch))
    if not enabled:
        assert rc == -217
        closed(board)
        print('PASS old peer rejects paired FETCH')
        return
    assert not rc and reply == original and (board.tx, board.rx) == before
    assert not board.pair(m.wire(fetch, True))[0]
    assert not board.control(1, m.CANCEL)[22]
    closed(board)
    print('PASS cached response byte-for-byte, no extra SDK transaction')

    wrong_id = bytearray(fetch)
    pack_into('<I', wrong_id, 16, 2)
    damaged = bytearray(m.wire(fetch))
    damaged[510] ^= 1
    for name, first, other in [
        ('stale sequence', m.wire(m.request(1, m.FETCH, 1)), None),
        ('future sequence', m.wire(m.request(1, m.FETCH, 3)), None),
        ('wrong generation', m.wire(m.request(2, m.FETCH, 2)), None),
        ('wrong id', m.wire(wrong_id), None),
        ('wrong opcode', m.wire(poll), None),
        ('mismatched pair', m.wire(fetch), m.wire(poll)),
        ('bad CRC', damaged, None),
        ('duplicate FETCH', m.wire(fetch), None),
    ]:
        board, original = fresh()
        if name == 'duplicate FETCH':
            assert board.pair(first) == (0, original)
        assert board.pair(first, other)[0] == -217
        closed(board)
        print('PASS', name)
    for name, fields in [('window', dict(win=1)), ('length', dict(length=1)),
                         ('offset', dict(off=1)), ('ack', dict(ack=1))]:
        board, original = fresh()
        before = (board.tx, board.rx)
        bad = m.request(1, m.FETCH, 2, **fields)
        rc, reply = board.pair(m.wire(bad))
        assert not rc and m.words(reply[16:])[25] == -1 and reply != original
        assert (board.tx, board.rx) == before
        assert not board.pair(m.wire(bad, True))[0]
        assert not board.control(1, m.CANCEL)[22]
        closed(board)
        print('PASS bad FETCH', name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('peer_root', type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    for mode in ('ref_peer', 'fused_peer', 'burst_peer'):
        elf = check_peer(args.peer_root / mode)
        test(elf, mode != 'ref_peer')
        dual_cases(elf, mode == 'burst_peer')
    print('PASS paired FETCH compatibility and negative cases, synthetic only')
