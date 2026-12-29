"""Compare guarded keyless ATS images against R10 ARM with an offline TLS peer."""
import argparse
from binascii import crc_hqx
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/p4_v220'))
from verify import Device, b
from test_live217 import Board

m = b.m
TimingPeer = m.Board


class OfflinePeer(Board):
    """Fix backpressure by SDK call index even when a PAIR drains several writes."""
    def hook(self, cpu, addr, size, name):
        if name == 'send':
            self.rand.seed(217001 + self.tx)
            self.pause = 18 <= self.tx + 1 <= 43
        elif name == 'recv':
            self.rand.seed(219001 + self.rx)
        super().hook(cpu, addr, size, name)


class FullWritePeer(OfflinePeer):
    """Keep receiver pressure unchanged. Each TX accepts the entire SDK request."""
    def hook(self, cpu, addr, size, name):
        if name != 'send':
            return super().hook(cpu, addr, size, name)
        fd, p, n, flags = [cpu.reg_read(m.v7.R+i) for i in range(4)]
        assert fd == 7 and not flags and not self.fault and 0 < n <= 9600
        self.tx += 1
        self.sink.extend(cpu.mem_read(p, n))
        cpu.reg_write(m.v7.R, n)
        cpu.reg_write(m.v7.PC, cpu.reg_read(m.v7.LR))


class Trial(Device):
    """Keep SPI opcodes, sizes, SDK pressure and timing budgets visible separately."""
    damage = ''

    def begin(self):
        self.fused = self.mutated = 0
        self.max_writes = 0
        self.lengths = Counter()
        self.compound = 0
        self.first_slot = None
        self.counts = Counter()
        self.peak = self.accepted = self.small = self.poll_credit = 0
        self.sequence = 1
        self.credit = 9600
        super().begin()

    def block(self, raw):
        if self.first_slot and self.remaining == 2:
            assert raw[2] == m.IDLE
            first, self.first_slot = self.first_slot, None
            super().block(raw)
            return first
        if self.remaining == 1 and not self.arm and raw[2] == m.FETCH and self.reply:
            # MISO is the result of the preceding ARM/POLL. Run both incoming
            # FETCH slots through the real peer's ARM code for the next reply.
            first, self.reply = self.reply, None
            self.fused += 1
            super().block(raw)
            assert self.reply
            return first
        return super().block(raw)

    def dispatch(self, pair, slots=None):
        fields = m.words(pair[0][16:])
        seq, op, off, n = fields[5], fields[6], fields[8], fields[9]
        self.counts[op] += 1
        assert (slots is not None) == (op == m.ARM)
        if op in (m.ARM, m.POLL):
            assert seq == self.sequence + 1
            self.sequence = seq
            self.board.rand.seed(217000 + seq)
            self.board.pause = 18 <= seq <= 43
            if slots:
                assert off == self.accepted and 0 < n <= min(self.credit, 4800)
                self.accepted += n
                self.small += n < 1024
            else:
                assert not n
                self.poll_credit += self.credit > 0
        elif op == m.FETCH:
            assert seq == self.sequence
        before = self.board.tx
        token = super().dispatch(pair, slots)
        dual = op == m.ARM and pair[0][14:16] == b'\x78\0'
        if op == m.ARM:
            self.lengths[n] += 1
        if dual:
            self.compound += 1
            self.counts[m.FETCH] += 1
            self.first_slot = bytes(self.board.cpu.mem_read(self.board.sym['lc_tx1']+64, 512))
            if self.break_body and m.words(self.first_slot[16:])[25]:
                # The failed send retires the session. The subsequent FETCH
                # has an error of its own and must never report success.
                assert m.words(self.reply[16:])[25]
            elif self.case == 'bad_crc' and self.peer.count:
                # The parent adapter flips the second slot's CRC after DMA.
                assert self.first_slot[:510] == self.reply[:510] and self.first_slot != self.reply
            else:
                assert self.first_slot == self.reply
        if (dual or op == m.FETCH) and self.damage and self.peer.count and not self.mutated:
            raw = bytearray(self.reply)
            if self.damage == 'cached_bytes':
                raw[16+460] ^= 1  # still a well-framed answer, must fail full memcmp
                raw[510:] = crc_hqx(raw[:16+464], 65535).to_bytes(2, 'little')
            else:
                raw[510] ^= 1
            self.reply = bytes(raw)
            self.mutated += 1
        if op in (m.ARM, m.POLL):
            self.max_writes = max(self.max_writes, self.board.tx-before)
            reply = m.words((self.first_slot if dual else self.reply)[16:])
            if not reply[25]:
                assert reply[7] == self.accepted and reply[8] == len(self.board.sink)
                self.credit = reply[10]
                self.peak = max(self.peak, self.accepted - reply[8])
                assert 0 <= self.credit == 9600 - (self.accepted - reply[8])
        return token

    def report(self):
        frames, data, peer = self.blocks, self.counts[m.ARM], self.board
        pairs = sum(self.counts.values()) * 2 - self.fused - 2*self.compound
        assert self.counts[m.FETCH] == data + self.counts[m.POLL]
        assert data == peer.bursts and self.grants == pairs + data
        assert self.accepted == len(peer.sink)
        assert frames == pairs * 2 + data * 10
        assert self.counts[m.CLOSE] == 1 and not self.counts[m.CANCEL]
        assert not self.files and not peer.live and peer.allocs == peer.frees
        return dict(decrypted=self.proofs[0][1], digest=self.proofs[0][2],
                    tls_up=self.accepted, pairs=pairs, arms=data, small=self.small,
                    polls=self.counts[m.POLL], polls_with_credit=self.poll_credit,
                    fetch=self.counts[m.FETCH], fused=self.fused, frames=frames, tx_peak=self.peak,
                    sleeps=self.waits, short_writes=peer.shorts, sdk_tx=peer.tx,
                    max_writes=self.max_writes, compound=self.compound,
                    arm_sizes=self.lengths.most_common(12),
                    shift_us=pairs*2048+data*5120)


