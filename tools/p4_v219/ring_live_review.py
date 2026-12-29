"""Pair a credential-free ATS ELF with the actual 503 ELF, all SDK calls simulated."""
import argparse
import json
from pathlib import Path
import struct
import tempfile

from ring import Ring, RingPeer, FullWritePeer, compare, b, m, v
from pair_live217 import LivePeer

CAP = 0x02190076


class Peer(RingPeer, LivePeer):
    def __init__(self, elf, *, approve=True):
        LivePeer.__init__(self, elf, approve=approve)
        pc = self.sym['boundary219'] & ~1
        self.cpu.hook_add(v.unicorn.UC_HOOK_CODE, self.hook, 'boundary219', begin=pc, end=pc)

    def advance(self, pc, timeout=False):
        if self.inject == 'timeout' and self.suspended:
            timeout = True
        super().advance(pc,timeout)

    def start(self, pair):
        if self.inject == 'scratch':
            self.fault = 'scratch'
        if self.inject in ('old_arm','fetch_seq','fetch_cap','magic'):
            raw = pair[0]
            body = bytearray(raw[16:140])
            if self.inject == 'old_arm':
                body = body[:60]
            else:
                body[{'fetch_seq':80,'fetch_cap':116,'magic':120}[self.inject]] ^= 1
            pair = [m.frame(m.ARM,*struct.unpack_from('<IIH',raw,4),body)]*2
        super().start(pair)


class FullPeer(Peer, FullWritePeer):
    pass


class OldPeer(LivePeer):
    error = suspended = False


class Upload(Ring):
    def dispatch(self, pair, slots=None):
        if pair[0][2] not in (m.POLL, m.ARM):
            assert struct.unpack_from('<I', pair[0], 16+56)[0] == CAP
        return super().dispatch(pair, slots)

    def record(self, raw):
        assert struct.unpack_from('<II', raw, 16+60+56) == (CAP, 0x02190001)
        super().record(raw)

    def finish(self, failed):
        super().finish(failed)
        peer = self.board
        assert peer.nodes == peer.released and not peer.queued
        assert peer.sockets == peer.closes and peer.allocs == peer.frees and not peer.scratch


def inspect(out, model_root=None, peer_dir='release_peer'):
    base = model_root or out
    model = base/'model'
    cache = (model/'CMakeCache.txt').read_text(encoding='utf8').splitlines()
    for flag in ('V217','V219_RING','V219_RING_MODEL','V219_ARM_FETCH','V219_DRAIN_FETCH',
                 'V220_RECOVERY','V218_MEASURE','V219_COMPARE'):
        assert 'P4_'+flag+':BOOL=ON' in cache, flag
    assert 'P4_V217_LIVE:BOOL=OFF' in cache and not list(model.rglob('p4_local_key.h'))
    cmds = json.loads((model/'compile_commands.json').read_text(encoding='utf8'))
    for unit in ('port.c','frame.c','adapter.c','p4_upload.c'):
        cmd, = [r['command'] for r in cmds if Path(r['file']).name == unit and '-DP4_V219_RING_MODEL=1' in r['command']]
        assert all(x not in cmd for x in ('-DP4_V217_LIVE=1','-DP4_V219_RING_LIVE=1',
                                           'P4_LOCAL_DEVICE_KEY','-DP4_V219_MEMORY=1','-DP4_V219_COALESCE=1'))
    for line in (base/'model.sha256').read_text(encoding='utf8').splitlines():
        digest, path = line.split('  ')
        assert b.SHA((compare.ROOT/path).read_bytes()) == digest, path
    elf = model/'zephyr/zephyr.elf'
    peer = compare.check_peer(out/peer_dir)
    flags = (out/peer_dir/'command.txt').read_text(encoding='utf8').split()
    for flag in ('P4_V217_LIVE=1','P4_V219_DRAIN_FETCH=1','P4_V219_RING=1',
                 'P4_V219_RING_LIVE=1','P4_V218_TIMING=1'):
        assert flag in flags, flag
    assert 'P4_V219_TX_BURST=1' not in flags and 'P4_V219_MEMORY=1' not in flags
    if model_root:
        assert 'P4_V219_SHARED_CRC=1' in flags
        assert b.SHA(elf.read_bytes()) == '11dc5bb203b369bc114dd09e590d16fa57b36205a40631e8d23417a2ef14d9dc'
    assert (compare.ROOT/'tools/p4_v219/ring.h').read_bytes().splitlines() == (
        b.UMA/'tools/p4_v217/ring219.h').read_bytes().splitlines()
    print('SHA256', b.SHA(elf.read_bytes()), elf, flush=True)
    return elf, peer


def mismatch(elf, ctx, ca, peer, root):
    # The old control request contains the original 0x02160001 value.
    board = Peer(peer)
    for op,seq in ((m.CAP,0),(m.OPEN,1)):
        req = m.request(1,op,seq)
        assert req[-4:] == struct.pack('<I',0x02160001)
        assert board.exchange(req) == (-1,b'')
        assert not (board.lookups or board.live or board.sockets or board.queued or board.runs)
    m.Board = OldPeer
    original = b.UMA/'.local/v217/live/image/app.elf'
    print('SHA256', b.SHA(original.read_bytes()), original)
    d = Upload(elf,ctx,ca,'good',original,root)
    result = d.execute()
    assert result[0] and not d.legacy and not d.completes
    assert d.counts == {m.CAP:1} and not d.board.sockets and not d.board.lookups
    assert not d.data_blocks and not d.proofs[0][1]
    print('PASS both mismatches, zero DNS, socket, body or fallback', result,flush=True)


