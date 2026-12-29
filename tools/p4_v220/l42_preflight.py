"""Replay archived clean/bad transactions and exercise the partial/no-END path offline."""
import json
import tempfile
from pathlib import Path

from l42_audit import OLD, require
from l42_trace import records, report, safe_line


def main():
    trials = {}
    for directory in sorted((OLD/'tmp').glob('http-post*')):
        data = report(directory)
        bad = directory.name.startswith('http-post-bad_')
        require(bool(data['gaps']) == bad, 'archived classification')
        if bad:
            require('control/guard' in data['gaps'] and any('rc=-217' in s for s in data['peer_evidence']),
                    'historical guard evidence')
        trials[directory.name] = data

    reference = OLD/'tmp/http-post_20261228_215320_503098'
    peer = records(reference,6)
    quiet = peer[:3]
    stop = [r for r in peer if r.startswith(b'SPI DMA Q217_STOP ')]
    partial = [b'Q217 PARTIAL tid=738740211 slot=1 first_seen=1 first_done=0 ready=0/1',
               *(s.replace(b'Q217_STOP',b'Q217_PREFILL') for s in stop),
               *(s.replace(b'Q217_STOP',b'Q217_TIMEOUT') for s in stop),
               b'Q217 NEXT pre_rx=00000010 pre_tx=00000020 end_rx=00000030 end_tx=00000040']
    require(all(safe_line(s) == s for s in partial) and safe_line(b'arbitrary unlisted data') is None,
            'whitelist')
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d/'COM4.tsv').write_bytes(b'1\tQT RESULT tid=738740211 hold_ms=9230 groups=0 crc=2f3d2305 samples=1 ret=-77\n'
            b'2\tQT S 0 block=12 ctrl=b0000078 status=0000005c selected=4294967290 completed=5 pending=00100000 rxrem=512 txrem=0\n')
        def simulate(lines):
            (d/'COM6.tsv').write_bytes(b''.join(str(i).encode()+b'\t'+s+b'\n' for i,s in enumerate(lines)))
            return report(d)
        stopped = b'SPI DMA task suspended ret=-216; reboot before retry'
        data = simulate(quiet + partial + [stopped])
        align = data['partial_alignment']
        require(data['gaps'] and align['tid_matches_host'] and align['first_pair_arm'] and align['trace_complete']
                and align['ready_toggled'] and len(data['selected_completed']) == 1 and
                stopped.decode() in data['peer_evidence'], 'partial snapshot')
        trials['simulated_partial_no_END'] = data
        require(not simulate(quiet+partial[:-1])['partial_alignment']['trace_complete'], 'missing NEXT')
        mismatch = [partial[0].replace(b'738740211',b'738740212')]+partial[1:]
        result = simulate(quiet+mismatch)['partial_alignment']
        require(not result['tid_matches_host'] and not result['first_pair_arm'], 'stale TID')
    print(json.dumps(trials,indent=2))


if __name__ == '__main__':
    main()
