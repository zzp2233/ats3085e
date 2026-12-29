"""Isolated W52 recovery builds. Optional two-ID loss diagnostics or SCLK trial."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT/'TAG_ZS3085E_241230'
APP = SDK/'application/bt_watch_no_psram'
STACK = ROOT/'tools/p4_v222/shell_stack.conf'
SOURCE = APP/'src/main'
NAMES = ('DROP_PUT_ACK', 'DROP_COMPLETE_ACK')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_shell_object(folder, cmd, dep):
    # An archived image may predate a line ending cleanup in the SPI header.
    # In that case require exact object equivalence, without replacing the archive.
    obj = dep.with_suffix('')
    assert obj.name == 'system_app_shell.c.obj'
    target = ' -o ' + str(obj.relative_to(folder)) + ' '
    assert cmd.count(target) == 1 and ' -c ' in cmd
    with TemporaryDirectory(dir=folder.parent) as tmp:
        rebuilt = Path(tmp)/obj.name
        invocation = cmd.replace(target, ' -o "' + str(rebuilt) + '" ')
        env = dict(os.environ, SOURCE_DATE_EPOCH='1798452951')
        subprocess.run(invocation, check=True, cwd=folder, env=env, stdout=subprocess.PIPE)
        assert rebuilt.read_bytes() == obj.read_bytes()
        print('PASS current SPI header, identical rebuilt shell object', sha(obj))


def verify(folder, live, ids):
    cache = (folder/'CMakeCache.txt').read_text(encoding='utf-8')
    for key, want in dict(V217=True, V217_LIVE=live, V220_RECOVERY=True, V218_MEASURE=False,
                          V219_COMPARE=False, V219_COALESCE=False, V217_QUIET_TRACE=False,
                          W52_TRIM=True, LOCAL_UPLOAD=True, READER=True).items():
        assert f'P4_{key}:BOOL={"ON" if want else "OFF"}' in cache
    assert 'CONFIG_SHELL_STACK_SIZE=4096' in (folder/'zephyr/.config').read_text(encoding='utf8')
    cmds = {Path(c['file']).resolve():c['command'] for c in
            json.loads((folder/'compile_commands.json').read_text(encoding='utf8'))}
    flags = ['P4_V220_RECOVERY=1']
    if ids:
        flags.extend(['P4_V220_RESPONSE_LOSS=1', 'P4_V220_PUT_ID='+ids[0],
                      'P4_V220_COMPLETE_ID='+ids[1]])
    elif ids is None:
        flags.append('P4_V220_DONE_RESYNC=1')
    elif live:
        flags.append('P4_V220_SCLK2=1')
    for name in ('p4_upload.c', 'p4_checkpoint.c', 'system_app_shell.c'):
        source = SOURCE/name
        cmd = cmds[source]
        assert all('-D'+flag in cmd for flag in flags)
        if not ids:
            assert all(token not in cmd for token in ('P4_V220_RESPONSE_LOSS','P4_V220_PUT_ID',
                                                      'P4_V220_COMPLETE_ID','P4_LOCAL_FAULT_TEST'))
        assert ('-DP4_V217_LIVE=1' in cmd) == live
        dep, = (folder/'CMakeFiles/app.dir').rglob(name+'.obj.d')
        assert dep.stat().st_mtime_ns >= source.stat().st_mtime_ns
        if name == 'system_app_shell.c':
            assert (SOURCE/'spi_link_p4.h').as_posix().lower() in dep.read_text().replace('\\','/').lower()
            if not ids and dep.stat().st_mtime_ns < (SOURCE/'spi_link_p4.h').stat().st_mtime_ns:
                check_shell_object(folder, cmd, dep)
    image = (folder/'zephyr/zephyr.bin').read_bytes()
    for marker in (*(ids or ()), 'P4_RECOVERY_HEAD', 'P4RECOV.LOG'):
        assert marker.encode()+b'\0' in image, marker
    assert (b'INIT_RESYNC\0' in image) == (ids is None)
    for marker in NAMES:
        assert (marker.encode()+b'\0' in image) == bool(ids)
    assert b'V218 %s %s t=%u' not in image
    assert live == (folder/'src/main/p4_local_key.h').is_file()
    print('PASS', folder.name, 'Shell 4096, recovery,', 'two response masks' if ids else 'no injection',
          sha(folder/'zephyr/zephyr.elf'))


def build(folder, live, ids):
    if folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(parents=True)
    python = Path(sys.executable).parent
    cmake = python/'Scripts/cmake.exe'
    gcc = Path(os.environ['GNUARMEMB_TOOLCHAIN_PATH'])
    env = {k:v for k,v in os.environ.items() if not k.startswith('P4_') and
           k not in ('OVERLAY_CONFIG', 'CONF_FILE', 'EXTRA_CONF_FILE', 'CMAKE_ARGS',
                     'CFLAGS', 'CXXFLAGS', 'EXTRA_CFLAGS')}
    paths = [python, python/'Scripts', gcc/'bin', *map(Path,env['PATH'].split(os.pathsep))]
    env.update(CCACHE_DIR=str(folder/'ccache'), ZEPHYR_BASE=str(SDK/'zephyr'),
               ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb', PYTHONUTF8='1', SOURCE_DATE_EPOCH='1798452951',
               PATH=os.pathsep.join(str(p) for p in paths if not (p/'sh.exe').is_file()))
    flags = (f'-DP4_V220_RESPONSE_LOSS=1 -DP4_V220_PUT_ID={ids[0]} -DP4_V220_COMPLETE_ID={ids[1]}'
             if ids else '-DP4_V220_DONE_RESYNC=1' if ids is None else '-DP4_V220_SCLK2=1' if live else '')
    args = [cmake, '-G', 'MinGW Makefiles', '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
            '-DUSE_CCACHE=OFF','-DCMAKE_EXPORT_COMPILE_COMMANDS=ON','-S',APP,'-B',folder,
            '-DUSER_CACHE_DIR='+str(folder/'cache'), '-DBOARD=ats3085e_dev_watch_ext_nor',
            '-DEPD_UTF8_TRIAL=OFF', '-DEXTRA_CFLAGS='+flags,
            '-DOVERLAY_CONFIG=epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf;'+STACK.as_posix(),
            '-DP4_LOCAL_UPLOAD=ON','-DP4_W52_TRIM=ON','-DP4_READER=ON','-DP4_ATS_TLS=ON',
            '-DP4_V217=ON','-DP4_V220_RECOVERY=ON']
    if live:
        args += ['-DP4_V217_LIVE=ON',
                 '-DP4_DEVICE_KEY_FILE='+(ROOT/'.local/p4_local_direct/device_key.bin').as_posix()]
    with folder.with_suffix('.log').open('xb') as log:
        for command in (args, [cmake,'--build',folder,'-j','10']):
            subprocess.run(command, check=True, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    verify(folder, live, ids)


def package(out):
    import candidate
    sys.path.insert(0, str(candidate.HISTORY))
    from package_live import real, policy, members, FW
    real.BUILD = policy.BUILD = out/'w52'
    real.PEER = out/'current/peer'
    real.audit()
    policy.verify()
    image = (real.BUILD/'zephyr/zephyr.bin').read_bytes()
    assert b'p4reconcile\0' in image
    sdk = SDK/'zephyr'
    stage = real.BUILD/'_firmware'
    if not stage.exists():
        os.chdir(sdk)
        runpy.run_path('build.py')['build_firmware'](real.BOARD, str(real.BUILD),
            str(sdk/'boards/arm'/real.BOARD), str(real.APP), str(real.APP/'boards'/real.BOARD))
    real.package(real.BUILD)
    src, = stage.glob('*.fw')
    old, new = members(FW), members(src)
    assert list(old) == list(new) and [k for k in old if old[k]!=new[k]] == [b'upgrade.fw']
    assert image[512:] in (stage/'bin_orig/app.bin').read_bytes()
    print('PASS mother only', '1.00_'+(stage/'fw_build_time.bin').read_text().strip(), sha(src), src)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('action', choices=('model','live','audit','package'))
    cli.add_argument('put_id', nargs='?')
    cli.add_argument('complete_id', nargs='?')
    cli.add_argument('--sclk2', action='store_true', help='no injection, SCLK drive 2 for LIVE POST only')
    cli.add_argument('--done-resync', action='store_true', help='one confirmed resync for a prior DONE record')
    args = cli.parse_args()
    ids = (args.put_id,args.complete_id)
    if not __debug__:
        cli.error('assertions required')
    if args.done_resync:
        if any(ids) or args.sclk2:
            cli.error('DONE resync requires standard pads and no injection')
        ids = None
    elif args.sclk2:
        if any(ids):
            cli.error('the clock trial forbids diagnostic IDs')
        ids = ()
    elif len(set(ids)) != 2 or not all(x and re.fullmatch('20[0-9]{12}',x) for x in ids):
        cli.error('two independent 14-digit diagnostic recording IDs and assertions required')
    out = args.root.resolve()
    if args.action in ('model','live'):
        live = args.action == 'live'
        build(out/('w52' if live else 'model'), live, ids)
    else:
        verify(out/'model', False, ids)
        verify(out/'w52', True, ids)
        if args.action == 'package':
            package(out)
