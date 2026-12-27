"""Windows launcher for the ATS3085E KEEP_NOR and UMA503-V7 APP_ONLY flashers."""
import argparse
from datetime import datetime
import hashlib
import importlib.util
from pathlib import Path
import re
import struct
import sys
from types import SimpleNamespace
import zlib

import ats3085e_bench as ats

ROOT = Path(__file__).resolve().parents[1]
UMA_ROOT = Path(r'D:\UMA503\UMA503-V7_OPENCPU_OC_2025.03.14_1644')
# Confirmed COM4 bench, 2026-12-22. Do not auto-select another Zephyr disk.
ATS_USB = 'PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)'
VERSION = r'1\.00_\d{10}'
ATF = {'upgrade.fw', 'fonts.bin', 'acttest.ap', 'atttest.bin', 'att_adfu.bin',
       'config.txt', 'config.xml', 'resource.zip', 'SutPatch.bin'}
CRC_OFFSETS = {0x1000, 0x4000, 0x24000, 0x1db000, 0x1eb000, 0x200000, 0x400000, 0xa40000}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def load_uma(root):
    script = (root/'tools/flash503.py').resolve(strict=True)
    spec = importlib.util.spec_from_file_location('flash503', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def select_packages(files, uma_root):
    interactive = not files
    if interactive:
        from tkinter.filedialog import askopenfilename
        for root, title, mask in [(ROOT, '1/2 ATS3085E', '*KEEP_NOR.fw'),
                                  (uma_root, '2/2 UMA503-V7', '*APP_ONLY.zip')]:
            name = askopenfilename(title=title, initialdir=str(root/'artifacts/board_test'),
                                   filetypes=[(title, mask)])
            require(name, 'Selection cancelled. Nothing flashed.')
            files.append(Path(name))
    packages = {p.suffix.lower(): p.resolve(strict=True) for p in files}
    require(len(packages) == len(files) and packages.keys() <= {'.fw', '.zip'},
            'Supply one .fw, one .zip, or one of each')
    return packages, interactive


def manifest_hash(path):
    lines = (path.parent/'SHA256SUMS.txt').read_text(encoding='utf-8-sig').splitlines()
    matches = [row[0].lower() for row in (s.split(maxsplit=1) for s in lines)
               if len(row) == 2 and row[1].lstrip('*') in (path.name, './'+path.name)]
    require(len(matches) == 1, 'Expected a unique SHA256SUMS.txt entry for '+path.name)
    return matches[0]


def verify_atf(data):
    require(data[:8] == b'ACTTEST0' and len(data) >= 512 and data[12] == len(ATF)
            and struct.unpack_from('<I', data, 20)[0] == len(data), 'Unexpected ATS firmware format')
    for offset, block in ((8, data[12:512]), (24, data[512:])):
        require(struct.unpack_from('<I', data, offset)[0] == zlib.crc32(block), 'Bad ATF CRC')
    remaining = ATF.copy()
    end = 512
    for i in range(len(ATF)):
        raw, start, size, crc = struct.unpack_from('<12s4xII4xI', data, 32+i*32)
        name = raw.rstrip(b'\0').decode('ascii')
        require(name in remaining and start >= end and start % 512 == 0 and size > 0
                and start+size <= len(data) and zlib.crc32(data[start:start+size]) == crc,
                'Unexpected ATF member or CRC: '+name)
        remaining.remove(name)
        end = start+size


def version_for(path, digest, supplied, interactive):
    if supplied:
        require(re.fullmatch(VERSION, supplied), 'Expected --version 1.00_YYMMDDhhmm')
        return supplied
    # Associate build metadata by exact .fw contents, never by newest timestamp.
    for cfg in (ROOT/'.local').glob('t*/*/_firmware/bin_orig/fw_maker.cfg'):
        if any(f.stat().st_size == path.stat().st_size and hashlib.sha256(f.read_bytes()).hexdigest() == digest
               for f in cfg.parent.parent.glob('*.fw')):
            match = re.search('version_name: ('+VERSION+')', cfg.read_text(errors='replace'))
            if match:
                return match[1]
    if len(list(path.parent.glob('*.fw'))) == 1:
        for name in ('KEEP_NOR.log', 'VERIFY.md', 'BOARD_TEST.md'):
            source = path.with_name(name)
            if source.is_file():
                versions = set(re.findall(VERSION, source.read_text(encoding='utf-8-sig')))
                if len(versions) == 1:
                    return versions.pop()
    if interactive:
        from tkinter.simpledialog import askstring
        value = askstring('ATS3085E', '请输入目标固件的 Version Name，例如 1.00_2612271132')
        if value and re.fullmatch(VERSION, value):
            return value
    raise ValueError('No unambiguous target version. Supply --version 1.00_YYMMDDhhmm')


def verify_ats_log(data, version):
    require(ats.verify_flash_uart(data, version) == 8, 'Expected eight ATS readback CRCs')
    body = data[ats.ADFU_BANNER.search(data).end():].split(ats.WRITE_TERMINAL, 1)[0]
    offsets = {int(row[0], 16) for row in ats.DEVICE_CRC.findall(body)}
    require(offsets == CRC_OFFSETS, 'Unexpected ATS CRC partition offsets')
    operations = re.findall(rb'(erase|write) start ([\da-fA-F]+), size ([\da-fA-F]+)', body)
    require({op for op, _, _ in operations} == {b'erase', b'write'}
            and all(int(a, 16)+int(n, 16) <= 0xbe0000 for _, a, n in operations),
            'Missing ATS erase/write evidence or UDISK boundary exceeded')


def probe_ats(cfg, out, pinned, note):
    require(cfg.actions_cli.is_file(), 'Missing writable Actions CLI: '+str(cfg.actions_cli))
    devices = ats.actions_usb_devices(None)
    require(not any(d.startswith(ats.ADFU_USB_PREFIX) for d in devices), 'ADFU already present before reboot')
    if devices:
        require(ats.actions_usb_devices(cfg.usb_location), 'ATS USB at another location. Specify --usb-location')
    elif not pinned:
        # Headless firmware may only expose USB after the UART command. Never eject
        # a disk in this mode. enter_adfu requires one NEW device, then ADFU0.
        cfg.usb_location = None
        cfg.eject_udisk = False
    with (out/'probe.log').open('xb') as log, ats.open_uart(cfg) as port:
        ats.probe_uart(port, log)
    if not devices:
        note('No runtime ATS USB. The data link can only be verified at ADFU entry.')
    note(f'ATS shell OK, USB {cfg.usb_location or "auto (new ADFU only)"}: {sorted(devices)}')
    return bool(devices)


def execute(args, out, note):
    packages, interactive = select_packages(args.files, args.uma_root)
    fw, zip_path = packages.get('.fw'), packages.get('.zip')
    if fw:
        require(fw.name.upper().endswith('KEEP_NOR.FW') and 'ATS3085E' in fw.name.upper(),
                'Expected an ATS3085E KEEP_NOR release')
        digest = args.ats_sha256 or manifest_hash(fw)
        data = fw.read_bytes()
        require(hashlib.sha256(data).hexdigest() == digest.lower(), 'ATS SHA-256 mismatch')
        verify_atf(data)
        version = version_for(fw, digest.lower(), args.version, interactive)
        cfg = SimpleNamespace(firmware=fw, sha256=digest, version=version, actions_cli=args.actions_cli,
                              port=args.port, baud=2000000, usb_location=args.usb_location or ATS_USB,
                              eject_udisk=True, log_dir=out/'ATS3085E')
        note(f'ATS3085E {fw} SHA256={digest} Version={version} {cfg.port}')
    if zip_path:
        require(zip_path.stat().st_size < 32 << 20, 'Oversize ZIP')
        uma = load_uma(args.uma_root)
        key = args.uma_sha256 or uma.expected_hash(zip_path)
        app = uma.validate(zip_path.read_bytes(), key)
        note(f'UMA503 {zip_path} SHA256={key} markers={uma.boot_markers(app)}')
        target = SimpleNamespace(zip=zip_path, sha256=key, tool=args.adownload or uma.TOOL,
                                 at=args.at, log=args.log, check=True)
    if args.offline:
        note('OFFLINE PASS: packages only. No device accessed.')
        return
    if zip_path:
        (out/'UMA503').mkdir()
        uma.run(target, out/'UMA503', note)
    ats_visible = not fw or probe_ats(cfg, out, args.usb_location is not None, note)
    if args.check:
        note('CHECK PASS: package and UART checks only. No reboot, eject or download')
        return
    # Confirm the ATS link first when the running application does not expose USB.
    order = ['UMA503', 'ATS3085E'] if ats_visible else ['ATS3085E', 'UMA503']
    if interactive:
        from tkinter.messagebox import askokcancel
        require(askokcancel('确认双板烧录', f'先烧 {order[0]}，再烧 {order[1]}。\n{zip_path.name}\n{fw.name}\n'
                            f'ATS 版本 {version}\n如有指定端口的 ATS 存储盘，将先安全弹出。继续？'),
                'Cancelled before flashing')
    for board in order:
        if board == 'UMA503' and zip_path:
            note('UMA503 starting')
            target.check = False
            uma.run(target, out/'UMA503', note)
            note('UMA503 verified')
        if board == 'ATS3085E' and fw:
            note('ATS3085E starting')
            ats.flash(cfg)
            verify_ats_log((cfg.log_dir/(cfg.port+'.log')).read_bytes(), version)
            note('ATS3085E verified: 8 CRCs, version and observed UDISK boundary')
    note('FLASH PASS: all selected boards verified')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='*', type=Path, help='KEEP_NOR.fw and/or APP_ONLY.zip')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='probe selected devices without rebooting or writing')
    mode.add_argument('--offline', action='store_true', help='verify packages without opening any device')
    parser.add_argument('--version', help='ATS target Version Name when not available from release metadata')
    parser.add_argument('--ats-sha256')
    parser.add_argument('--uma-sha256')
    parser.add_argument('--usb-location', help='confirmed Windows ATS USB location path')
    parser.add_argument('--port', default='COM4', type=str.upper)
    parser.add_argument('--at', default='COM5', type=str.upper)
    parser.add_argument('--log', default='COM6', type=str.upper)
    parser.add_argument('--uma-root', type=Path, default=UMA_ROOT)
    parser.add_argument('--actions-cli', type=Path, default=ats.DEFAULT_FLASH_CLI)
    parser.add_argument('--adownload', type=Path)
    args = parser.parse_args()
    out = ROOT/'.local/bench-capture'/datetime.now().strftime('FLASH_%Y%m%d_%H%M%S_%f')
    out.mkdir(parents=True)
    with (out/'session.log').open('w', encoding='utf8') as log:
        def note(message):
            line = f'{datetime.now():%H:%M:%S} {message}'
            print(line, flush=True)
            print(line, file=log, flush=True)
        note('Logs: '+str(out))
        try:
            execute(args, out, note)
        except Exception as exc:
            note(f'STOP: {exc}')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
