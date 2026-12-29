"""Capture one fixed-data fixture run. Requires A's verified installation receipt."""
import argparse
from pathlib import Path
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.25/L138'
sys.path.insert(0, str(ROOT/'tools/p4_v220'))
from ring_board import CASES, LOG, MARK, Capture, lock_once
from ring_scope import analyze
from board_prepare import digest


def run(args):
    out = args.output.resolve()
    receipt = json.loads(args.installed.read_text(encoding='utf-8'))
    assert receipt == dict(ats_sha256=digest(args.ats), uma_sha256=digest(args.uma),
                           network_isolated=True, pair_ready=True, storage_checked=True)
    assert '_V2.0.25_L138_' in args.ats.name and '_V2.0.25_L138_' in args.uma.name
    assert ARCHIVE in out.parents and ARCHIVE in args.installed.resolve().parents
    mode, size, crc = next(case for case in CASES if case[0] == args.mode)
    batches = (size+4636)//4637
    out.mkdir(parents=True, exist_ok=False)
    lock_once(ARCHIVE/f'{args.uma.stem}-{mode}.once.lock',
              f'L138 {mode} {size} {crc} {receipt["ats_sha256"]} {receipt["uma_sha256"]}')
    (out/'installed.json').write_text(json.dumps(receipt, indent=2), encoding='ascii')
    cmd = ("import sys;from pathlib import Path;sys.path.insert(0,'tools/p4_v220');"
           "from spi_scope import capture;capture(Path(sys.argv[1]),sys.argv[2],25000000,int(sys.argv[3]))")
    with Capture() as cap, (out/'scope.stderr.log').open('xb') as diagnostic:
        instrument = subprocess.Popen([sys.executable, '-B', '-c', cmd, str(out/'raw'), args.device,
                                       '16000' if mode == 'full' else '2000'],
                                      cwd=ROOT, stdout=subprocess.PIPE, stderr=diagnostic)
        try:
            line = instrument.stdout.readline()
            if not line or json.loads(line)['event'] != 'armed':
                raise RuntimeError('scope did not arm')
            start = cap.send(4, b'p4219ring '+mode.encode())
            try:
                terminal, _, _ = cap.wait(4, start, rb'V219R END run=([a-f0-9]{8}) rc=(-?d+) (PASS|FAIL)', 60)
                run_id = terminal[1]
                assert terminal.group(2, 3) == (b'0', b'PASS')
                proof = b' bytes=%d crc=%s' % (size, crc.encode())
                cap.wait(6, start, b'V219R UMA run='+run_id+proof+rb' PASS', 2)
                cap.wait(4, start, b'V219R ATS run='+run_id+b' seq=%d' % (batches+2)+proof+
                         rb' ms=d+ rc=0 end=0', 2)
                cap.wait(4, start, rb'V219 READY grants=%d .* blocks=%d' %
                         (3*batches+5, 12*batches+10), 2)
            finally:
                with (out/'events.tsv').open('x', encoding='ascii') as stream:
                    for row in cap.lines[start:]:
                        for pattern in (LOG, MARK):
                            if row.port in (4, 6) and (match := pattern.search(row.data)):
                                print(row.ns, row.port, match[0].decode('ascii'), sep='	', file=stream)
                                break
            if any(b'RX RECOVERY' in row.data or b'task suspended' in row.data for row in cap.lines[start:]):
                raise RuntimeError('peer recovery during fixture')
        finally:
            if instrument.wait(timeout=70):
                raise RuntimeError('scope capture failed')
    report = analyze(out/'raw', mode, False, compact=True)
    if not report['passed']:
        with_boot = analyze(out/'raw', mode, True, compact=True)
        if with_boot['passed']:
            report = with_boot
    (out/'scope.json').write_text(json.dumps(report, indent=2), encoding='ascii')
    if not report['passed']:
        raise RuntimeError('capture geometry failed')
    lock_once(out/'verified.pass', f'{run_id.decode()} bytes={size} crc={crc} batches={batches}')


if __name__ == '__main__':
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('16', 'full'))
    parser.add_argument('output', type=Path)
    parser.add_argument('--ats', type=Path, required=True)
    parser.add_argument('--uma', type=Path, required=True)
    parser.add_argument('--installed', type=Path, required=True)
    parser.add_argument('--device', default='dl16:2127672634')
    run(parser.parse_args())