def physical(elf,ctx,ca,peer,root):
    for fault,err in dict(scratch=-217,prepare=-215,ready=-222,guard=-209,
                          boundary=-203,timeout=-216,resume=-215,old_arm=-217,
                          fetch_seq=-217,fetch_cap=-217,magic=-217).items():
        folder = root/fault
        folder.mkdir()
        d = Upload(elf,ctx,ca,'good',peer,folder)
        d.board.inject = fault
        result = d.execute()
        assert d.board.error == err, (fault,d.board.error)
        assert result[0] and d.puts == 1 and not d.legacy and not d.completes
        assert not d.proofs[0][1] and not d.board.live and not d.board.scratch
        print('PASS ring rejected',fault,err,result,flush=True)


def transport(elf,ctx,ca,peer,root):
    wrong_name = b.other_name(root)
    _, wrong_ca = b.fixture(root,'ECDSA',chain=True)
    for case in ('wrong_name','wrong_ca','expired','port','destination','lost_time',
                 'close_error','busy','truncated_eof','lost','reply_eof'):
        folder = root/case
        folder.mkdir()
        d = Upload(elf,wrong_name if case=='wrong_name' else ctx,wrong_ca if case=='wrong_ca' else ca,
                   case,peer,folder)
        result = d.execute()
        assert not d.legacy
        if case == 'lost':
            # The timing build deliberately exits immediately on an ambiguous
            # PUT. A separate boot and POST-only command must reconcile it.
            assert result == (-1009,1,0,1,0) and d.proofs == [(0,len(d.data),b.SHA(d.data))]
            follow = Upload(elf,ctx,ca,'reconcile_full',peer,folder)
            assert follow.execute() == (0,0,0,1,1)
            check = Upload(elf,ctx,ca,'reconcile_done',peer,folder)
            assert check.execute() == (0,0,0,1,0)
        elif case == 'reply_eof':
            assert result == (0,1,0,2,1) and d.proofs == [(0,len(d.data),b.SHA(d.data))]
        else:
            assert result[0] and not d.completes
            if case not in ('close_error','busy','truncated_eof'):
                assert not any(n for _,n,_ in d.proofs)
        print('PASS TLS',case,result,flush=True)


def deadlines(elf,ctx,ca,peer,root):
    d = Upload(elf,ctx,ca,'good',peer,root)
    d.timeout_opens = 1
    result = d.execute()
    print('OPEN deadline',result,d.counts,d.events,flush=True)
    assert result == (-1011,1,0,1,0)
    assert d.counts[m.CANCEL] == 1 and d.counts[m.ARM] == 0 and d.proofs[0][1] == 0
    # Exercise actual drain timeout callback on the peer, including tick wrap.
    board = Peer(peer)
    board.tick = 0xffffffff - 100
    req = m.request(2,m.CAP)[:-4]+struct.pack('<I',CAP)
    rc,reply = board.pair(m.wire(req))
    assert not rc and m.words(reply[16:])[9] == CAP and m.words(reply[16:])[13]
    pending = board.sym['drain217']+16
    assert board.cpu.mem_read(pending,1) == b'\x01'
    board.tick += 399
    board.call('tick217')
    assert board.cpu.mem_read(pending,1) == b'\x01'
    board.tick += 1
    board.call('tick217')
    assert board.cpu.mem_read(pending,1) == b'\0'
    assert board.pair(m.wire(req,True))[0] == -217
    assert not (board.queued or board.sockets or board.live)
    print('PASS 399/400 tick drain crossing uint32 wrap',flush=True)


def main(out, mode, model_root=None, peer_dir='release_peer'):
    elf, peer = inspect(out,model_root,peer_dir)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        compare.Trial = Upload
        m.Board = FullPeer if mode in ('full','eof') else Peer
        if mode == 'mismatch':
            mismatch(elf,ctx,ca,peer,root)
        elif mode == 'faults':
            compare.faults(elf,ctx,ca,peer,root)
        elif mode == 'physical':
            physical(elf,ctx,ca,peer,root)
        elif mode == 'transport':
            transport(elf,ctx,ca,peer,root)
        elif mode == 'deadlines':
            deadlines(elf,ctx,ca,peer,root)
        else:
            case = {'eof':'reply_eof','smoke':'good'}.get(mode,'full')
            d = Upload(elf,ctx,ca,case,peer,root,65537 if case=='good' else b.ats.TOTAL)
            d.run(b.CASES[case])
            assert d.board.lookups == d.board.connects == 1
            assert d.proofs == [(0,len(d.data),b.SHA(d.data))]
            assert d.max_writes == 1
            print('ring',json.dumps(d.report(),sort_keys=True))
    print('PASS',mode,out.name.upper(),'synthetic TLS and SDK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('--model-root',type=Path)
    parser.add_argument('mode',choices=('smoke','mismatch','faults','full','eof','pressure','physical','transport','deadlines'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    main(args.out.resolve(),args.mode,args.model_root)
