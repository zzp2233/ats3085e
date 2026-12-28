"""Keyless local L30 build. Never invoke download tools."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
import hashlib,json
from pair import identity,header,T

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT/'TAG_ZS3085E_241230'
APP = SDK/'application/bt_watch_no_psram'
BOARD = 'ats3085e_dev_watch_ext_nor'
def build(out,daily,r15=False,conflict=None):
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
    if not daily and not r15:
        assert header()==(T/'pair214.h').read_bytes()
        h=hashlib.sha256(identity().encode())
        files=[APP/'CMakeLists.txt',APP/'src/tool/tool_app_main.c',*sorted((APP/'src/main/p4_tls').glob('*')), *[T/x for x in ('host.c','server.inc','tls214.h','echo.cmake','echo.conf')]]
        for f in files: h.update(f.read_bytes())
        aid=h.hexdigest()[:12]
        (out/'build214.h').write_text('#define AID "'+aid+'"\n')
        (out/'manifest.json').write_text(json.dumps(dict(pair=identity()[:8],A=aid,U=identity()[8:20],count=32)))
    cmake = py/'Scripts/cmake.exe'
    opts=['-DP4_ECHO_BENCH=ON']
    if conflict:
        opts.append('-DP4_'+conflict+'=ON')
    if r15:
        opts=['-DP4_READER=ON','-DP4_R14_DIAG=ON','-DP4_LOCAL_UPLOAD=ON',
              '-DP4_LOCAL_FAULT_TEST=ON','-DP4_R15_TRIM=ON']
    if daily:
        dummy=out/'dummy.bin'
        dummy.write_bytes(bytes(32))
        opts=['-DOVERLAY_CONFIG=epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf','-DP4_LOCAL_UPLOAD=ON','-DP4_W52_TRIM=ON','-DP4_READER=ON','-DP4_DEVICE_KEY_FILE='+str(dummy)]
    make=Path('C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe')
    os.environ['PATH']=os.pathsep.join(p for p in os.environ['PATH'].split(os.pathsep) if not (Path(p)/'sh.exe').is_file())
    cmd=[cmake, '-G', 'MinGW Makefiles','-DCMAKE_MAKE_PROGRAM='+make.as_posix(),'-DUSE_CCACHE=OFF','-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-S', APP, '-B', out, '-DBOARD='+BOARD,
                    '-DUSER_CACHE_DIR='+str(out/'cache'), *opts,
                    '-DEPD_UTF8_TRIAL=OFF']
    if conflict:
        proc=subprocess.run(cmd,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        assert proc.returncode and (b'L30 requires' in proc.stdout or b'L24 requires' in proc.stdout)
        print('REJECT',conflict,flush=True)
        return
    subprocess.run(cmd,cwd=ROOT,check=True)
    subprocess.run([cmake, '--build', out, '-j', '12'], check=True)


def pack(out):
    if not __debug__ or not out.is_relative_to(ROOT/'.local'):
        raise SystemExit('isolated diagnostic output required')
    cache=(out/'CMakeCache.txt').read_text('utf8')
    assert 'P4_ECHO_BENCH:BOOL=ON' in cache and 'P4_LOCAL_UPLOAD:BOOL=OFF' in cache
    assert not list(out.rglob('p4_local_key.h'))
    m=json.loads((out/'manifest.json').read_text())
    assert m==json.loads((T/'manifest.json').read_text())
    assert ('P4V214 BOOT A pair='+m['pair']+' build='+m['A']).encode() in (out/'zephyr/zephyr.bin').read_bytes()
    assert header()==(T/'pair214.h').read_bytes()
    assert not (out/"_firmware").exists()
    os.chdir(SDK/'zephyr')
    runpy.run_path('build.py')['build_firmware'](BOARD, str(out), str(SDK/'zephyr/boards/arm'/BOARD),
                                                str(APP), str(APP/'boards'/BOARD))
    fw, = (out/'_firmware').glob('*.fw')
    print('L30 build', fw, fw.stat().st_size)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action',choices=['bench','pack','daily','r15','conflicts'])
    ap.add_argument('--output', type=Path, default=ROOT/'.local'/('t214_'+time.strftime('%m%d%H%M%S')))
    args=ap.parse_args()
    if args.action=="pack":pack(args.output.resolve())
    elif args.action=='conflicts':
        for k in 'PIPE_BENCH SPI_BENCH TCP_BENCH TLS_BENCH ATS_TLS READER LOCAL_UPLOAD W52_TRIM R15_TRIM'.split():
            build(args.output.resolve()/k,False,conflict=k)
    else:build(args.output.resolve(),args.action=="daily",args.action=='r15')