def check_inputs(out, name):
    folder = out / name
    cache = (folder / 'CMakeCache.txt').read_text(encoding='utf8')
    for flag, expected in dict(V217=True, V217_LIVE=False, V220_RECOVERY=True,
                               V218_MEASURE=True, V219_COMPARE=True,
                               V219_COALESCE=name != 'base', V219_DRAIN_FETCH=name in ('fused','dual','ring')).items():
        assert 'P4_' + flag + ':BOOL=' + ('ON' if expected else 'OFF') in cache
    assert not (folder / 'src/main/p4_local_key.h').exists()
    elf = folder / 'zephyr/zephyr.elf'
    cmds = json.loads((folder / 'compile_commands.json').read_text(encoding='utf8'))
    app = ROOT / 'TAG_ZS3085E_241230/application/bt_watch_no_psram'
    src = [ROOT / 'tools/p4_v216/port.c', ROOT / 'tools/p4_v217/frame.c',
           ROOT / 'tools/p4_v218/stamps.c', app / 'src/main/p4_upload.c',
           app / 'src/main/p4_checkpoint.c', app / 'src/main/p4_tls/l25.c']
    for path in src:
        cmd, = [row['command'] for row in cmds if Path(row['file']).resolve() == path]
        assert '-DP4_V220_RECOVERY=1' in cmd and '-DP4_V218_MEASURE=1' in cmd
        assert ('-DP4_V219_COALESCE=1' in cmd) == (name != 'base')
        assert ('-DP4_V219_DRAIN_FETCH=1' in cmd) == (name in ('fused', 'dual','ring'))
        assert ('-DP4_V219_ARM_FETCH=1' in cmd) == (name in ('dual','ring'))
        assert ('-DP4_V219_RING=1' in cmd) == (name == 'ring')
        assert path.stat().st_mtime_ns <= elf.stat().st_mtime_ns
        print('SHA256', b.SHA(path.read_bytes()), path)
    print('SHA256', b.SHA(elf.read_bytes()), elf, flush=True)
    return elf


def faults(elf, ctx, ca, peer, root):
    def device(case, group):
        folder = root / group
        folder.mkdir(exist_ok=True)
        return Trial(elf, ctx, ca, case, peer, folder, 8193 if group == 'legacy' else 65537)

    for case, expected in [('legacy', (0, 0, 1, 2, 1)), ('good', (0, 1, 0, 2, 1))]:
        d = device(case, case)
        assert d.execute() == expected
        assert (d.proofs or d.legacy_bytes) == [(0, len(d.data), b.SHA(d.data))]
        readback = device('reconcile_done', case)
        assert readback.execute() == (0, 0, 0, 1, 0)
        print('PASS', case, 'single upload and DONE', flush=True)
    for damage in ('cached_bytes', 'cached_crc'):
        d = device('good', damage)
        d.damage = damage
        result = d.execute()
        assert d.mutated == 1 and result[0] and result[1:3] == (1, 0)
        assert not d.completes and d.board.allocs == d.board.frees
        rc, puts, legacy, _, complete = device('legacy', damage).execute()
        assert rc and not (puts or legacy or complete)
        print('PASS', damage, result, flush=True)
    for case in ('multi', 'offset', 'uploaded', 'done', 'connect', 'bad_crc',
                 'bad_token', 'lost_pending', 'complete_lost', 'mid_body', 'torn'):
        d = device('good' if case in ('mid_body', 'torn') else case, case)
        d.torn_write = case == 'torn'
        d.break_body = case == 'mid_body'
        result = d.execute()
        assert result[0] and d.puts == int(case not in ('multi','offset','uploaded','done','torn'))
        assert not d.legacy and d.completes == int(case == 'complete_lost')
        assert d.board.allocs == d.board.frees
        if case == 'mid_body':
            assert 0 < d.proofs[0][1] < len(d.data)
        if case in ('lost_pending', 'complete_lost', 'mid_body', 'torn'):
            retry = device('legacy', case)
            rc, puts, legacy, _, complete = retry.execute()
            assert rc and not (puts or legacy or complete)
        print('PASS', case, result, flush=True)


