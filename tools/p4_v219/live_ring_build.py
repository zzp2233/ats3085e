"""Build isolated W52 negotiated-ring images. No hardware or protected package."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
APP = ROOT/'TAG_ZS3085E_241230/application/bt_watch_no_psram'
TOOLS = ROOT/'tools'
OPTIONS = dict(measure_v218=True, recovery=True, compare_v219=True, drain_fetch_v219=True,
               arm_fetch_v219=True, dvfs_v219=True, ring_v219=True)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    files = [APP/'CMakeLists.txt', *(APP/'src/main'/name for name in (
        'p4_upload.c','p4_upload.h','p4_checkpoint.c','spi_link_p4.h','spi_link_p4_local.h',
        'system_app_shell.c','spi_link_file_host.h','p4_tls/client.c','p4_tls/tls_config.h','p4_tls/l25.c','p4_tls/hardware.c')),
        *(TOOLS/name for name in (
        'p4_v216/port.c','p4_v216/wire.h','p4_v217/build.py','p4_v217/adapter.c',
        'p4_v217/frame.c','p4_v217/adapter.h','p4_v217/spi217.inc','p4_v219/ring.h','p4_v222/shell_stack.conf'))]
    return ''.join(f'{digest(p)}  {p.relative_to(ROOT).as_posix()}\n' for p in files)


def build(dest, live, compact=False, overlap=False):
    dest.mkdir(exist_ok=True, parents=True)
    out = dest/('w52' if live else 'model')
    before = sources()
    with out.with_suffix('.sha256').open('x', encoding='utf-8') as f:
        f.write(before)
    compile_profile = runpy.run_path(str(TOOLS/'p4_v217/build.py'))['compile_profile']
    compile_profile(out, 'live' if live else 'candidate', **OPTIONS,
                    ring_live_v219=live, ring_model_v219=not live, compact_v219=compact, overlap_v219=overlap)
    assert sources() == before
    print('PASS', out, digest(out/'zephyr/zephyr.elf'))


def conflicts(dest, compact=False, overlap=False):
    """Reject incomplete profiles before toolchain setup or any key access."""
    out = dest/'conflicts'
    out.mkdir(exist_ok=False, parents=True)
    cmake = Path(sys.executable).parent/'Scripts/cmake.exe'
    gates = ('V217','V217_LIVE','V220_RECOVERY','V218_MEASURE','V219_COMPARE','V219_DVFS',
             'V219_DRAIN_FETCH','V219_ARM_FETCH','V219_RING','V219_RING_LIVE')
    cases = [(k, 'OFF') for k in gates]+[(k,'ON') for k in (
        'V219_COALESCE','V219_MEMORY','V219_RING_MODEL','V217_QUIET_TRACE',
        'V220_RESPONSE_LOSS','V219_TX_BURST','V222_RESTRICT_SHELL','LOCAL_FAULT_TEST')]
    if overlap:
        cases.append(('V219_COMPACT','OFF'))
    for name, value in cases:
        folder = out/name
        options = dict.fromkeys(gates, 'ON')
        if compact:
            options['V219_COMPACT'] = 'ON'
        if overlap:
            options['V219_OVERLAP'] = 'ON'
        options.update(DEVICE_KEY_FILE='not-a-key')
        options[name] = value
        result = subprocess.run([cmake,'-G','MinGW Makefiles','-S',APP,'-B',folder,
            '-DCMAKE_MAKE_PROGRAM=C:/Actions/ZEPHYR_SDK/1.10/bin/make.exe',
            *(f'-DP4_{k}={v}' for k,v in options.items())],cwd=ROOT,
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        folder.with_suffix('.log').write_bytes(result.stdout)
        assert result.returncode != 0 and b'V219 ' in result.stdout, name
        assert not (folder/'compile_commands.json').exists()
    print('PASS rejected',len(cases),'conflicts')


def check(out, live, compact=False, overlap=False):
    from mother import check_stack, real, policy
    sys.path.insert(0, str(TOOLS/'p4_v222'))
    tables = runpy.run_path(str(TOOLS/'p4_v222/audit.py'))['tables']
    assert out.with_suffix('.sha256').read_text('utf-8') == sources()
    check_stack(out)
    cache = set((out/'CMakeCache.txt').read_text('utf-8').splitlines())
    flags = {'V217':True,'V217_LIVE':live,'V220_RECOVERY':True,'V218_MEASURE':True,
             'V219_COMPARE':True,'V219_DVFS':True,'V219_DRAIN_FETCH':True,'V219_ARM_FETCH':True,
             'V219_RING':True,'V219_RING_LIVE':live,'V219_RING_MODEL':not live,
             'V219_MEMORY':False,'V219_COALESCE':False,'V217_QUIET_TRACE':False,
             'V222_RESTRICT_SHELL':False,'V219_COMPACT':compact, 'V219_OVERLAP':overlap}
    for name, enabled in flags.items():
        assert 'P4_'+name+':BOOL='+('ON' if enabled else 'OFF') in cache, name
    assert 'CMAKE_HOME_DIRECTORY:INTERNAL='+APP.as_posix() in cache
    assert (out/'src/main/p4_local_key.h').is_file() == live
    if not live:
        assert not list(out.rglob('p4_local_key.h'))
    commands = {Path(c['file']).resolve():c['command'] for c in
                json.loads((out/'compile_commands.json').read_text('utf8'))}
    main = APP/'src/main'
    sdk_tls = APP.parents[1]/'thirdparty/crypto/mbedtls/mbedtls/library'
    for src in (TOOLS/'p4_v216/port.c', TOOLS/'p4_v217/frame.c', TOOLS/'p4_v217/adapter.c',
                main/'p4_tls/client.c', sdk_tls/'ssl_tls.c', sdk_tls/'ssl_msg.c',
                TOOLS/'p4_v218/stamps.c', main/'system_app_shell.c', main/'p4_upload.c',
                main/'p4_checkpoint.c'):
        cmd = commands[src]
        for flag,enabled in flags.items():
            if flag != 'V219_COMPARE':  # CMake-only gate
                assert ('-DP4_'+flag+'=1' in cmd) == enabled, (src, flag)
        for flag in ('V220_RESPONSE_LOSS','V219_TX_BURST','LOCAL_FAULT_TEST','EMBEDDED_VALIDATION'):
            assert '-DP4_'+flag+'=1' not in cmd, (src,flag)
    for unit,headers in [('system_app_shell.c',['p4_v217/spi217.inc']),
                         ('frame.c',['p4_v219/ring.h','p4_v216/wire.h']),
                         ('port.c',['p4_v216/wire.h'])]:
        deps, = (out/'CMakeFiles/app.dir').rglob(unit+'.obj.d')
        text = deps.read_text().replace('\\','/').lower()
        for name in headers:
            header = TOOLS/name
            assert header.as_posix().lower() in text and deps.stat().st_mtime_ns >= header.stat().st_mtime_ns
    z = out/'zephyr'
    assert {'CONFIG_DVFS=y','CONFIG_SHELL_STACK_SIZE=4096','CONFIG_SHELL_DBG=y',
            'CONFIG_EPD_W52_READER=y'} <= set((z/'.config').read_text().splitlines())
    with (z/'zephyr.elf').open('rb') as f:
        elf = real.ELFFile(f)
        sym = {s.name:s for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
        assert {'p4_checkpoint_save','p4_v217_upload','p4_v217_exchange','p4_v216_transport',
                'p4_tls_request','p4_spi_request','p4_upload_run','p4_v217_block',
                'spi_acts_spi2_circular_transfer','chunk_rx','last_arm','speed219'} <= sym.keys()
        for name in ('pipe219','p4_tls_preseal219','p4_tls_can_preseal219','p4_v219_grant_start'):
            assert (name in sym) == overlap, name
        if overlap:
            assert sym['pipe219']['st_size'] <= 4700 and sym['put_stack']['st_size'] == 10240
        assert not {'memory219','image219','shell_p4219ring','p4_fixture_key'} & sym.keys()
        assert ('p4_local_key' in sym) == live and sym['shell_uart_stack']['st_size'] == 4096
        t = tables(elf,sym)
        assert 'dbg' in t['roots'] and 'p4219ring' not in t['app']
        for name in ('p4local','p4218cal','p4uploadfile')+(('p4reconcile',) if live else ()):
            assert t['app'][name][1] == sym['shell_'+name]['st_value'], name
        assert ('p4reconcile' in t['app']) == live
    image = (z/'zephyr.bin').read_bytes()
    assert (b'V219 overlap staged=' in image) == overlap
    cap = 0x02190087 if compact else 0x02190076
    for marker in (b'V219 CPU before=', b'V219 READY grants=', b'P4_RECOVERY_HEAD',
                   b'P4RECOV.LOG', b'V218 %s %s t=%u', cap.to_bytes(4,'little')):
        assert marker in image, marker
    assert not any(m in image for m in (b'V219R END run=',b'p4219ring\0',b'DROP_PUT_ACK',b'DROP_COMPLETE_ACK'))
    assert (TOOLS/'p4_v219/ring.h').read_bytes() == (UMA/'tools/p4_v217/ring219.h').read_bytes()
    assert (TOOLS/'p4_v216/wire.h').read_bytes() == (UMA/'tools/p4_v216/wire.h').read_bytes()
    if live:
        real.BUILD = policy.BUILD = out
        real.trust()
        policy.verify()
        assert image.count((real.CERT/'object_root.der').read_bytes()) == 1
        assert real.HOST.encode()+b'\0' in image and b'--ats-tls\0' in image
        assert not any(m in image for m in (b'fixture.invalid',b'offline.invalid',b'p4quiet\0',
                       b'other.invalid',b'imei_suffix=',b'X-Amz-Signature=',b'PRIVATE KEY-----',
                       b'Bearer ',b'127.0.0.1'))
    return dict(elf=digest(z/'zephyr.elf'),image=digest(z/'zephyr.bin'),config=digest(z/'.config'),
                flags=flags, capability=f'{cap:08x}', roots=sorted(t['roots']), app=sorted(t['app']))


def package(out, compact=False, overlap=False):
    from mother import FW, members, real
    report = check(out, True, compact, overlap)
    stage = out/'_firmware'
    sdk = ROOT/'TAG_ZS3085E_241230/zephyr'
    if not stage.exists():
        os.chdir(sdk)
        runpy.run_path('build.py')['build_firmware'](real.BOARD, str(out),
            str(sdk/'boards/arm'/real.BOARD), str(real.APP), str(real.APP/'boards'/real.BOARD))
    real.package(out)
    source, = stage.glob('*.fw')
    assert real.digest(FW) == 'eec2fb3bda80d16044d0204f8b154a892f6cde2bbb7b45fcb2123006547e3437'
    old,new = members(FW),members(source)
    assert list(old) == list(new) and [k for k in old if old[k] != new[k]] == [b'upgrade.fw']
    assert (out/'zephyr/zephyr.bin').read_bytes()[512:] in (stage/'bin_orig/app.bin').read_bytes()
    assert out.with_suffix('.sha256').read_text('utf-8') == sources()
    report.update(mother=digest(source),version='1.00_'+(stage/'fw_build_time.bin').read_text().strip())
    print('PASS mother only', report['version'], report['mother'], source)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--compact', action='store_true', help='L87 compact replies and 4608-byte TLS writes')
    parser.add_argument('--overlap',action='store_true',help='L89 stage the next TLS record during peer processing')
    parser.add_argument('mode', choices=('model','live','conflicts','check-model','check-live','mother'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    if args.overlap and not args.compact:
        parser.error('--overlap requires --compact')
    root = args.output.resolve()
    if args.mode in ('model','live'):
        build(root, args.mode == 'live', args.compact,args.overlap)
    elif args.mode == 'conflicts':
        conflicts(root, args.compact,args.overlap)
    else:
        result = package(root/'w52',args.compact,args.overlap) if args.mode=='mother' else (
            check(root/'model',False,args.compact,args.overlap) if args.mode=='check-model' else check(root/'w52',True,args.compact,args.overlap))
        (root/(args.mode+'.json')).write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
        print('PASS',args.mode,result['elf'])
