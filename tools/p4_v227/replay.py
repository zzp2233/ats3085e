"""Exercise L89/L90 ownership and backpressure using freshly linked ARM ELFs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/p4_v219'))
import ring_schedule_review as schedule
from board_evidence import ENTRY, HEAD, sha

b, m, live = schedule.b, schedule.m, schedule.live
BODY = 65537
SCENARIOS = ('pressure', 'stalled', 'close-lost', 'early', 'warm', 'warm-full')


class PressurePeer(schedule.FullPeer):
    mode = ''
    blocked = short_writes = 0

    def hook(self, cpu, pc, size, name):
        if name != 'send' or not self.mode or len(self.sink) < 5200:
            return super().hook(cpu, pc, size, name)
        v = schedule.v
        fd, address, length, flags = (cpu.reg_read(v.R + i) for i in range(4))
        assert fd == 7 and 0 < length <= 9600 and not flags
        self.tx += 1
        if self.mode == 'stalled' or self.blocked < 32:
            self.blocked += 1
            self.errno, sent = 11, -1
        else:
            sent = min(length, 997)
            self.short_writes += sent < length
            self.sink.extend(cpu.mem_read(address, sent))
        cpu.reg_write(v.R, sent & v.MASK)
        cpu.reg_write(v.PC, cpu.reg_read(v.LR))


class EarlyReply(b.Endpoint):
    def feed(self, raw):
        incoming = super().feed(raw)
        if self.count and not self.sent:
            self.sock.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
            self.sent = True
            incoming += self.tx.read()
        return incoming


class Trial(schedule.Upload):
    scenario = ''
    control_op = None
    lost_close = False

    def __init__(self, *args):
        super().__init__(*args)
        self.reads = Counter()
        self.zero_credit_polls = 0
        self.transactions = []

    def begin(self):
        self.reads.clear()
        self.frames_by_hz = Counter()
        self.previous_runs = self.board.runs
        self.previous_resumes = self.board.resumes
        self.zero_credit_polls = 0
        super().begin()
        if self.scenario in ('pressure', 'stalled'):
            self.board.mode = self.scenario
        if self.scenario == 'early':
            self.peer = EarlyReply(self.ctx, 1, self.data, self.case)

    def hook(self, cpu, pc, size, name):
        if name == 'source' and self.bus:
            off, count = (cpu.reg_read(b.R[i]) for i in (1, 3))
            self.reads[off, count] += 1
        if name == 'z_impl_k_sleep' and self.scenario == 'stalled' and self.board.blocked:
            self.tick += 250
            self.board.tick += 250
        return super().hook(cpu, pc, size, name)

    def dispatch(self, pair, slots=None):
        assert pair[0][2] != m.ARM or self.credit
        self.control_op = pair[0][2]
        if self.control_op == m.POLL and self.credit == 0:
            self.zero_credit_polls += 1
        return super().dispatch(pair, slots)

    def block(self, raw):
        self.frames_by_hz[self.hz] += 1
        drop = (self.scenario == 'close-lost' and not self.lost_close and
                self.control_op == m.CLOSE and raw[2] == m.IDLE and self.remaining == 1)
        reply = super().block(raw)
        if drop:
            assert reply[2] == m.REPLY and not self.board.live and self.board.sockets == self.board.closes
            self.lost_close = True
            return bytes(512)
        return reply

    def finish(self, failed):
        peer = self.board
        self.transactions.append(dict(
            uploaded=self.peer.count, staged=self.early, reads=sum(self.reads.values()),
            arm=self.counts[m.ARM], poll=self.counts[m.POLL], close=self.counts[m.CLOSE],
            cancel=self.counts[m.CANCEL], queued_wire=self.accepted, socket_wire=len(peer.sink),
            max_reply_backlog=self.peak, uma_session_bytes=peer.peak, uma_heap_peak=peer.high,
            sdk_writes=peer.tx, dma_runs=peer.runs - self.previous_runs,
            dma_resumes=peer.resumes - self.previous_resumes,
            clock_us=sum(frames * 4096 * 1000000 // hz for hz, frames in self.frames_by_hz.items()),
            zero_credit_polls=self.zero_credit_polls, injected_eagain=peer.blocked,
            sdk_short=peer.short_writes, bus_fault=bool(failed)))
        if self.scenario == 'early':
            # The fixture server admitted a prefix only. Its HTTP error does not
            # imply the source is complete or that a new PUT is permitted.
            self.peer.sent = False
        super().finish(failed)


def resources(trial):
    board = trial.board
    for name in ('pipe219', 'link25', 'bridge'):
        assert not any(trial.u.mem_read(trial.s[name], trial.sizes[name])), name
    assert not board.scratch and board.allocs == board.frees and board.sockets == board.closes
    assert board.nodes == board.released and not board.queued
    return board.allocs, board.frees, board.sockets, board.closes


def journal(folder):
    data = (folder / 'P4RECOV.LOG').read_bytes()
    count, anchor = HEAD.unpack((folder / 'head.nv').read_bytes())
    assert len(data) == count * ENTRY.size
    tail = bytes(32)
    records = []
    for at in range(0, len(data), ENTRY.size):
        raw = data[at:at + ENTRY.size]
        magic, rid, previous, phase, *_ = ENTRY.unpack(raw)
        assert magic == b'P4R1' and previous == tail
        tail = sha(raw)
        records.append((rid.rstrip(bytes(1)).decode(), phase))
    assert tail == anchor
    return data, records


def follow(trial, case, rid):
    record_id, = trial.words_at(b.ats.RECORD + 16, 1)
    trial.u.mem_write(record_id, rid.encode() + bytes(1))
    previous_id = b.ID
    b.ID = rid
    trial.case = case
    trial.index = trial.inits = trial.completes = trial.devices = trial.puts = 0
    io = trial.table
    if case == 'reconcile_done':
        # Set reconcile_only in the existing synthetic p4_io table.
        trial.u.mem_write(b.IO, io[:-4] + b.pack(1))
        trial.index = len(trial.parts) - 1  # The mock server already credited this ID.
    try:
        return trial.execute()
    finally:
        trial.u.mem_write(b.IO, io)
        b.ID = previous_id


def warm_full(elf, peer, ctx, ca, root):
    folder = root / 'warm-full'
    folder.mkdir()
    size = b.ats.TOTAL
    trial = Trial(elf, ctx, ca, 'good', peer, folder, size)
    initial_id = b.ID
    second_id, third_id = (str(int(initial_id) + delta) for delta in (1, 2))
    full_proof = (0, size, b.SHA(trial.data))
    assert trial.execute() == (0, 1, 0, 2, 1)
    assert resources(trial) == (1, 1, 1, 1)
    first_data, records = journal(folder)
    assert records == [(initial_id, phase) for phase in (0, 1, 2, 3)]

    # Keep both emulators, transport state and the independent anchor alive.
    queried = follow(trial, 'reconcile_done', initial_id)
    assert queried == (0, 0, 0, 1, 0), (queried, trial.events[-5:])
    assert journal(folder)[0] == first_data and resources(trial) == (1, 1, 1, 1)

    trial.scenario = 'close-lost'
    assert follow(trial, 'good', second_id) == (-1010, 1, 0, 1, 0)
    assert trial.lost_close and resources(trial) == (2, 2, 2, 2)
    after_loss, records = journal(folder)
    assert after_loss.startswith(first_data)
    assert records[-2:] == [(second_id, 0), (second_id, 1)] and len(records) == 6
    for rid in (second_id, third_id):
        assert follow(trial, 'good', rid) == (-1010, 0, 0, 0, 0)
        assert resources(trial) == (2, 2, 2, 2) and journal(folder)[0] == after_loss
    assert trial.proofs == [full_proof, full_proof] and len(trial.transactions) == 2
    assert [item[1:] for item in trial.events if item[0] == 'PUT_RELEASE'] == [(0, 1), (-5, 0)]
    print(json.dumps(dict(case='warm-full', first=[0,1,0,2,1], done_query=[0,0,0,1,0],
                          close_lost=[-1010,1,0,1,0], blocked_retry=[-1010,0,0,0,0],
                          journal_phases=[phase for _, phase in records],
                          resources=resources(trial), proofs=trial.proofs,
                          transactions=trial.transactions)), flush=True)


def run(elf, peer, ctx, ca, root, scenario):
    if scenario == 'warm-full':
        warm_full(elf, peer, ctx, ca, root)
        return
    folder = root / scenario
    folder.mkdir()
    trial = Trial(elf, ctx, ca, 'good', peer, folder, BODY)
    trial.scenario = scenario
    result = trial.execute()
    repeat = None
    if scenario in ('warm', 'close-lost', 'stalled'):
        repeat = follow(trial, 'good', str(int(b.ID) + 1))
    board = trial.board
    releases = [item[1:] for item in trial.events if item[0] == 'PUT_RELEASE']
    print(json.dumps(dict(case=scenario, result=result, repeat=repeat, release=releases, proofs=trial.proofs,
                          transactions=trial.transactions, sockets=board.sockets, closes=board.closes,
                          allocs=board.allocs, frees=board.frees, lost_close=trial.lost_close)), flush=True)
    resources(trial)
    assert trial.transactions
    row = trial.transactions[-1]
    if scenario == 'pressure':
        assert result == (0, 1, 0, 2, 1) and trial.proofs == [(0, BODY, b.SHA(trial.data))]
        assert row['injected_eagain'] == 32 and row['zero_credit_polls'] and row['sdk_short']
        assert row['max_reply_backlog'] == 9600 and row['queued_wire'] == row['socket_wire']
        assert sum(trial.reads.values()) == len(trial.reads) == (BODY + 4607) // 4608
        assert releases == [(0, 1)]
    elif scenario == 'stalled':
        assert result == (-1010, 1, 0, 1, 0) and releases[0][1] == 0
        assert repeat == (-1010, 0, 0, 0, 0) and len(trial.transactions) == 1
        assert row['zero_credit_polls'] and row['queued_wire'] > row['socket_wire']
        assert 0 < row['uploaded'] < BODY
    elif scenario == 'close-lost':
        assert result == (-1010, 1, 0, 1, 0) and trial.lost_close
        assert repeat == (-1010, 0, 0, 0, 0) and len(trial.transactions) == 1
        assert row['close'] == 1 and not row['cancel'] and releases[0][1] == 0
        assert trial.proofs == [(0, BODY, b.SHA(trial.data))]
    elif scenario == 'early':
        assert result == (-1009, 1, 0, 1, 0) and releases == [(0, 1)] and row['cancel'] == 1
        assert 0 < row['uploaded'] < BODY
    else:
        assert repeat == result == (0, 1, 0, 2, 1) and releases == [(0, 1)] * 2
        assert trial.proofs == [(0, BODY, b.SHA(trial.data))] * 2
        assert board.sockets == 2 and board.allocs == 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ats_build', type=Path)
    parser.add_argument('uma_build', type=Path)
    parser.add_argument('cases', nargs='*', default=SCENARIOS)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    if set(args.cases) - set(SCENARIOS):
        parser.error('unknown case')
    out, peer_out = args.ats_build.resolve(), args.uma_build.resolve()
    assert not any(flag.startswith('P4_V225_DATA_UNPACK=') for flag in (peer_out / 'command.txt').read_text().split())
    live.CAP = schedule.compact.CAP
    m.Board = PressurePeer
    elf, peer = live.inspect(out, peer_dir=peer_out)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)
        for scenario in args.cases:
            run(elf, peer, ctx, ca, root, scenario)
    print('PASS', *args.cases)


if __name__ == '__main__':
    main()
