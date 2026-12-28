"""Keyless local L27 build. Never invoke download tools."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"p4_v208"))
from reference import header, vectors

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT/'TAG_ZS3085E_241230'
APP = SDK/'application/bt_watch_no_psram'
BOARD = 'ats3085e_dev_watch_ext_nor'
def build(out,daily):
    if not __debug__:
        raise SystemExit('assertions required')
    py = Path(sys.executable).parent
    gcc = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])
    for name in list(os.environ):
        if name.startswith('P4_') or name in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS'):
            del os.environ[name]
    os.environ.update(CCACHE_DIR=str(out/'ccache'),ZEPHYR_BASE=str(SDK/'zephyr'), ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',
                      PYTHONUTF8='1', PATH=os.pathsep.join(map(str, [py, py/'Scripts', gcc/'bin', os.environ['PATH']])))
    out.mkdir(parents=True, exist_ok=False)
    header(out/'vectors.h', vectors())
    if not daily:
        from binding import freeze
        freeze(check=True)
        (out/'build211.h').write_bytes(Path(__file__).with_name('build211.h').read_bytes())
    cmake = py/'Scripts/cmake.exe'
    opts=['-DP4_PIPE_BENCH=ON']
    if daily:
        dummy=out/'dummy.bin'
        dummy.write_bytes(bytes(32))
        opts=['-DOVERLAY_CONFIG=epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf','-DP4_LOCAL_UPLOAD=ON','-DP4_W52_TRIM=ON','-DP4_READER=ON','-DP4_DEVICE_KEY_FILE='+str(dummy)]
    make=Path('C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe')
    os.environ['PATH']=os.pathsep.join(p for p in os.environ['PATH'].split(os.pathsep) if not (Path(p)/'sh.exe').is_file())
    subprocess.run([cmake, '-G', 'MinGW Makefiles','-DCMAKE_MAKE_PROGRAM='+make.as_posix(),'-DUSE_CCACHE=OFF','-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP, '-B', out, '-DBOARD='+BOARD,
                    '-DUSER_CACHE_DIR='+str(out/'cache'), *opts,
                    '-DEPD_UTF8_TRIAL=OFF'], cwd=ROOT, check=True)
    subprocess.run([cmake, '--build', out, '-j', '12'], check=True)


def pack(out):
    from binding import freeze
    freeze(check=True)
    assert not (out/"_firmware").exists()
    os.chdir(SDK/'zephyr')
    runpy.run_path('build.py')['build_firmware'](BOARD, str(out), str(SDK/'zephyr/boards/arm'/BOARD),
                                                str(APP), str(APP/'boards'/BOARD))
    fw, = (out/'_firmware').glob('*.fw')
    print('L27 build', fw, fw.stat().st_size)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action',choices=['bench','pack','daily'])
    ap.add_argument('--output', type=Path, default=ROOT/'.local'/('t211_'+time.strftime('%m%d%H%M%S')))
    args=ap.parse_args()
    if args.action=="pack":pack(args.output.resolve())
    else:build(args.output.resolve(),args.action=="daily")
