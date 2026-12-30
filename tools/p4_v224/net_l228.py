"""Offline R3 CAP handoff and DL16 evidence review for L228."""
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

from test_net_l227_cold import ATS, UMA, L225
from test_net_l225_open import ConnectOnly, CAP, IDLE, R, UC_HOOK_CODE, v7

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'p4_v220'))
from spi_scope import cs_edges, span, transitions


class Replay(ConnectOnly):
    def __init__(self, case):
        super().__init__(ATS, UMA, 2, 'success')
        self.variant = case
        self.traffic = []
        self.dispatch = []
        self.host_frames = []
        self.failed_peer = False
        peer = self.peer
        # Project the three reported counters. BOOT remains the model's linked
        # handshake. The legacy full-length receive and device state are separate.
        for name, val in [('lc_slot', 1), ('lc_blocks', 7793), ('lc_pairs', 360)]:
            peer.cpu.mem_write(peer.sym[name], struct.pack('<I', val))
        for name in ('pair217', 'dispatch217', 'OsaGetTaskInfo', 'OsaTaskChangePriority'):
            addr = peer.sym[name] & ~1
            peer.cpu.hook_add(UC_HOOK_CODE, self.inspect, name, begin=addr, end=addr)
        original = peer.pair

        def pair(p, other, slots=None):
            if p[2] == CAP and case == 'mismatch':
                other = other[:504] + bytes((other[504] ^ 1,)) + other[505:]
            rc, reply = original(p, other, slots)
            self.dispatch.append({'op': p[2], 'rc': rc, 'tx_opcode': reply[2]})
            return rc, reply
        peer.pair = pair
        if case == 'priority':
            self.priority = 81

    def inspect(self, cpu, pc, size, name):
        self.traffic.append(name)

    def bus(self, cpu, pc, size, name):
        if name == 'p4_v217_block':
            tx = bytes(cpu.mem_read(cpu.reg_read(R[0]), 512))
            self.host_frames.append(tx)
            if self.variant != 'good' and tx[2] == IDLE:
                # Model the observed missing grant before the IDLE pair, not
                # a firmware retry or a physical capture of the faulty bytes.
                raise AssertionError('expected first pair failure before any IDLE slot')
            if self.variant != 'good' and tx[2] == CAP and self.first is not None:
                # ATS can finish both DMA slots while UMA rejects their contents.
                # The synchronous bridge normally propagates the peer rc too early.
                from offline_open_trace import UC_ARM_REG_LR, UC_ARM_REG_PC
                rx = cpu.reg_read(R[1])
                cpu.mem_write(rx, self.miso)
                rc, self.miso = self.peer.pair(self.first, tx)
                assert rc == -217
                self.first = None
                cpu.reg_write(R[0], 0)
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
                self.failed_peer = True
                return
        if name == 'p4_v217_grant' and self.failed_peer:
            from offline_open_trace import UC_ARM_REG_LR, UC_ARM_REG_PC
            cpu.reg_write(R[0], 0xfffffffb)
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
            return
        return super().bus(cpu, pc, size, name)


def replay():
    for path, digest in ((ATS, 'd322da62c4327348d6e7c3a46b60492af8139ccf9aa3d400897655ab894cb41e'),
                         (UMA, 'b5fa972f7443193ec679cb4fc0057e151d20a8a4ca2d02b4974b5b4fdd68164b')):
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    rows = []
    for case, p1 in (('good', False), ('mismatch', False), ('priority', False), ('mismatch', True)):
        probe = Replay(case)
        rc = probe.call('p4_l225_connect_only', int(p1))
        frames = probe.host_frames
        assert frames[0] == frames[1] and frames[0][2] == CAP
        header = struct.unpack_from('<4BIIHH', frames[0])
        req = struct.unpack_from('<15I', frames[0], 16)
        assert header == (0xac, 1, CAP, 0, 0xbc6ef373, 0, 2, 60)
        assert req == (0x50321601, 216, 1, 0xbc6ef373, 2, 0, CAP, 79 if p1 else 0, 0, 0, 2, 0, 0, 0, 0x02190087)
        assert frames[0][504:508].hex() == '19e75ca3'
        if case == 'good':
            assert rc == 0 and [f[2] for f in frames[:4]] == [CAP, CAP, IDLE, IDLE]
            assert probe.peer.lookups == probe.peer.sockets == probe.peer.closes == 1
        else:
            assert rc == -134 and len(frames) == 2
            assert [(entry['op'], entry['rc']) for entry in probe.dispatch] == [(CAP, -217)]
            assert probe.peer.lookups == probe.peer.sockets == probe.peer.closes == 0
            assert not probe.peer.queued and not probe.changes
            assert ('OsaGetTaskInfo' in probe.traffic) == (case == 'priority')
        rows.append(dict(case=case, p1=p1, ats_rc=rc, cap_header=list(header), cap_request=list(req),
                         cap_witness=frames[0][504:508].hex(), cap_crc=frames[0][510:].hex(),
                         host_ops=[f[2] for f in frames], peer_pairs=probe.dispatch,
                         first_peer_hooks=probe.traffic[:8], priority_changes=probe.changes,
                         sdk_lookups=probe.peer.lookups, sockets=probe.peer.sockets, closes=probe.peer.closes))
    return rows


def waveform(meta):
    cfg = json.loads(meta.read_text(encoding='utf-8-sig'))
    rate = cfg['frequencyHz']
    n = min(x['validBits'] for x in cfg['bin'])
    assert cfg['status'] == 'complete' and rate == 25_000_000
    rows = []
    start = None
    for tick, high in cs_edges(meta.parent / 'channel_2.bin', n):
        if not high:
            start = tick
            continue
        if start is None:
            continue
        bits = span(meta.parent / 'channel_3.bin', start - 1, tick + 1)
        clock = (bits >> 1) & ~bits & ((1 << (tick-start))-1)
        rising_count = bin(clock).count('1')
        first_rise = (clock & -clock).bit_length() - 1
        last_rise = clock.bit_length() - 1
        ready_bits = span(meta.parent / 'channel_5.bin', start, tick)
        ready_changes = (ready_bits ^ (ready_bits >> 1)) & ((1 << (tick-start-1))-1)
        rows.append(dict(start=start, end=tick, rises=rising_count,
                         sclk_hz=round(rate*(rising_count-1)/(last_rise-first_rise)) if rising_count > 1 else None,
                         initial_ready=ready_bits & 1,
                         ready_edges=[dict(sample=start+bit+1, level=(ready_bits >> (bit+1)) & 1)
                                      for bit in transitions(ready_changes)]))
        start = None
    assert [x['rises'] for x in rows] == [4096, 600, 3496]
    return dict(sample_hz=rate, windows=rows, gaps_samples=[b['start']-a['end'] for a,b in zip(rows,rows[1:])])


def main():
    base = L225.parent
    r04 = base / 'L227/L227_R04'
    meta, = r04.glob('scope/*/capture.json')
    uart = (r04 / 'round-uart.tsv').read_bytes()
    packed = [int(x) for x in re.findall(rb'P423 ATS CTL_PAIR .*? v=(\d+)', uart)]
    assert packed == [4704,9824]
    ctl = [dict(raw=v, op=v&255, slot=v>>8&3, drain=v>>10&1, completed=v>>11&3, failed=v>>13&1) for v in packed]
    print(json.dumps(dict(control_pairs=ctl, waveform=waveform(meta), linked_replay=replay()), indent=2))


if __name__ == '__main__':
    main()
