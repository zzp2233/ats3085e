"""Rebuild the L40 W52 KEEP_NVRAM variant from the archived maker inputs, offline."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from board_accept import config_values, sdfs_files
from board_evidence import require
from board_ota import FW, FW_SHA
from board_prepare import ROOT, digest, members
from board_vendor import DIGESTS, NAME, PACKAGE_SHA


SDK = ROOT / 'TAG_ZS3085E_241230/zephyr/tools'
CONFIG_TOOL = Path('C:/Program Files (x86)/Actions/Config Tool/1.32.01/Tools/MakeUsrCfg-v20.exe')
INPUT_SHA = '41852c31d32e34dab979c518154459235a23327e0c83c0af02f60b6a0260f70b'
XML_SHA = '325f1469073cc7fa51dd0aa2674f7f110ac6a65e88a153c022f43352fd7d1bef'
OVERRIDE_SHA = 'ad363d63a13234f748b5bbfa1763e4a71cb85acf3444ee192a6049fe1b87cf63'

# Config Tool ships a 32-bit Python 2.7 DLL without a python.exe. All paths
# supplied to this child are local build inputs. It has no transport object.
NATIVE_LAUNCHER = r"""
$ErrorActionPreference = 'Stop'
Add-Type @"
using System.Runtime.InteropServices;
public class MakerPython {
    [DllImport("python27.dll", CallingConvention=CallingConvention.Cdecl)] public static extern void Py_Initialize();
    [DllImport("python27.dll", CallingConvention=CallingConvention.Cdecl)] public static extern int PyRun_SimpleString(string s);
    [DllImport("python27.dll", CallingConvention=CallingConvention.Cdecl)] public static extern void Py_Finalize();
}
"@
[MakerPython]::Py_Initialize()
$rc = [MakerPython]::PyRun_SimpleString("execfile('probe.py')")
[MakerPython]::Py_Finalize()
exit $rc
"""

NATIVE_PROBE = r"""
import hashlib, json, os, sys, types
sys.path.insert(0, os.environ['PYTHONHOME'])

# Upgrade imports application/UI modules even when only parsing PRODUCT_CONFIG.
class OfflineModule(types.ModuleType):
    def __getattr__(self, name):
        if name == '__all__':
            return []
        if self.__name__ == 'common_decorator':
            def decorator(*args, **kwargs):
                if len(args) == 1 and callable(args[0]):
                    return args[0]
                return lambda fn: fn
            return decorator
        return type(str(name), (object,), {})

for dependency in ('common_decorator', 'usb_switch', 'ota_process', 'FWConvert'):
    sys.modules[dependency] = OfflineModule(dependency)
import FirmwareOp, Upgrade

class Log(object):
    def __getattr__(self, name):
        return lambda *args, **kwargs: None

class Port(object):
    connect_type = 'ADFU'
    sdk_reliable = False

class Evaluated(Exception):
    pass

class OfflinePlan(Upgrade.Production):
    def __del__(self):
        pass
    def AdfuScriptParse(self, key):
        if key != 'PRODUCT_CONFIG' or Upgrade.Production.AdfuScriptParse(self, key) is not None:
            raise ValueError('production plan unavailable')
        rows = []
        for command in self.adfu_cmd_list:
            row = list(command)
            if row[0] == 'swrite':
                address = int(row[1], 0)
                if address == 0x1db000:
                    with open(tag + '.sdfs', 'wb') as stream:
                        stream.write(row[3])
                row[3] = hashlib.sha256(row[3]).hexdigest()
            elif row[0] == 'adfu_switch':
                row[1] = hashlib.sha256(row[1]).hexdigest()
            rows.append(row)
        flags = [bool(self.keep_user_data), bool(self.keep_factory_data), bool(self.erase_entire_storage)]
        with open(tag + '.json', 'w') as stream:
            json.dump(dict(flags=flags, commands=rows), stream)
        raise Evaluated()

