"""Keyless local L25 build. Never invoke download tools."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"p4_v208"))
from reference import header, vectors

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT/'TAG_ZS3085E_241230'
APP = SDK/'application/bt_watch_no_psram'
BOARD = 'ats3085e_dev_watch_ext_nor'
OPENSSL = Path('C:/Actions/ZEPHYR_SDK/1.10/Git/usr/bin/openssl.exe')


def identity(target):
    # A new CA and a short-lived, non-business leaf per build. Only the leaf
    # has a private component in the isolated test server.
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        d = Path(tmp)
        def run(cmd):
            subprocess.run([str(OPENSSL), *cmd.split()], check=True, cwd=d,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (d/'ext.cnf').write_text('[req]\ndistinguished_name=d\n[d]\n[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n[leaf]\nbasicConstraints=CA:FALSE\nsubjectAltName=DNS:l24.invalid\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n')
        for name in ['ca', 'leaf']:
            opt = '-x509 -days 365 -extensions ca' if name == 'ca' else ''
            run('req -new -config ext.cnf %s -nodes -newkey rsa:2048 -subj /CN=%s -keyout %s.tmp -out %s.pem' %
                (opt, 'L25-test-root' if name == 'ca' else 'l24.invalid', name, name))
        run('x509 -req -in leaf.pem -CA ca.pem -CAkey ca.tmp -set_serial 24 -days 30 -extfile ext.cnf -extensions leaf -out leaf.der -outform DER')
        run('x509 -in ca.pem -outform DER -out ca.der')
        run('rsa -in leaf.tmp -outform DER -out ident.der')
        header(target/'test_identity.h', {x+'_der': (d/(x+'.der')).read_bytes() for x in ('ca','leaf','ident')})
        with (target/'test_identity.h').open('a') as f:
            f.write('#define TEST_UTC %du\n' % (int(time.time())+60))


def build(out):
    if not __debug__:
        raise SystemExit('assertions required')
    py = Path(sys.executable).parent
    gcc = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])
    for name in list(os.environ):
        if name.startswith('P4_') or name in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS'):
            del os.environ[name]
    os.environ.update(ZEPHYR_BASE=str(SDK/'zephyr'), ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',
                      PYTHONUTF8='1', PATH=os.pathsep.join(map(str, [py, py/'Scripts', gcc/'bin', os.environ['PATH']])))
    out.mkdir(parents=True, exist_ok=False)
    header(out/'vectors.h', vectors())
    identity(out)
    cmake = py/'Scripts/cmake.exe'
    subprocess.run([cmake, '-G', 'Ninja', '-S', APP, '-B', out, '-DBOARD='+BOARD,
                    '-DUSER_CACHE_DIR='+str(out/'cache'), '-DP4_TCP_BENCH=ON',
                    '-DEPD_UTF8_TRIAL=OFF'], cwd=ROOT, check=True)
    subprocess.run([cmake, '--build', out, '-j', '12'], check=True)
    os.chdir(SDK/'zephyr')
    runpy.run_path('build.py')['build_firmware'](BOARD, str(out), str(SDK/'zephyr/boards/arm'/BOARD),
                                                str(APP), str(APP/'boards'/BOARD))
    fw, = (out/'_firmware').glob('*.fw')
    print('L25 build', fw, fw.stat().st_size)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, default=ROOT/'.local'/('t209_'+time.strftime('%m%d%H%M%S')))
    build(ap.parse_args().output.resolve())
