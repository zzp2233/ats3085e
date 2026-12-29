"""Publish L138 keyless fixture packages from verified linked images."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
ARC = Path('artifacts/board_test/V2/P4_V2_0/V2.0.25/L138')
sys.path[:0] = [str(ROOT/'tools/p4_v219'), str(ROOT/'tools/p4_v220'), str(UMA/'tools/p4_v217')]
from memory_package import ats as prepare_ats
from protected_build import publish
import release_live217 as release
from build217 import manifest, sdk


def package_uma(mode):
    folder = UMA/ARC/'tmp'/f'fixture-uma-{mode}'
    app = folder/'image/app.bin'
    assert (folder/'inputs.sha256').read_text() == manifest()
    elf = app.with_suffix('.elf')
    assert 'P4_V219_COMPACT=1' in (folder/'command.txt').read_text()
    assert ('P4_V225_DATA_UNPACK=1' in (folder/'command.txt').read_text()) == (mode == 'on')
    out = UMA/ARC/mode
    filename = f'P4_V2_0_V2.0.25_L138_DIAG_UMA503_COMPACT_{mode.upper()}_APP_ONLY.zip'
    with tempfile.TemporaryDirectory(dir=folder) as work:
        raw = Path(work)/'app.bin'
        subprocess.run([sdk.CC+'objcopy.exe', '-O', 'binary', elf, raw], check=True)
        assert raw.read_bytes() == app.read_bytes()
        release.package(target=out/filename, app=app)
        assert release.check(out/filename, app=raw) == (out/'components.txt').read_text()
    files = [out/filename, out/'components.txt']
    with (out/'SHA256SUMS.txt').open('x', encoding='ascii') as sums:
        for path in files:
            print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name, sep='  ', file=sums)
    release.verify(out/'SHA256SUMS.txt', out)


if __name__ == '__main__':
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('ats', 'uma-off', 'uma-on'))
    args = parser.parse_args()
    if args.target == 'ats':
        build = ROOT/ARC/'tmp/fixture-ats/w52'
        prepare_ats(build)
        publish(build, 25, 138, memory=True)
    else:
        package_uma(args.target.split('-')[1])
