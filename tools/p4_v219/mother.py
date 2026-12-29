"""Build and audit the V219 mother image. Use protected_build before board work."""
import argparse
import json
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_17'
sys.path.insert(0, str(HISTORY))
from package_live import FW, members, real, policy


def check_stack(folder):
    lines = (folder/'zephyr/.config').read_text(encoding='utf8').splitlines()
    for flag in ('INIT_STACKS', 'THREAD_STACK_INFO', 'STACK_SENTINEL'):
        assert 'CONFIG_' + flag + '=y' in lines, flag
    stack, = [line.split('=')[1] for line in lines if line.startswith('CONFIG_SHELL_STACK_SIZE=')]
    assert int(stack) >= 4096, stack


def package(folder, candidate, dvfs=False):
    check_stack(folder)
    real.BUILD = policy.BUILD = folder
    cache = (folder/'CMakeCache.txt').read_text(encoding='utf8')
    for switch in ('V217', 'V217_LIVE', 'V218_MEASURE', 'V219_COMPARE', 'V220_RECOVERY'):
        assert 'P4_' + switch + ':BOOL=ON' in cache
    assert 'P4_V219_COALESCE:BOOL=' + ('ON' if candidate else 'OFF') in cache
    assert 'P4_V219_DRAIN_FETCH:BOOL=OFF' in cache
    assert ('P4_V219_DVFS:BOOL=ON' in cache) == dvfs
    if dvfs:
        assert not candidate and 'P4_V219_ARM_FETCH:BOOL=OFF' in cache
        assert 'CONFIG_DVFS=y' in (folder/'zephyr/.config').read_text(encoding='utf8').splitlines()
    real.trust()
    policy.verify()
    commands = {Path(cmd['file']).resolve(): cmd['command'] for cmd in
                json.loads((folder/'compile_commands.json').read_text(encoding='utf8'))}
    main = real.APP/'src/main'
    for source in (ROOT/'tools/p4_v216/port.c', ROOT/'tools/p4_v218/stamps.c',
                   main/'p4_checkpoint.c', main/'p4_upload.c', main/'system_app_shell.c'):
        cmd = commands[source]
        for switch in ('V217_LIVE', 'V218_MEASURE', 'V220_RECOVERY'):
            assert '-DP4_' + switch + '=1' in cmd
        assert ('-DP4_V219_COALESCE=1' in cmd) == candidate
        assert ('-DP4_V219_DVFS=1' in cmd) == dvfs
    header = main/'spi_link_p4.h'
    dep, = (folder/'CMakeFiles/app.dir').rglob('system_app_shell.c.obj.d')
    assert header.as_posix().lower() in dep.read_text().replace('\\', '/').lower()
    assert dep.stat().st_mtime_ns >= header.stat().st_mtime_ns
    if dvfs:
        spi = ROOT/'tools/p4_v217/spi217.inc'
        assert spi.as_posix().lower() in dep.read_text().replace('\\', '/').lower()
        assert dep.stat().st_mtime_ns >= spi.stat().st_mtime_ns
    real.report(header)
    image = (folder/'zephyr/zephyr.bin').read_bytes()
    for marker in (b'V219 CPU before=', b'V219 READY grants='):
        assert image.count(marker) == int(dvfs)
    assert all(name in image for name in (b'p4218cal\0', b'V218 %s %s t=%u',
               b'P4_RECOVERY_HEAD', b'P4RECOV.LOG', b'p4reconcile\0'))
    assert not any(name in image for name in (b'fixture.invalid', b'offline.invalid', b'p4quiet\0'))
    assert image.count((real.CERT/'object_root.der').read_bytes()) == 1
    stage = folder/'_firmware'
    if not stage.exists():
        sdk = ROOT/'TAG_ZS3085E_241230/zephyr'
        os.chdir(sdk)
        runpy.run_path('build.py')['build_firmware'](real.BOARD, str(folder),
            str(sdk/'boards/arm'/real.BOARD), str(real.APP), str(real.APP/'boards'/real.BOARD))
    real.package(folder)
    source, = stage.glob('*.fw')
    assert real.digest(FW) == 'eec2fb3bda80d16044d0204f8b154a892f6cde2bbb7b45fcb2123006547e3437'
    old, new = members(FW), members(source)
    assert list(old) == list(new) and [k for k in old if old[k] != new[k]] == [b'upgrade.fw']
    assert image[512:] in (stage/'bin_orig/app.bin').read_bytes()
    print('PASS mother only', folder.parent.name, real.digest(source), source)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('mode', choices=['base', 'opt'])
    cli.add_argument('--dvfs', action='store_true')
    args = cli.parse_args()
    if not __debug__:
        cli.error('assertions required')
    package(args.output.resolve()/args.mode/'w52', args.mode == 'opt', args.dvfs)
