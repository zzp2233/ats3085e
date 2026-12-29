"""Verify the fixed-fixture artifacts without any serial, network or key access."""
from pathlib import Path
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import json

from mother import ROOT, FW, members, real, check_stack
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')


def ats(folder):
    check_stack(folder)
    real.BUILD = folder
    cache = (folder/'CMakeCache.txt').read_text(encoding='utf8')
    for flag in ('V217','V219_MEMORY','V219_RING','V219_ARM_FETCH','V219_DRAIN_FETCH',
                 'V220_RECOVERY','V218_MEASURE','V219_COMPARE'):
        assert 'P4_'+flag+':BOOL=ON' in cache
    assert 'P4_V217_LIVE:BOOL=OFF' in cache and not list(folder.rglob('p4_local_key.h'))
    commands = {Path(c['file']).resolve(): c['command'] for c in
                json.loads((folder/'compile_commands.json').read_text('utf8'))}
    for unit in (ROOT/'tools/p4_v217/frame.c', real.APP/'src/main/system_app_shell.c'):
        cmd = commands[unit]
        assert '-DP4_V219_MEMORY=1' in cmd and '-DP4_V217_LIVE=1' not in cmd and 'P4_LOCAL_DEVICE_KEY' not in cmd
        dep, = (folder/'CMakeFiles/app.dir').rglob(unit.name+'.obj.d')
        assert dep.stat().st_mtime_ns >= unit.stat().st_mtime_ns
    image = (folder/'zephyr/zephyr.bin').read_bytes()
    for marker in (b'V219 CPU before=', b'V219 READY grants=', b'V219R END run=', b'p4local\0',
                   b'p4219ring\0', b'dbg\0', b'V219R ATS run='):
        assert marker in image, marker
    stage = folder/'_firmware'
    if not stage.exists():
        sdk = ROOT/'TAG_ZS3085E_241230/zephyr'
        os.chdir(sdk)
        runpy.run_path('build.py')['build_firmware'](real.BOARD, str(folder),
            str(sdk/'boards/arm'/real.BOARD), str(real.APP), str(real.APP/'boards'/real.BOARD))
    real.package(folder)
    source, = stage.glob('*.fw')
    assert real.digest(FW) == 'eec2fb3bda80d16044d0204f8b154a892f6cde2bbb7b45fcb2123006547e3437'
    old, new = members(FW), members(source)
    assert list(old) == list(new) and [k for k in old if old[k] != new[k]] == [b'upgrade.fw']
    assert image[512:] in (stage/'bin_orig/app.bin').read_bytes()
    print('PASS mother only', real.digest(source), source)


def peer(folder, label, verify_only=False):
    sys.path.insert(0,str(UMA/'tools/p4_v217'))
    import release_live217 as live
    from build217 import sdk, manifest
    binary = folder/'image/app.bin'
    elf = binary.with_suffix('.elf')
    assert (folder/'inputs.sha256').read_text('utf8') == manifest()
    for f in (sdk.CP, sdk.OLD):
        assert (f.stat().st_size,sdk.sha(f)) == sdk.INPUTS[f]
    assert (ROOT/'tools/p4_v219/fixture219.h').read_bytes() == (UMA/'tools/p4_v217/fixture219.h').read_bytes()
    assert (ROOT/'tools/p4_v219/ring.h').read_bytes() == (UMA/'tools/p4_v217/ring219.h').read_bytes()
    assert 'P4_V219_MEMORY=1' in (folder/'command.txt').read_text()
    dest = UMA/'artifacts/board_test/V2/P4_V2_0/V2.0.19'/label
    name = 'P4_V2_0_V2.0.19_'+label+'_DIAG_UMA503_R10_MEMORY'
    if verify_only:
        live.verify(dest/'SHA256SUMS.txt',dest)
        live.verify(dest/'inputs.sha256',UMA)
        package = dest/(name+'_APP_ONLY.zip')
        assert (dest/(name+'.elf')).read_bytes()==elf.read_bytes()
        assert live.check(package,app=binary) == (dest/'components.txt').read_text('utf8')
        print('PASS archived APP_ONLY',sdk.sha(package),package)
        return
    assert not dest.exists()
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        raw = Path(tmp)/'app.bin'
        subprocess.run([sdk.CC+'objcopy.exe','-O','binary',elf,raw],check=True)
        assert raw.read_bytes() == binary.read_bytes()
        out = Path(tmp)/label
        package = out/(name+'_APP_ONLY.zip')
        live.package(target=package,app=binary)
        assert live.check(package,app=raw) == (out/'components.txt').read_text('utf8')
        shutil.copy2(elf,out/(name+'.elf'))
        for f in ('build.log','inputs.sha256','command.txt','nm.txt'):
            shutil.copy2(folder/f,out/f)
        (out/'SHA256SUMS.txt').write_text(''.join(
            f'{sdk.sha(p)}  {p.name}\n' for p in sorted(out.iterdir())),encoding='utf8')
        live.verify(out/'SHA256SUMS.txt',out)
        print('PASS APP_ONLY',sdk.sha(package),dest/package.name)
        out.rename(dest)


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('assertions required')
    folder = Path(sys.argv[2]).resolve()
    if sys.argv[1]=='ats': ats(folder)
    elif sys.argv[1]=='peer': peer(folder,sys.argv[3])
    elif sys.argv[1]=='check': peer(folder,sys.argv[3],True)
    else: raise ValueError(sys.argv[1])
