"""Check L87 compact replies across both ARM binaries, with offline TLS and SDK."""
import argparse
from binascii import crc_hqx
from pathlib import Path
import struct
import tempfile

import ring_live_review as live
from ring import b, m, v

CAP = 0x02190087
PREVIOUS = 0x02190076


def crc(data):
    return struct.pack('<H', crc_hqx(data, 65535))


def expand(payload):
    assert len(payload) == 128
    return payload[:120] + bytes(384) + payload[120:]


def corrupt(wire, fault):
    p = bytearray(wire)
    n = 256
    if fault in ('length255', 'length257'):
        n = int(fault[-3:])
        struct.pack_into('<I', p, 148, n)
    elif fault == 'index':
        p[140] ^= 1
    elif fault == 'outer':
        p[408] ^= 1
        return bytes(p)
    elif fault == 'cached_crc':
        p[406] ^= 1
    elif fault == 'witness':
        p[400] ^= 1
    else:
        # Keep both levels of CRC valid to test semantic rejection.
        offset = {'cached_bytes': 16+17*4, 'rxn': 64, 'seq': 8}[fault]
        for start in ((280,) if fault == 'cached_bytes' else (152, 280)):
            p[start+offset] ^= 1
            p[start+126:start+128] = crc(expand(p[start:start+128])[:480])
    p[152+n:154+n] = crc(p[128:152+n])
    return bytes(p)


class Upload(live.Upload):
    corrupt_once = ''

    def begin(self):
        self.compact = self.long = 0
        super().begin()
        if 'compact219' in self.board.sym and not getattr(self, 'compact_hook', False):
            pc = self.board.sym['compact219'] & ~1
            self.board.cpu.hook_add(v.unicorn.UC_HOOK_CODE, self.snapshot, begin=pc, end=pc)
            self.compact_hook = True

    def snapshot(self, cpu, addr, size, arg):
        self.original = bytes(cpu.mem_read(cpu.reg_read(v.R), 1024))

    def record(self, raw):
        super().record(raw)
        self.lengths[m.words(raw[16:])[9]] += 1

    def block(self, raw):
        peer = self.board
        if not peer.suspended:
            return super().block(raw)
        wire, i = peer.miso, peer.index
        q = m.words(self.current[16:])
        magic, gen, seq, index, off, n = struct.unpack_from('<6I', wire, 128)
        assert (magic, gen, seq, index, off) == (0x02190001, q[3], q[5], i, q[8])
        assert wire[152+n:154+n] == crc(wire[128:152+n])
        if i or n != 256:
            assert n == (352, 352, 320, 0, 0)[i]
            result = super().block(raw)
            if i == 2:
                data = b''.join(self.pieces)
                assert data == self.original and m.words(data[16:])[12] > 0
                self.long += 1
            return result
        assert self.hz == 8000000 and self.remaining == 1 and not self.park
        assert not self.pieces
        first, second = expand(wire[152:280]), expand(wire[280:408])
        assert first + second == self.original and first == second
        assert first[510:] == crc(first[:480]) and first[504:508] == struct.pack('<I', 0xa35ce719)
        assert first[2] == m.REPLY and struct.unpack_from('<IIHH', first, 4) == (gen, seq, 1, 464)
        reply = m.words(first[16:])
        assert not reply[12] and not reply[25]
        assert reply[7] == self.accepted and reply[8] == len(peer.sink)
        self.credit = reply[10]
        assert 0 <= self.credit == 9600 - (reply[7]-reply[8])
        self.peak = max(self.peak, reply[7]-reply[8])
        self.blocks += 1
        self.data_blocks += 1
        self.remaining -= 1
        self.reply_frames += 2
        self.compact += 1
        fault = self.corrupt_once
        if self.peer.count:
            fault = self.damage or ('outer' if self.case == 'bad_crc' else fault)
        if fault and not self.mutated:
            wire = corrupt(wire, fault)
            self.mutated = 1
        peer.consume(raw)
        peer.tick += 1
        peer.advance(peer.cpu.reg_read(v.PC))
        assert peer.error or peer.index == 3
        return wire

    def report(self):
        peer = self.board
        arms, polls = self.counts[m.ARM], self.counts[m.POLL]
        assert arms == peer.bursts == self.long + self.compact and self.compact > 0
        assert self.reply_frames == arms*2 and not peer.error
        assert self.counts[m.FETCH] == arms+polls and self.fused == polls
        assert self.accepted == len(peer.sink) and self.max_writes == 1 and self.peak <= 9600
        assert peer.runs == peer.resumes and self.counts[m.CLOSE] == 1 and not self.counts[m.CANCEL]
        pairs = 2*(sum(self.counts.values())-2*arms)-polls+peer.runs
        assert self.data_blocks == 14*arms - 2*self.compact
        assert self.blocks == self.data_blocks+2*pairs and self.grants == 5*arms+pairs-2*self.compact
        pos, records = 0, []
        while pos < len(peer.sink):
            kind, _, length = struct.unpack_from('>BHH', peer.sink, pos)
            pos += length + 5
            if kind == 23:
                records.append(length + 5)
        assert pos == len(peer.sink)
        full, tail = divmod(len(self.data), 4608)
        expected = [4637]*full + ([tail+29] if tail else [])
        assert records[1:] == expected, (len(records), records[:4], records[-3:])
        return dict(tls_up=self.accepted, arms=arms, polls=polls, fetch=arms+polls, peak=self.peak,
                    pairs=pairs, packed=self.data_blocks, frames=self.blocks, runs=peer.runs,
                    switches=2*peer.runs, tx_calls=peer.tx, max_writes=self.max_writes,
                    sleeps=self.waits, shift_us=512*self.data_blocks+2048*pairs,
                    compact=self.compact, nonempty=self.long, arm_sizes=self.lengths.most_common(10),
                    body_records=len(records)-1, full_records=records.count(4637))


