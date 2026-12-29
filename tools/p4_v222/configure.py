"""Isolated current-tree W52 compile. No packaging, hardware or network."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT/'TAG_ZS3085E_241230'
APP = SDK/'application/bt_watch_no_psram'
OUT = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.22'


def inputs(product=False):
    files = [APP/'CMakeLists.txt', APP/'src/main/CMakeLists.txt',
             *(APP/'src/main'/name for name in (
                 'system_app_shell.c', 'epd_se0390nqz02_shell.c', 'spi_link_p4.h',
                 'spi_link_p4_local.h', 'p4_upload.c', 'p4_checkpoint.c')),
             ROOT/'tools/p4_v216/port.c', ROOT/'tools/p4_v217/adapter.c', ROOT/'tools/p4_v217/frame.c',
             ROOT/'tools/p4_v222/shell_stack.conf']
    if product:
        files.append(ROOT/'tools/p4_v222/product.conf')
    return ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(ROOT).as_posix()}\n'
                   for p in files)


def compile_profile(dest, profile, jobs, product=False):
    py = Path(sys.executable).parent
    env = {k:v for k, v in os.environ.items() if not k.startswith('P4_')
           and k not in ('OVERLAY_CONFIG','CONF_FILE','EXTRA_CONF_FILE','CMAKE_ARGS')}
    paths = [py, py/'Scripts', Path(env['GNUARMEMB_TOOLCHAIN_PATH'])/'bin',
             *map(Path,env['PATH'].split(os.pathsep))]
    env.update(ZEPHYR_BASE=str(SDK/'zephyr'), ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',
               PYTHONUTF8='1', SOURCE_DATE_EPOCH='1798452951',
               PATH=os.pathsep.join(str(p) for p in paths if not (p/'sh.exe').exists()))
    cmake = py/'Scripts/cmake.exe'
    overlay = 'epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf'
    if product:
        if profile != 'model':
            raise ValueError('offline product checks require keyless model')
        overlay += ';'+(ROOT/'tools/p4_v222/product.conf').as_posix()
    base = [cmake, '-G', 'MinGW Makefiles', '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
            '-DUSE_CCACHE=OFF', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP,
            '-DBOARD=ats3085e_dev_watch_ext_nor', '-DEPD_UTF8_TRIAL=OFF',
            '-DOVERLAY_CONFIG='+overlay,
            '-DP4_LOCAL_UPLOAD=ON', '-DP4_W52_TRIM=ON', '-DP4_READER=ON',
            '-DP4_ATS_TLS=ON', '-DP4_V217=ON', '-DP4_V220_RECOVERY=ON']
    if profile in ('live', 'model', 'conflicts'):
        base.append('-DP4_V222_RESTRICT_SHELL=ON')
    if profile == 'live':
        base.extend(['-DP4_V217_LIVE=ON',
                     '-DP4_DEVICE_KEY_FILE='+(ROOT/'.local/p4_local_direct/device_key.bin').as_posix()])
    out = dest/profile
    out.mkdir(exist_ok=False, parents=True)
    def configure(folder, *extra):
        env.update(CCACHE_DIR=str(folder/'ccache'))
        return [*base, '-B', folder, '-DUSER_CACHE_DIR='+str(folder/'cache'), *extra]
    if profile == 'conflicts':
        cases = [('V220_RECOVERY=OFF',), ('V217_QUIET_TRACE=ON',),
                 ('V218_MEASURE=ON', 'V219_COMPARE=ON')]
        for case in cases:
            folder = out/case[0].split('=')[0]
            proc = subprocess.run(configure(folder, *('-DP4_'+opt for opt in case)), cwd=ROOT, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            folder.with_suffix('.log').write_bytes(proc.stdout)
            if proc.returncode == 0 or b'V222 requires' not in proc.stdout:
                raise RuntimeError(f'conflict check failed for {case}')
            print('PASS rejected', *case)
        return
    snapshot = inputs(product)
    (out/'inputs.sha256').write_text(snapshot, encoding='utf-8')
    with (out/'build.log').open('xb') as log:
        for cmd in (configure(out), [cmake, '--build', out, '-j', str(jobs)]):
            subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    if inputs(product) != snapshot:
        raise RuntimeError('relevant source changed during build')
    print('PASS', profile, hashlib.sha256((out/'zephyr/zephyr.elf').read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profiles', nargs='+', choices=('default', 'model', 'live', 'conflicts'))
    parser.add_argument('--out', type=Path, default=OUT/'b')
    parser.add_argument('--jobs', type=int, default=8)
    parser.add_argument('--product', action='store_true', help='Keyless offline model only, no ADFU')
    args = parser.parse_args()
    for target in args.profiles:
        compile_profile(args.out.resolve(), target, args.jobs, args.product)
