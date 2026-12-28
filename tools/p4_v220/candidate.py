"""Build profiles or package a V220 candidate under a caller-selected isolated directory."""
import argparse
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
V217 = ROOT/'tools/p4_v217'
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
HISTORY = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_17'


def build(out, profile):
    out.mkdir(parents=True, exist_ok=True)
    if profile == 'peer':
        sys.path.insert(0, str(UMA/'tools/p4_v217'))
        import build217
        if (out/profile).exists():
            raise FileExistsError(out/profile)
        build217.build('live', dest=out/profile)
        return
    compile_profile = runpy.run_path(str(V217/'build.py'))['compile_profile']
    folder = out / {'live':'w52','v218':'timing/.local/v218/uart/model'}.get(profile, profile)
    folder.parent.mkdir(parents=True,exist_ok=True)
    compile_profile(folder,
                    'live' if profile == 'live' else 'candidate',
                    recovery=profile in ('model','live'), measure_v218=profile == 'v218')


def package(out):
    sys.path.insert(0, str(HISTORY))
    from package_live import real, policy, members, FW
    real.BUILD = policy.BUILD = out/'w52'
    real.PEER = out/'peer'
    real.audit()
    policy.verify()
    raw = (real.BUILD/'zephyr/zephyr.bin').read_bytes()
    assert b'P4_RECOVERY_HEAD' in raw and b'P4RECOV.LOG' in raw
    assert b'p4reconcile\0' in raw and b'V218 %s %s t=%u' not in raw
    sdk = ROOT/'TAG_ZS3085E_241230/zephyr'
    stage = real.BUILD/'_firmware'
    if not stage.exists():
        os.chdir(sdk)
        runpy.run_path('build.py')['build_firmware'](real.BOARD,str(real.BUILD),
                str(sdk/'boards/arm'/real.BOARD),str(real.APP),str(real.APP/'boards'/real.BOARD))
    real.package(real.BUILD)
    src, = stage.glob('*.fw')
    old, new = members(FW), members(src)
    assert old.keys() == new.keys() and [k for k in old if old[k]!=new[k]] == [b'upgrade.fw']
    assert raw[512:] in (stage/'bin_orig/app.bin').read_bytes()
    dest = out/'P4_V2_0_V2.0.20_RC_ATS3085E_W52_KEEP_NOR.fw'
    if not dest.exists():
        with dest.open('xb') as f:
            f.write(src.read_bytes())
    assert dest.read_bytes() == src.read_bytes()
    print('PASS', '1.00_'+(stage/'fw_build_time.bin').read_text().strip(),real.digest(dest),dest.name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('out',type=Path)
    parser.add_argument('action',choices=['model','live','peer','v217','v218','package'])
    args = parser.parse_args()
    assert __debug__
    folder = args.out.resolve()
    if args.action == 'package':
        package(folder)
    else:
        build(folder,args.action)
