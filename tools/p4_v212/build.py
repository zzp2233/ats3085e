"""Build only from this checkout. No packer, serial or network."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT / 'TAG_ZS3085E_241230'
APP = SDK / 'application/bt_watch_no_psram'
BASE = ROOT / '.local/t212'
BOARD = 'ats3085e_dev_watch_ext_nor'


def build(profile, out, conflict=None):
    py = Path(sys.executable).parent
    gcc = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])
    make = Path('C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('P4_') and k not in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS')}
    paths = [py, py/'Scripts', gcc/'bin', *map(Path, env['PATH'].split(os.pathsep))]
    env.update(CCACHE_DIR=str(out/'ccache'), ZEPHYR_BASE=str(SDK/'zephyr'),
               ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb', PYTHONUTF8='1',
               PATH=os.pathsep.join(str(p) for p in paths if not (p/'sh.exe').is_file()))
    out.mkdir(parents=True, exist_ok=False)
    cmake = py/'Scripts/cmake.exe'
    args = [cmake, '-G', 'MinGW Makefiles', '-DCMAKE_MAKE_PROGRAM='+make.as_posix(),
            '-DUSE_CCACHE=OFF', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP, '-B', out,
            '-DBOARD='+BOARD, '-DUSER_CACHE_DIR='+str(out/'cache'), '-DEPD_UTF8_TRIAL=OFF',
            '-DOVERLAY_CONFIG=epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf',
            '-DP4_LOCAL_UPLOAD=ON', '-DP4_W52_TRIM=ON', '-DP4_READER=ON']
    if profile == 'daily':
        # Same non-secret zero placeholder as the earlier W52 size comparison.
        placeholder = out/'zeros.bin'
        placeholder.write_bytes(bytes(32))
        args.append('-DP4_DEVICE_KEY_FILE='+str(placeholder))
    else:
        args.append('-DP4_ATS_TLS=ON')
    if conflict:
        args.append('-DP4_'+conflict+'_BENCH=ON')
    with out.with_suffix('.log').open('wb') as log:
        proc = subprocess.run(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        if conflict:
            log.flush()
            if not proc.returncode or b'L28 requires' not in out.with_suffix('.log').read_bytes():
                raise RuntimeError(conflict)
            print('rejected', conflict)
            return
        proc.check_returncode()
        subprocess.run([cmake, '--build', out, '-j', '12'], cwd=ROOT, env=env,
                       stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=('daily', 'client', 'conflicts'))
    parser.add_argument('name')
    opts = parser.parse_args()
    if not opts.name.isalnum():
        parser.error('simple fresh directory name required')
    if opts.profile == 'conflicts':
        for item in ('TLS', 'TCP', 'SPI', 'PIPE'):
            build('client', BASE/(opts.name+item), item)
    else:
        build(opts.profile, BASE/opts.name)
