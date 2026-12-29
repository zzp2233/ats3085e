"""Isolated V219 build, default ATS profiles contain no device signing key."""
import argparse
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')


def build(root, mode, live=False, dvfs=False):
    if dvfs and (mode != 'base' or not live):
        raise ValueError('DVFS requires the explicit LIVE baseline')
    root.mkdir(parents=True, exist_ok=True)
    out = root / mode
    if out.exists():
        raise FileExistsError(out)
    if mode == 'peer' or mode.endswith('_peer'):
        sys.path.insert(0, str(UMA / 'tools/p4_v217'))
        import build217
        if mode == 'peer':
            build217.build('live', dest=out, timing=True)
        else:
            build217.build('candidate', dest=out, drain_fetch=mode != 'ref_peer',
                           tx_burst=mode in ('burst_peer', 'ring_peer', 'memory_peer'),
                           ring=mode in ('ring_peer', 'memory_peer'), memory=mode == 'memory_peer')
        return
    if live or mode == 'memory':
        # The existing W52 package verifier uses this final directory name.
        out.mkdir()
        out /= 'w52'
    timed = mode != 'model'
    build_profile = runpy.run_path(str(ROOT / 'tools/p4_v217/build.py'))['compile_profile']
    build_profile(out, 'live' if live else 'candidate', recovery=True,
                  measure_v218=timed, compare_v219=timed, coalesce_v219=mode != 'base',
                  drain_fetch_v219=mode in ('fused','dual','ring','memory'), arm_fetch_v219=mode in ('dual','ring','memory'),
                  ring_v219=mode in ('ring', 'memory'), memory_v219=mode == 'memory',
                  dvfs_v219=dvfs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('mode', choices=['peer', 'base', 'opt', 'model', 'fused', 'dual',
                                        'ref_peer', 'fused_peer', 'burst_peer', 'ring', 'ring_peer', 'memory', 'memory_peer'])
    parser.add_argument('--live', action='store_true', help='Use approved local ATS live profile')
    parser.add_argument('--dvfs', action='store_true', help='Vote high performance only inside new-route PUT')
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    if args.live and args.mode not in ('base', 'opt'):
        parser.error('explicit live ATS build requires base or opt')
    build(args.output.resolve(), args.mode, args.live, args.dvfs)