old_mismatch = live.mismatch


def mismatch(elf, ctx, ca, peer, root):
    old_mismatch(elf, ctx, ca, peer, root)
    board = live.Peer(peer)
    for op, seq in ((m.CAP, 0), (m.OPEN, 1)):
        req = m.request(1, op, seq)[:-4] + struct.pack('<I', PREVIOUS)
        assert board.exchange(req) == (-1, b'')
        assert not (board.lookups or board.live or board.sockets or board.queued or board.runs)
    prev = peer.parents[3]/'l86/release_peer/image/app.elf'
    assert b.SHA(prev.read_bytes()) == '0a04548aef37f02afb2ff1fba6b00397ac5b0ccc9d8fe73daf55309e1031d08c'
    print('SHA256', b.SHA(prev.read_bytes()), prev)
    folder = root/'previous'
    folder.mkdir()
    d = Upload(elf, ctx, ca, 'good', prev, folder)
    result = d.execute()
    assert result[0] and not d.legacy and not d.completes
    assert d.counts == {m.CAP:1} and not d.board.sockets and not d.board.lookups
    assert not d.data_blocks and not d.proofs[0][1]
    print('PASS L86/L87 mismatches both ways, zero DNS, socket, body or fallback', result)


def eligibility(peer):
    board = live.Peer(peer)
    # Exercise the actual 503 predicate even on bytes no legitimate peer sets.
    frame = bytearray(i % 255 + 1 for i in range(512))
    frame[64:68] = bytes(4)
    frame[120:504] = bytes(384)
    original = bytes(frame + frame)
    board.cpu.mem_write(m.SCRATCH, original)
    assert board.call('compact219', m.SCRATCH) == 1
    assert board.cpu.mem_read(m.SCRATCH, 256) == (frame[:120]+frame[504:])*2
    cases = 0
    for offset in (0, 512):
        for k in (*range(64,68), *range(120,504)):
            data = bytearray(original)
            data[offset+k] = 1
            board.cpu.mem_write(m.SCRATCH, bytes(data))
            assert board.call('compact219', m.SCRATCH) == 0
            assert board.cpu.mem_read(m.SCRATCH, 1024) == data
            cases += 1
    print('PASS 503 compact eligibility', cases, 'nonzero bytes prevented compression', flush=True)


class FastReply(live.FullPeer):
    """Deliver the server's TLS reply before the recv in the same SDK pump."""
    def hook(self, cpu, addr, size, name):
        if name != 'send' or not self.running:
            return super().hook(cpu, addr, size, name)
        before = len(self.sink)
        super().hook(cpu, addr, size, name)
        sent = bytes(self.sink[before:])
        endpoint = self.upload.peer
        feed = endpoint.feed
        self.source += feed(sent)

        def already_fed(data):
            assert data == sent
            endpoint.feed = feed
            return b''

        endpoint.feed = already_fed


def malformed(out, peer_dir):
    elf, peer = live.inspect(out, peer_dir=peer_dir)
    eligibility(peer)
    m.Board = live.Peer
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)
        m.Board = FastReply
        early = Upload(elf, ctx, ca, 'good', peer, root, 65537)
        early.board.upload = early
        assert early.execute() == (0, 1, 0, 2, 1)
        assert early.proofs == [(0, len(early.data), b.SHA(early.data))]
        report = early.report()
        assert report['nonempty'] > 0
        print('PASS same-pump reply, four segments', report['nonempty'], 'compact', report['compact'])
        m.Board = live.Peer
        for fault in ('length255', 'length257', 'index', 'seq', 'witness', 'rxn',
                      'cached_crc', 'cached_bytes', 'outer'):
            folder = root/fault
            folder.mkdir()
            d = Upload(elf, ctx, ca, 'good', peer, folder, 65537)
            d.corrupt_once = fault
            result = d.execute()
            assert d.mutated == 1 and result[0] and result[1:3] == (1, 0)
            assert not d.completes and not d.proofs[0][1]
            retry = Upload(elf, ctx, ca, 'legacy', peer, folder, 65537)
            rc, puts, legacy, _, complete = retry.execute()
            assert rc and not (puts or legacy or complete)
            print('PASS reject', fault, result, 'no PUT replay', flush=True)
    print('PASS compact', out.name.upper(), 'synthetic TLS and SDK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--peer-dir', choices=['release_peer','release_final'], default='release_final')
    parser.add_argument('mode', choices=('smoke','mismatch','faults','full','eof','pressure',
                                         'physical','transport','deadlines','compact'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    out = args.out.resolve()
    flags = (out/args.peer_dir/'command.txt').read_text(encoding='utf8').split()
    assert all('P4_V219_'+x+'=1' in flags for x in ('SHARED_CRC','PROFILE_RAM','COMPACT'))
    assert 'P4_V219_COMPACT:BOOL=ON' in (out/'model/CMakeCache.txt').read_text(encoding='utf8')
    live.Upload, live.CAP, live.mismatch = Upload, CAP, mismatch
    if args.mode == 'compact':
        malformed(out, args.peer_dir)
    else:
        live.main(out, args.mode, peer_dir=args.peer_dir)