def check_peer(folder):
    peer = folder / 'image/app.elf'
    for line in (folder / 'inputs.sha256').read_text(encoding='utf8').splitlines():
        expected, path = line.split('  ')
        assert b.SHA((b.UMA/path).read_bytes()) == expected, path
    print('SHA256', b.SHA(peer.read_bytes()), peer)
    return peer


def run(out, args):
    rows = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)
        for name in args.profiles:
            paired = name in ('fused', 'burst', 'dual')
            b.m.Board = OfflinePeer if args.offline else TimingPeer
            if args.full_writes:
                b.m.Board = FullWritePeer
            mode = 'burst_peer' if name == 'dual' else name+'_peer' if paired else ('ref_peer' if args.offline else 'peer')
            peer = check_peer((args.peer_root or out) / mode)
            folder = root / name
            folder.mkdir()
            elf = check_inputs(out, 'fused' if name == 'burst' else name)
            if args.test != 'full':
                faults(elf, ctx, ca, peer, folder)
            if args.test != 'faults':
                case = 'reply_eof' if args.reply_eof else 'full'
                d = Trial(elf, ctx, ca, case, peer, folder, b.ats.TOTAL)
                d.run(b.CASES[case])
                assert d.proofs == [(0, b.ats.TOTAL, b.SHA(d.data))]
                row = d.report()
                if args.full_writes:
                    assert not row['short_writes']
                assert row['compound'] == (row['arms'] if name == 'dual' else 0)
                assert row['fused'] + row['compound'] == (row['fetch'] if paired else 0)
                assert row['max_writes'] <= (8 if name in ('burst','dual') else 1)
                print(name, json.dumps(row, sort_keys=True), flush=True)
                rows.append(row)
    if len(rows) > 1:
        base, opt = rows[:2]
        for key in ('tls_up', 'decrypted', 'digest'):
            assert base[key] == opt[key]
        for key in ('frames', 'shift_us', 'sleeps'):
            print(key, 'change', opt[key]-base[key], 'relative', opt[key]/base[key]-1)
        if args.full_writes:
            assert base == opt
        else:
            assert opt['polls_with_credit'] > base['polls_with_credit']
            assert opt['frames'] * 10 <= base['frames'] * 9
            assert opt['shift_us'] < base['shift_us']
        if len(rows) >= 3:
            fused = rows[2]
            for key in ('tls_up', 'decrypted', 'digest', 'fetch', 'arms', 'polls', 'sleeps'):
                assert opt[key] == fused[key]
            assert fused['shift_us'] == opt['shift_us'] - 2048*fused['fetch']
            print('fused relative to baseline', fused['shift_us']/base['shift_us'] - 1)
        if len(rows) >= 4:
            burst = rows[3]
            assert burst['max_writes'] > 1
            assert burst['shift_us'] <= fused['shift_us']
            if not args.full_writes:
                assert burst['shift_us'] < fused['shift_us']
            assert all(base[k] == burst[k] for k in ('tls_up', 'decrypted', 'digest'))
            print('burst relative to baseline', burst['shift_us']/base['shift_us'] - 1)
        if len(rows) == 5:
            dual = rows[4]
            assert all(dual[k] == burst[k] for k in ('tls_up', 'decrypted', 'digest', 'arms', 'polls', 'fetch'))
            assert dual['shift_us'] == burst['shift_us'] - 2048 * dual['arms']
    print('PASS', args.test, args.profiles, 'synthetic only')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('test', choices=['all', 'faults', 'full'])
    parser.add_argument('--peer-root', type=Path)
    parser.add_argument('--offline', action='store_true', help='Use keyless R10 and SDK-indexed pressure')
    parser.add_argument('--full-writes', action='store_true', help='SDK TX consumes every request in full')
    parser.add_argument('--reply-eof', action='store_true', help='Complete framed reply followed by TCP EOF')
    profiles = ['base', 'opt', 'fused', 'burst', 'dual']
    parser.add_argument('--profiles', nargs='+', choices=profiles, default=profiles[:2])
    args = parser.parse_args()
    if args.reply_eof and not args.full_writes:
        parser.error('--reply-eof requires --full-writes')
    if args.full_writes and (not args.offline or args.test != 'full'):
        parser.error('--full-writes requires --offline and a full-file run')
    if any(p in args.profiles for p in ('fused', 'burst','dual')) and not args.offline:
        parser.error('paired FETCH requires --offline')
    if not __debug__ or (len(args.profiles) != 1 and args.profiles != profiles[:len(args.profiles)]):
        parser.error('require assertions and base then opt, or one profile')
    run(args.output.resolve(), args)
