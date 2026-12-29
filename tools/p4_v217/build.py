"""Build only. No device, packaging or external configuration."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import json

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / 'p4_v216'))
from build import APP, SDK, audit, sha

OUT = ROOT / '.local/t217'
PRE = ROOT / '.local/t216'
EPOCH = {'daily': '1798452951', 'r15': '1798453005', 'candidate': '1798452951'}
FLAGS = ['V216=ON', 'ATS_TLS=OFF', 'W52_TRIM=OFF', 'READER=OFF', 'R15_TRIM=ON',
         'BUNDLE_DIR=forbidden', 'DEVICE_KEY_FILE=forbidden', 'LOCAL_FAULT_TEST=ON',
         'ECHO_BENCH=ON', 'SPI_BENCH=ON', 'V217_LIVE=ON']


def compile_profile(out, profile, *, measure_v218=False, recovery=False,
                    compare_v219=False, coalesce_v219=False, drain_fetch_v219=False,
                    arm_fetch_v219=False, dvfs_v219=False, ring_v219=False, memory_v219=False,
                    ring_live_v219=False, ring_model_v219=False, compact_v219=False, overlap_v219=False, credit_poll_v227=False):
    if credit_poll_v227 and not (ring_model_v219 and overlap_v219):
        raise ValueError("V227 credit poll requires the keyless V219 overlap model")
    if overlap_v219 and not compact_v219:
        raise ValueError('overlap requires compact ring')
    negotiated = ring_live_v219 or ring_model_v219
    if compact_v219 and not (negotiated or memory_v219):
        raise ValueError('compact requires an explicit negotiated ring profile')
    if negotiated:
        if (ring_live_v219 == ring_model_v219 or profile != ('live' if ring_live_v219 else 'candidate')
                or memory_v219 or coalesce_v219 or not all((measure_v218, recovery, compare_v219,
                                                           dvfs_v219, drain_fetch_v219, arm_fetch_v219, ring_v219))):
            raise ValueError('negotiated ring requires an isolated guarded comparison and matching profile')
    if ring_v219 and not arm_fetch_v219:
        raise ValueError('ring requires offline ARM and FETCH')
    if dvfs_v219 and not negotiated and (not compare_v219 or profile != 'live' or coalesce_v219 or drain_fetch_v219):
        raise ValueError('DVFS comparison requires the guarded live baseline')
    if arm_fetch_v219 and not drain_fetch_v219:
        raise ValueError('compound ARM requires the paired keyless comparison')
    if drain_fetch_v219 and not negotiated and (not compare_v219 or profile != 'candidate'):
        raise ValueError('fused FETCH requires the paired keyless comparison')
    if (compare_v219 or coalesce_v219) and (not recovery or profile not in ('live', 'candidate')):
        raise ValueError('V219 requires the guarded W52 or keyless test profile')
    if compare_v219 and not measure_v218:
        raise ValueError('V219 comparison requires V218 timing')
    if measure_v218 and profile not in ('live', 'candidate'):
        raise ValueError('V218 requires the W52 live or keyless test profile')
    env = {k: v for k, v in os.environ.items() if not k.startswith('P4_') and
           k not in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS')}
    env['SOURCE_DATE_EPOCH'] = EPOCH.get(profile, EPOCH['candidate'])
    OUT.mkdir(exist_ok=True, parents=True)
    if out.exists():
        raise FileExistsError(out)
    with out.with_suffix('.log').open('xb') as log:
        def run(*args, check=True):
            return subprocess.run(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=check)

        if profile in ('daily', 'r15'):
            run(sys.executable, '-B', HERE.parent/'p4_v214/build.py', profile, '--output', out)
            return
        py = Path(sys.executable).parent
        gcc = Path(env['GNUARMEMB_TOOLCHAIN_PATH'])
        paths = [py, py/'Scripts', gcc/'bin', *map(Path, env['PATH'].split(os.pathsep))]
        env.update(CCACHE_DIR=str(out/'ccache'), ZEPHYR_BASE=str(SDK/'zephyr'),
                   ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb', PYTHONUTF8='1',
                   PATH=os.pathsep.join(str(p) for p in paths if not (p/'sh.exe').is_file()))
        cmake = py/'Scripts/cmake.exe'
        args = [cmake, '-G', 'MinGW Makefiles', '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
                '-DUSE_CCACHE=OFF', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP,
                '-DBOARD=ats3085e_dev_watch_ext_nor', '-DEPD_UTF8_TRIAL=OFF',
                '-DOVERLAY_CONFIG=epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf',
                '-DP4_LOCAL_UPLOAD=ON', '-DP4_W52_TRIM=ON', '-DP4_READER=ON',
                '-DP4_ATS_TLS=ON', '-DP4_V217=ON']
        if profile == 'live':
            args.extend(['-DP4_V217_LIVE=ON', '-DP4_DEVICE_KEY_FILE='+
                         (ROOT/'.local/p4_local_direct/device_key.bin').as_posix()])
        if profile == 'quiet':
            args.append('-DP4_V217_QUIET_TRACE=ON')
        if recovery:
            args.append('-DP4_V220_RECOVERY=ON')
        if measure_v218:
            args.append('-DP4_V218_MEASURE=ON')
        if compare_v219:
            args.append('-DP4_V219_COMPARE=ON')
            if profile == 'live' or memory_v219 or ring_model_v219:
                # W52's previous Shell high-water measurement left only 32 bytes.
                idx = next(i for i, arg in enumerate(args) if str(arg).startswith('-DOVERLAY_CONFIG='))
                args[idx] += ';' + (HERE.parent/'p4_v222/shell_stack.conf').as_posix()
        if coalesce_v219:
            args.append('-DP4_V219_COALESCE=ON')
        if drain_fetch_v219:
            args.append('-DP4_V219_DRAIN_FETCH=ON')
        if arm_fetch_v219:
            args.append('-DP4_V219_ARM_FETCH=ON')
        if memory_v219:
            assert ring_v219 and profile == 'candidate'
            args.append('-DP4_V219_MEMORY=ON')
        if ring_v219:
            args.append('-DP4_V219_RING=ON')
        if overlap_v219:
            args.append('-DP4_V219_OVERLAP=ON')
        if credit_poll_v227:
            args.append('-DP4_V227_CREDIT_POLL=ON')
        if compact_v219:
            args.append('-DP4_V219_COMPACT=ON')
        if ring_live_v219:
            args.append('-DP4_V219_RING_LIVE=ON')
        if ring_model_v219:
            args.append('-DP4_V219_RING_MODEL=ON')
        if dvfs_v219:
            args.append('-DP4_V219_DVFS=ON')
        out.mkdir()
        if profile == 'conflicts':
            for flag in FLAGS:
                d = out / flag.split('=')[0]
                rc = run(*args, '-B', d, '-DUSER_CACHE_DIR='+str(d/'cache'), '-DP4_'+flag, check=False)
                assert rc.returncode and not (d/'compile_commands.json').exists()
            return
        run(*args, '-B', out, '-DUSER_CACHE_DIR='+str(out/'cache'))
        run(cmake, '--build', out, '-j', '12')


def verify(out, profile):
    if profile == 'conflicts':
        assert out.with_suffix('.log').read_bytes().count(b'V217 requires') == len(FLAGS)
        print('rejected', FLAGS)
        return
    cache = (out/'CMakeCache.txt').read_text('utf8')
    assert 'P4_V216:BOOL=OFF' in cache
    assert 'P4_V217:BOOL='+('ON' if profile in ('candidate', 'quiet') else 'OFF') in cache
    result = audit(out, 'candidate' if profile == 'quiet' else profile, before=True)
    if profile == 'quiet':
        assert 'P4_V217_QUIET_TRACE:BOOL=ON' in cache and 'P4_V217_LIVE:BOOL=OFF' in cache
        assert {'shell_p4quiet', 'spi2_quiet_sample'} <= {name for name, *_ in result[1]}
    elif profile != 'candidate':
        assert result == audit(PRE/('fixed'+profile), profile)
        print('identical BIN and effective symbols')
        return
    names = {name for name, *_ in result[1]}
    assert {'p4_v217_upload', 'p4_v217_profile', 'p4_v217_exchange', 'p4_v217_block',
            'spi_acts_spi2_circular_transfer', 'p209_tx_park', 'request217_route'} <= names
    assert not list(out.rglob('p4_local_key.h'))
    commands = {Path(c['file']).resolve(): c['command'] for c in
                json.loads((out/'compile_commands.json').read_text('utf8'))}
    main = APP/'src/main'
    for path in (HERE/'frame.c', HERE/'adapter.c', main/'system_app_shell.c', main/'p4_upload.c',
                 SDK/'zephyr/drivers/spi/spi_acts.c'):
        assert '-DP4_V217=1' in commands[path], path
        print('compiled', path, sha(path))
    dep, = (out/'CMakeFiles/app.dir').rglob('frame.c.obj.d')
    assert (HERE/'wire.h').as_posix().lower() in dep.read_text().replace('\\', '/').lower()


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    parser = argparse.ArgumentParser()
    parser.add_argument('profile', choices=[*EPOCH, 'conflicts', 'quiet'])
    parser.add_argument('name')
    parser.add_argument('--audit-only', action='store_true')
    args = parser.parse_args()
    assert args.name.isalnum()
    folder = OUT/args.name
    if not args.audit_only:
        compile_profile(folder, args.profile)
    verify(folder, args.profile)
    print('PASS', args.profile)
