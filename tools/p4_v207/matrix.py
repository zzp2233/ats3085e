"""Isolated CMake link comparisons. Does not invoke any board tools."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT / 'TAG_ZS3085E_241230'
APP = SDK / 'application/bt_watch_no_psram'
BOARD = 'ats3085e_dev_watch_ext_nor'
OVERLAYS = 'epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf'


def main(out):
    if not __debug__:
        raise RuntimeError("Assertions required")
    py = Path(sys.executable).parent
    key = Path(os.environ.get('P4_DEVICE_KEY_FILE') or ROOT / '.local/p4_local_direct/device_key.bin')
    assert key.is_file() and 1 <= key.stat().st_size <= 128
    env = dict(os.environ, ZEPHYR_BASE=str(SDK / 'zephyr'), ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',
               PYTHONUTF8='1', PATH=os.pathsep.join(map(str, [py, py/'Scripts',
               Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])/'bin', os.environ['PATH']])))
    cmake = str(py/'Scripts/cmake.exe')
    out.mkdir(parents=True, exist_ok=True)

    def run(name, options, reject=None):
        target = out/name
        if target.exists():
            raise FileExistsError(target)
        args = [cmake, '-G', 'Ninja', '-B', str(target), '-S', str(APP),
                '-DUSER_CACHE_DIR=' + str(out/'cache')]
        args += ['-D%s=%s' % item for item in dict({'BOARD': BOARD}, **options).items()]
        with (out/(name+'.log')).open('wb') as log:
            rc = subprocess.call(args, env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            if not reject and not rc:
                rc = subprocess.call([cmake, '--build', str(target), '-j', '12'],
                                     env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        (out/(name+'.rc')).write_text(str(rc))
        print(name, rc, reject or 'link', flush=True)
        if reject:
            assert rc and reject in (out/(name+'.log')).read_text('utf8', 'replace')
        else:
            assert rc == 0 and (target/'zephyr/zephyr.elf').is_file()

    local = dict(P4_LOCAL_UPLOAD='ON', P4_DEVICE_KEY_FILE=key.resolve().as_posix())
    watch = dict(local, P4_R14_DIAG='ON', P4_READER='ON', P4_LOCAL_FAULT_TEST='ON')
    trimmed = dict(local, OVERLAY_CONFIG=OVERLAYS, EPD_UTF8_TRIAL='OFF', P4_W52_TRIM='ON')
    run('trim', dict(trimmed, P4_READER='OFF'))
    for profile in ('r15', 'r14'):
        run(BOARD+'_'+profile, dict(watch, P4_R15_TRIM='ON' if profile == 'r15' else 'OFF'))
    run('standard', {})
    integrated = dict(trimmed, P4_READER='ON')
    for name, change in [('board', dict(BOARD=BOARD+'_i8')), ('watch', dict(P4_R14_DIAG='ON')),
                         ('key', dict(P4_DEVICE_KEY_FILE='')), ('fault', dict(P4_LOCAL_FAULT_TEST='ON'))]:
        run('reject_'+name, dict(integrated, **change), 'W52 trim requires')
    run('reject_legacy', dict(integrated, OVERLAY_CONFIG='epd_se0390nqz02.conf;epd_v193_legacy.conf'),
        'Invalid W52')
    run('reject_r15', dict(integrated, P4_R15_TRIM='ON'), 'R15 requires')
    sys.path.insert(0, str(ROOT/'tools/p4_v205_r15'))
    import verify_reader
    verify_reader.OUTPUT = out
    verify_reader.main()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    main(parser.parse_args().output.resolve())