for tag in ('mother', 'candidate'):
    plan = OfflinePlan(os.path.abspath(tag + '.fw'), 0, Log())
    plan.script_dll = os.path.join(os.environ['PYTHONHOME'], 'Script.dll')
    if not plan.InitMaker(plan.script_dll):
        raise ValueError('vendor initialization failed')
    plan.product_mode = True
    try:
        plan.Preprocess(Port())
    except Evaluated:
        continue
    raise ValueError('no product plan')
"""


def verify_package(mother, candidate, work):
    original, rebuilt = members(mother), members(candidate)
    require(digest(mother) == FW_SHA and list(original) == list(rebuilt) and
            {k for k in original if original[k] != rebuilt[k]} == {b'upgrade.fw'}, 'unexpected ATF delta')
    for name, group in [('mother', original), ('candidate', rebuilt)]:
        (work/(name+'.fw')).write_bytes(group[b'upgrade.fw'])
    (work/'probe.py').write_text(NATIVE_PROBE, encoding='ascii')
    vendor = str(CONFIG_TOOL.parents[1])
    env = dict(os.environ, PYTHONHOME=vendor, PYTHONPATH=vendor, PYTHONOPTIMIZE='1',
               PYTHONDONTWRITEBYTECODE='1', PATH=vendor + os.pathsep + os.environ['PATH'])
    ps = Path(os.environ['SystemRoot'])/'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
    subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-Command', NATIVE_LAUNCHER],
                   cwd=work, env=env, check=True, stdout=subprocess.PIPE)
    old, new = [json.loads((work/(tag+'.json')).read_text()) for tag in ('mother', 'candidate')]
    require(old['flags'] == [False, True, False] and new['flags'] == [True, True, False], 'storage policy')
    omit = ['serase', '0x1ee000', '0x2000', '0']
    require(old['commands'].count(omit) == 1, 'original user erase')
    expected = [row.copy() for row in old['commands'] if row != omit]
    for row in expected:
        if row[0] == 'swrite' and int(row[1], 0) == 0x1db000:
            row[3] = DIGESTS[0x1db000]
    require(new['commands'] == expected, 'unexpected production command or payload delta')
    writes = [r for r in new['commands'] if r[0] == 'swrite']
    frozen = dict(DIGESTS)
    require(frozen[0x400000] == hashlib.sha256(rebuilt[b'fonts.bin']).hexdigest(), 'font data mismatch')
    frozen[0x400000] = hashlib.sha256(b'').hexdigest()
    require(len(writes) == len(frozen) and {int(r[1], 0): r[3] for r in writes} == frozen,
            'rebuild differs from the installed L40 write payloads')
    old_files, new_files = [sdfs_files((work/(tag+'.sdfs')).read_bytes()) for tag in ('mother', 'candidate')]
    require(old_files == sdfs_files((FW/'ota_firmware/sdfs.bin').read_bytes()) and
            len(old_files) == 9 and old_files.keys() == new_files.keys() and
            {k for k in old_files if old_files[k] != new_files[k]} == {b'usrcfg.bin'}, 'SDFS member delta')
    require(not config_values(old_files[b'usrcfg.bin']) and
            config_values(new_files[b'usrcfg.bin']) == {(3, 0): 1} and
            hashlib.sha256(new_files[b'usrcfg.bin']).hexdigest() == OVERRIDE_SHA, 'SDFS override differs')


def input_hash(directory):
    result = hashlib.sha256()
    for path in sorted(p for p in directory.rglob('*') if p.is_file()):
        result.update(path.relative_to(directory).as_posix().encode() + b'\0')
        result.update(hashlib.sha256(path.read_bytes()).digest())
    return result.hexdigest()


def build(output, work):
    mother, = FW.glob('*.fw')
    require(digest(mother) == FW_SHA and digest(FW/'firmware.xml') == XML_SHA, 'L40 mother or XML differs')
    original = members(mother)
    files = work/'bin_orig'
    shutil.copytree(FW/'bin_orig', files)
    shutil.copyfile(FW/'firmware.xml', work/'firmware.xml')
    require(input_hash(files) == INPUT_SHA, 'L40 maker input tree differs')
    maker = SDK/'utils/windows/maker.exe'
    require(digest(maker) == 'c2a1a6fc7f1c8af8b97335a4db0c1c85b4bb1335fa7c2062ff17725f6080d5d1' and
            digest(CONFIG_TOOL) == '40e1dbabb041799b12e5b63071cf10d917b49b2eaa1f992a7e66bc319279f6f2',
            'vendor tool revision differs')
    config = files/'config'
    default = config/'defcfg.bin'
    policy = ET.parse(config/'config_factory.xml').find('.//config[@name="Factory_Settings"]')
    require(policy is not None and int(policy.get('cfg_id'), 0) == 3, 'factory configuration ID')
    offset = int(policy.get('offs'), 0)
    base = default.read_bytes()
    require(base[offset:offset+3] == bytes([0, 1, 0]), 'unexpected baseline storage policy')
    requested = work/'requested.bin'
    requested.write_bytes(base[:offset] + b'\x01' + base[offset+1:])
    override = config/'usrcfg.bin'
    require(config_values(override.read_bytes()) == {}, 'existing user settings overlay')
    override.unlink()
    subprocess.run([str(CONFIG_TOOL), '-c', str(default), str(requested), str(override)], cwd=work,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
    require(digest(override) == OVERRIDE_SHA and config_values(override.read_bytes()) == {(3, 0): 1},
            'unexpected user override')
    inner = files/'ATT/upgrade.fw'
    inner.unlink()
    run = subprocess.run([str(maker), '-c', str(files/'fw_maker.cfg'), '-o', str(inner), '-mf'],
                         cwd=files, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    require(inner.is_file() and b'Complete making,file at:' in run.stdout, f'maker failed ({run.returncode})')
    packed = work/NAME
    inputs = []
    for name, data in original.items():
        member = files/name.decode('ascii')
        if not member.is_file():
            member = files/'ATT'/name.decode('ascii')
        require(member == inner or member.read_bytes() == data, 'ATF sibling differs')
        inputs.append(str(member))
    subprocess.run([sys.executable, '-B', str(SDK/'build_atf_image.py'), '-o', str(packed), *inputs],
                   cwd=work, stdout=subprocess.PIPE, check=True)
    # The native preprocessor discovers optional resources in its working directory.
    evaluation = work/'evaluation'
    evaluation.mkdir()
    verify_package(mother, packed, evaluation)
    # The Windows rename publishes a complete file and refuses an existing target.
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as file:
        pending = Path(file.name)
    try:
        shutil.copyfile(packed, pending)
        os.rename(pending, output)
    finally:
        pending.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path, help='new output file, or existing .fw with --verify')
    parser.add_argument('--verify', action='store_true', help='independently evaluate an existing package')
    parser.add_argument('--archived', action='store_true', help='also require the exact L40 delivery SHA-256')
    args = parser.parse_args()
    if args.archived and not args.verify:
        parser.error('--archived is an additional check for --verify')
    if not args.verify and args.package.exists():
        parser.error('output file already exists')
    if args.archived:
        require(digest(args.package) == PACKAGE_SHA, 'package differs from the exact L40 delivery')
    with tempfile.TemporaryDirectory() as folder:
        if args.verify:
            mother, = FW.glob('*.fw')
            verify_package(mother, args.package, Path(folder))
        else:
            build(args.package, Path(folder))
        actual = digest(args.package)
        print(f'SHA-256 {actual}  {args.package.name}')
        print(f'Archived L40 bytes match: {actual == PACKAGE_SHA}')
        print('Production erase/write plan, nine payloads and SDFS settings match L40.')
