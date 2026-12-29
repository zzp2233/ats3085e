"""Verify L137 linked inputs, changed objects and the L134 fallback packages."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
ARC = Path('artifacts/board_test/V2/P4_V2_0')
sys.path[:0] = [str(ROOT/'tools/p4_v220'), str(UMA/'tools/p4_v217')]
from release_live217 import check, sdk
from vendor_package import Snapshot, verify_package, input_hash
from board_prepare import members


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def symbols(path):
    result = {}
    for line in path.read_text().splitlines():
        cols = line.split()
        if len(cols) in (3, 4) and len(cols[0]) == 8:
            result[cols[-1]] = (int(cols[0], 16), int(cols[1], 16) if len(cols) == 4 else 0)
    return result


def check_builds(work, *, expect_fit=False):
    builds = {key: work/f'uma-{key}' for key in ('off', 'on')}
    result = {}
    for key, build in builds.items():
        for line in (build/'inputs.sha256').read_text().splitlines():
            digest, name = line.split('  ', 1)
            assert sha(UMA/name) == digest, name
        command = (build/'command.txt').read_text()
        assert ('P4_V225_DATA_UNPACK=1' in command) == (key == 'on')
        elf = build/'image/app.elf'
        syms = symbols(build/'nm.txt')
        assert ('unpack_data225' in syms) == (key == 'on')
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            binary = Path(tmp)/'app.bin'
            subprocess.run([sdk.CC+'objcopy.exe', '-O', 'binary', elf, binary], check=True)
            assert sha(binary) == sha(elf.with_suffix('.bin'))
        dma = {name: syms[name] for name in sdk.DMA}
        ranges = sorted(dma.values())
        assert all(at % 64 == 0 and at+size <= syms['__ram_end'][0] for at, size in ranges)
        assert all(at+size <= following for (at, size), (following, _) in zip(ranges, ranges[1:]))
        result[key] = dict(elf=sha(elf), app=sha(elf.with_suffix('.bin')), dma=dma,
                           ram_spare=0x7e048800-syms['__ram_end'][0],
                           flash_spare=0x803fa000-syms['__flash_end'][0])
    off, on = builds['off'], builds['on']
    objs = {p.relative_to(off) for p in off.rglob('*.o')}
    assert objs == {p.relative_to(on) for p in on.rglob('*.o')}
    changed = sorted(p.as_posix() for p in objs if sha(off/p) != sha(on/p))
    assert changed == ['demo/obj/demo_spi.o'], changed
    assert all(result['off']['dma'][name][1] == result['on']['dma'][name][1] for name in sdk.DMA)
    if expect_fit:
        assert result['on']['ram_spare'] == result['off']['ram_spare'] >= 256
        assert result['on']['dma'] == result['off']['dma']
        syms = symbols(on/'nm.txt')
        assert syms['__flash_start'][0] <= syms['unpack_data225'][0] < syms['__flash_end'][0]
    else:
        assert result['off']['ram_spare'] >= 256 > result['on']['ram_spare']
    historical = UMA/ARC/'V2.0.24/L134'
    assert result['off']['elf'] == sha(historical/'tmp/uma-final/image/app.elf')
    package, = historical.glob('*_APP_ONLY.zip')
    assert sha(package) == (historical/'SHA256SUMS.txt').read_text().split()[0]
    assert check(package, app=off/'image/app.bin') == (historical/'components.txt').read_text()
    result.update(changed_objects=changed, compared_objects=len(objs), uma_fallback_sha256=sha(package))
    return result


def check_ats_fallback(output):
    historical = ROOT/ARC/'V2.0.24/L134'
    build = historical/'tmp/w52'
    fw = build/'_firmware'
    report = json.loads((historical/'build.json').read_text())
    package = historical/report['package']
    assert sha(package) == report['sha256']
    assert sha(build/'zephyr/zephyr.elf') == report['elf']
    assert input_hash(fw/'bin_orig') == report['inputs']
    mother, = fw.glob('*.fw')
    snapshot = Snapshot(fw, report['mother'], report['inputs'], package.name,
                        {int(k): v for k, v in report['payloads'].items()})
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        plan = verify_package(mother, package, Path(tmp), snapshot)
    assert plan['flags'] == [True, True, False]
    for command in plan['commands']:
        if command[0] not in ('serase', 'swrite'):
            continue
        start, size = int(command[1], 0), int(command[2], 0)
        if command[0] == 'swrite':
            size = plan['write_sizes'][str(start)]
        if start == 0x400000 and size == 0:
            size = len(members(package)[b'fonts.bin'])
        assert 0 <= start < start+size <= 0xbe0000
        assert start+size <= 0x1ec000 or start >= 0x1f0000
    return dict(sha256=sha(package), storage_flags=plan['flags'])


if __name__ == '__main__':
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--l138', action='store_true')
    args = parser.parse_args()
    target = args.output.resolve()
    pen = 'L138' if args.l138 else 'L137'
    result = check_builds(UMA/ARC/'V2.0.25'/pen/'tmp', expect_fit=args.l138)
    result['ats_fallback'] = check_ats_fallback(target.parent)
    with target.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
