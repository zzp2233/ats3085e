"""Build the V218 W52 comparison firmware in the controlled ATS build directory."""
from pathlib import Path
import runpy
import sys
import argparse

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / '.local/v218/uart/w52'

if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    sys.path.insert(0, str(ROOT / 'tools/p4_v217'))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', action='store_true', help='Build the keyless ARM regression ELF')
    model = parser.parse_args().model
    OUT.parent.mkdir(parents=True, exist_ok=True)
    build = runpy.run_path(str(ROOT / 'tools/p4_v217/build.py'))
    build['compile_profile'](OUT.with_name('model') if model else OUT,
                             'candidate' if model else 'live', measure_v218=True)
    if not model:
        import policy
        policy.BUILD = OUT
        policy.verify()
