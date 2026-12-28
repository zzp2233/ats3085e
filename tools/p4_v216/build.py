"""Keyless ARM build and comparison with two pre-change builds from p4_v214/build.py."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / '.local/t216'
SDK = ROOT / 'TAG_ZS3085E_241230'
APP = SDK / 'application/bt_watch_no_psram'
sys.path.insert(0, str(ROOT / '.local/epd_testlib'))
from elftools.elf.elffile import ELFFile


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(name, profile):
    out = OUT / name
    OUT.mkdir(exist_ok=True, parents=True)
    if out.exists():
        raise FileExistsError(out)
    env = {k: v for k, v in os.environ.items() if not k.startswith('P4_') and
           k not in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS')}
    with (OUT / (name+'.log')).open('xb') as log:
        def run(*cmd, check=True):
            print(subprocess.list2cmdline(cmd), flush=True)
            return subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=check)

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
                '-DP4_ATS_TLS=ON', '-DP4_V216=ON']
        out.mkdir()
        if profile == 'conflicts':
            for flag in ('ATS_TLS=OFF', 'DEVICE_KEY_FILE=forbidden', 'R15_TRIM=ON', 'ECHO_BENCH=ON',
                         'SPI_BENCH=ON', 'BUNDLE_DIR=forbidden', 'LOCAL_FAULT_TEST=ON'):
                d = out / flag.split('=')[0]
                rc = run(*args, '-B', d, '-DUSER_CACHE_DIR='+str(d/'cache'), '-DP4_'+flag, check=False)
                assert rc.returncode and not (d/'compile_commands.json').exists()
            return
        run(*args, '-B', out, '-DUSER_CACHE_DIR='+str(out/'cache'))
        run(cmake, '--build', out, '-j', '12')


def audit(out, profile, before=False):
    z = out/'zephyr'
    elf = z/'zephyr.elf'
    candidate = profile == 'candidate'
    assert not (out/'_firmware').exists()
    cache = (out/'CMakeCache.txt').read_text('utf8')
    assert 'P4_ATS_TLS:BOOL='+('ON' if candidate else 'OFF') in cache
    if not before:
        assert 'P4_V216:BOOL='+('ON' if candidate else 'OFF') in cache
    assert ('P4_R15_TRIM:BOOL=ON' in cache) == (profile == 'r15')
    assert ('P4_W52_TRIM:BOOL=ON' in cache) == (profile != 'r15')
    with elf.open('rb') as f:
        e = ELFFile(f)
        assert e['e_machine'] == 'EM_ARM'
        symbols = sorted((s.name, s['st_value'], s['st_size']) for s in
                         e.get_section_by_name('.symtab').iter_symbols() if s['st_value'] and s['st_size'])
    names = {s[0] for s in symbols}
    assert {'p4_spi_request', 'shell_p4uploadfile'} <= names
    # Keyless R15 strips the upload engine but retains its diagnostic binding.
    assert ('p4_spi_test_request' if profile == 'r15' else 'p4_upload_run') in names
    for sym in ('p4_tls_request', 'p4_l25_transport', 'p4_v216_transport'):
        assert (sym in names) == candidate, sym
    assert ('p4_local_key' in names) == (profile == 'daily')
    if candidate:
        assert not (out/'src/main/p4_local_key.h').exists()
        cfg = (z/'.config').read_text('utf8')
        assert all('CONFIG_'+s in cfg for s in ('STACK_SENTINEL=y', 'INIT_STACKS=y',
                   'THREAD_STACK_INFO=y', 'PSRAM_SIZE=0', 'SE=y'))
        assert 'CONFIG_FS_FATFS_MOUNT_MKFS=y' not in cfg
        dep, = (out/'CMakeFiles/app.dir').rglob('port.c.obj.d')
        headers = dep.read_text('utf8').replace(chr(92), '/').lower()
        for path in (HERE/'wire.h', HERE/'port.h', HERE.parent/'p4_v209/wire.h',
                     APP/'src/main/p4_tls/client.h', APP/'src/main/spi_link_file_batch_protocol.h'):
            assert path.as_posix().lower() in headers and path.stat().st_mtime <= elf.stat().st_mtime
            print('included', path, sha(path))
    commands = {Path(c['file']).resolve(): c['command'] for c in
                json.loads((out/'compile_commands.json').read_text('utf8'))}
    main = APP/'src/main'
    assert main/'p4_upload.c' in commands
    for p in (main/'p4_tls/l25.c', main/'p4_tls/client.c', HERE/'port.c'):
        assert (p in commands) == candidate
        if candidate:
            assert p.stat().st_mtime <= elf.stat().st_mtime and '-DP4_ATS_TLS=1' in commands[p]
            print('compiled', p, sha(p))
    print(profile, elf, sha(elf), 'BIN', sha(z/'zephyr.bin'), 'symbols', len(symbols),
          hashlib.sha256(json.dumps(symbols).encode()).hexdigest())
    m = (z/'zephyr.map').read_text('utf8', errors='replace')
    for region, name in [('FLASH', '_flash_used'), ('SRAM', '_image_ram_end'), ('SHARE_RAM', '__share_ram_end')]:
        start, cap = map(lambda x: int(x, 16), re.search(
            r'^'+region+r'\s+(0x\w+)\s+(0x\w+)', m, re.M).groups())
        end = int(re.search(r'^\s+(0x\w+)\s+'+name+r' = ', m, re.M).group(1), 16)
        used = end if region == 'FLASH' else end-start
        assert 0 < used <= cap and (region != 'SRAM' or cap-used >= 8192)
        print(region, 'used', used, 'free', cap-used)
    return sha(z/'zephyr.bin'), symbols


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=('daily', 'r15', 'candidate', 'conflicts'))
    parser.add_argument('name')
    parser.add_argument('--compare', help='pre-change build name')
    parser.add_argument('--audit-only', action='store_true')
    args = parser.parse_args()
    assert args.name.isalnum() and (not args.compare or args.compare.isalnum())
    if not args.audit_only:
        build(args.name, args.profile)
    if args.profile == 'conflicts':
        assert (OUT/(args.name+'.log')).read_bytes().count(b'V216 requires') == 7
    else:
        after = audit(OUT/args.name, args.profile)
        if args.compare:
            assert after == audit(OUT/args.compare, args.profile, True)
            print('identical BIN and effective symbols')
    print('PASS', args.profile)
