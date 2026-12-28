"""Audit and package the controlled build. No serial or network access."""
import json
import csv
import os
from pathlib import Path
import runpy
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / '.local/v218/uart/w52'
HISTORY = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_17'
NAME = 'P4_V2_0_V2.0.18_L32-L39_DIAG_ATS3085E_W52_UART_KEEP_NOR.fw'
sys.path.insert(0, str(HISTORY))
from package_live import FW, members, policy, real


def main():
    real.BUILD = policy.BUILD = BUILD
    real.trust()
    policy.verify()
    main_dir = real.APP / 'src/main'
    sources = {Path(row['file']).resolve(): row['command'] for row in
               json.loads((BUILD / 'compile_commands.json').read_text('utf8'))}
    for src in [main_dir/'p4_tls/client.c', main_dir/'p4_upload.c', main_dir/'system_app_shell.c',
                ROOT/'tools/p4_v218/stamps.c']:
        assert '-DP4_V218_MEASURE=1' in sources[src] and '-DP4_V217_LIVE=1' in sources[src]
    image = (BUILD/'zephyr/zephyr.bin').read_bytes()
    assert b'p4218cal\0' in image and b'V218 %s %s t=%u' in image
    assert b'V218 PROBE' not in image and b'fixture.invalid' not in image
    assert image.count((real.CERT/'object_root.der').read_bytes()) == 1
    stage = BUILD / '_firmware'
    archive = HISTORY.parent.parent / 'V2.0.18'
    with (archive/'registration.csv').open(encoding='ascii', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert [r['round'] for r in rows] == ['L%d' % i for i in range(32, 40)]
    assert ''.join(r['route'] for r in rows) == 'ABBABAAB'
    inputs = []
    for row in rows:
        path = ROOT/'.local/v218/round1'/row['round']/row['manifest']
        assert real.digest(path) == row['manifest_sha256']
        inputs.append(path)
    if not stage.exists():
        config = BUILD / 'board_inputs'
        shutil.copytree(real.APP/'boards'/real.BOARD, config)
        for path in inputs:
            with (config/'res'/path.name).open('xb') as f:
                f.write(path.read_bytes())
        os.chdir(ROOT/'TAG_ZS3085E_241230/zephyr')
        runpy.run_path('build.py')['build_firmware'](
            real.BOARD, str(BUILD), str(Path.cwd()/'boards/arm'/real.BOARD),
            str(real.APP), str(config))
    real.package(BUILD)
    src, = stage.glob('*.fw')
    old, new = members(FW), members(src)
    assert real.digest(FW) == 'eec2fb3bda80d16044d0204f8b154a892f6cde2bbb7b45fcb2123006547e3437'
    assert old.keys() == new.keys() and [k for k in old if old[k] != new[k]] == [b'upgrade.fw']
    resource = (stage/'bin_orig/res.bin').read_bytes()
    for path in inputs:
        assert resource.count(path.read_bytes()) == 1 and path.name.encode() in resource
    # The SDK prepends its fixed app header and attaches assets. Bind that image to this ELF build.
    assert (BUILD/'zephyr/zephyr.bin').read_bytes() in (stage/'bin_orig/app.bin').read_bytes() or (
        (BUILD/'zephyr/zephyr.bin').read_bytes()[512:] in (stage/'bin_orig/app.bin').read_bytes())
    dest = BUILD.parent / NAME
    if not dest.exists():
        with dest.open('xb') as f:
            f.write(src.read_bytes())
    assert real.digest(dest) == real.digest(src)
    print('V218 KEEP_NOR', real.digest(dest), dest.stat().st_size, dest.name)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    main()
