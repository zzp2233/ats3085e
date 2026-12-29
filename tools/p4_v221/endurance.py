"""Run mixed V220 uploads on one ARM device pair with a growing synthetic journal."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.21'
sys.path.insert(0, str(ROOT / 'tools/p4_v220'))
import verify as v220
from verify import b

# Each successful upload is followed by a read-only request. Faults are
# injected in the peer, not by changing the application's expected status.
CASES = ('good', 'legacy', 'lost', 'complete_lost', 'multi', 'reply_eof')
SIZES = (4097, 8193, 8193, 481, 8193, 480)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Soak(v220.Device):
    def disk(self, u, pc, size, name):
        if name == 'fs_read':
            self.reads += 1
        if name == 'nvram_config_set':
            self.writes += 1
        return super().disk(u, pc, size, name)

    def prepare(self, number, case, size):
        # Preserve both CPUs, memory, clocks, and allocator counters. Reset
        # only host-side per-request bookkeeping and synthetic server inputs.
        assert not self.bus and not self.files and self.peer is None
        assert not self.remaining and self.reply is None and self.arm is None
        self.reads = self.writes = self.puts = self.legacy = self.devices = 0
        self.inits = self.completes = self.blocks = self.grants = 0
        self.events, self.flow, self.proofs, self.legacy_bytes = [], [], [], []
        self.case = self.fail = case
        self.parts = [0, 37, 4097, size] if case == 'multi' else [0, size]
        self.index = int(case == 'reconcile_done')
        self.data = b.DATA[:size]
        b.ID = f'{number:014d}'
        self.u.mem_write(b.BASE + 0x3500, b.ID.encode() + b'\0')
        self.u.mem_write(b.BASE + 0x3500 + 4*128, b.SHA(self.data).encode() + b'\0')
        self.u.mem_write(b.ats.RECORD + 8, b.pack(size))
        self.table = self.table[:-8] + b.pack(int(case != 'legacy'), int(case == 'reconcile_done'))
        self.u.mem_write(b.IO, self.table)

    def check(self, number, case, size):
        self.prepare(number, case, size)
        rc, puts, legacy, inits, completes = self.execute()
        assert (rc, puts, inits, completes) == b.CASES[case], (case, self.events)
        assert legacy == int(case == 'legacy') and ('SYNC_SUCCESS', 0, size) in self.events
        assert self.u.mem_read(b.IO, len(self.table)) == self.table
        if case == 'reconcile_done':
            assert not self.proofs and not self.legacy_bytes and self.writes == 0
        else:
            expected = [(a, z-a, b.SHA(self.data[a:z])) for a, z in zip(self.parts, self.parts[1:])]
            assert (self.proofs or self.legacy_bytes) == expected
            assert self.writes == 3 + len(expected)
        peer = self.board
        assert peer.sockets == peer.closes and peer.allocs == peer.frees
        assert not peer.live and not peer.scratch and not peer.queued
        assert not peer.call('uma217_dns_busy') and peer.nodes == peer.released
        assert self.spare >= 1024 and peer.stack() < 4096
        return dict(id=number, case=case, size=size, puts=puts, legacy=legacy, inits=inits,
                    completes=completes, blocks=self.blocks, reads=self.reads, writes=self.writes,
                    sockets=peer.sockets, closes=peer.closes, allocations=peer.allocs,
                    frees=peer.frees, dns_nodes=peer.nodes, dns_frees=peer.released,
                    tls_heap_bound=self.heap, worker_spare=self.min_spare,
                    uma_dynamic_peak=peer.high, uma_stack_used=peer.stack())


def verify_chain(volume, count):
    log = (volume/'P4RECOV.LOG').read_bytes()
    head = (volume/'head.nv').read_bytes()
    assert len(log) == 160 * count
    previous = bytes(32)
    for start in range(0, len(log), 160):
        entry = log[start:start + 160]
        assert entry[:4] == b'P4R1' and entry[20:52] == previous
        previous = hashlib.sha256(entry).digest()
    assert head == struct.pack('<I', count) + previous
    return log, head


def run(ats, uma, output, rounds):
    output.mkdir(exist_ok=False, parents=True)
    rows = []
    holds = 0
    with tempfile.TemporaryDirectory(dir=output) as scratch, (output/'calls.jsonl').open('x') as log:
        volume = Path(scratch)
        ctx, ca = b.fixture(volume, 'RSA', chain=True)
        device = Soak(ats, ctx, ca, 'good', uma, volume)
        for i in range(rounds * len(CASES)):
            case, size = CASES[i % len(CASES)], SIZES[i % len(CASES)]
            for mode in [case, 'reconcile_done']:
                row = device.check(i+1, mode, size)
                # One read per existing journal record plus the read-back
                # of each new record. This catches repeated DONE writes.
                holds += row['writes']
                assert row['reads'] == holds
                snapshot = verify_chain(volume, holds)
                if mode == 'reconcile_done':
                    assert snapshot == before
                else:
                    before = snapshot
                rows.append(row)
                print(json.dumps(row), file=log, flush=True)
            if (i+1) % len(CASES) == 0:
                print('PASS', i+1, 'recordings,', len(rows), 'calls,', holds, 'records', flush=True)
        # Start from the oldest completed ID using fresh CPU state.
        cold = Soak(ats, ctx, ca, 'good', uma, volume)
        cold.min_spare = None
        cold_row = cold.check(1, 'reconcile_done', SIZES[0])
        assert cold_row['reads'] == holds and verify_chain(volume, holds) == before
        print(json.dumps(dict(cold_row, cold=True)), file=log)
    summary = dict(scope='offline_only', ats=sha(ats), uma=sha(uma), tool=sha(Path(__file__)),
                   same_boot_calls=len(rows), cold_rechecks=1, cases=Counter(r['case'] for r in rows),
                   payload_bytes=sum(r['size'] for r in rows if r['case'] != 'reconcile_done'),
                   prior_entries=holds, journal_bytes=160*holds, last_scan_bytes=160*cold_row['reads'],
                   read_calls=sum(r['reads'] for r in rows)+cold_row['reads'],
                   peak={k: max(r[k] for r in rows) for k in
                         ('tls_heap_bound','uma_dynamic_peak','uma_stack_used')},
                   min_worker_spare=min(r['worker_spare'] for r in rows),
                   same_boot_totals={k:rows[-1][k] for k in
                                     ('sockets','closes','allocations','frees','dns_nodes','dns_frees')},
                   calls_sha256=sha(output/'calls.jsonl'))
    (output/'summary.json').write_text(json.dumps(summary, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(summary))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=OUT/'b')
    parser.add_argument('--output', type=Path, default=OUT/'endurance')
    parser.add_argument('--rounds', type=int, default=16)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 1:
        parser.error('assertions and positive rounds required')
    assert 'P4_V217_LIVE:BOOL=OFF' in (args.build/'model/CMakeCache.txt').read_text('utf-8')
    run(args.build/'model/zephyr/zephyr.elf', args.build/'peer/image/app.elf', args.output, args.rounds)
