"""Capture DL16 waveforms and verify the ATS3085E UART-to-ADFU handoff."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


DEFAULT_ATK_CLI = Path(r'C:\Program Files\ATK-Logic\atk-logic-cli.exe')
DEFAULT_ACTIONS_CLI = Path(r'C:\Program Files (x86)\Actions\Config Tool\1.32.01\ROMModifyCmd.exe')
DEFAULT_FLASH_CLI = Path(__file__).resolve().parents[1] / '.local/actions-config-tool/1.32.01/ROMModifyCmd.exe'
ADFU_USB_PREFIX = 'USB\\VID_10D6&PID_10D6\\'
ACTION_USB_QUERY = (
    r"Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object InstanceId -Like 'USB\VID_10D6&PID_*' | "
    "ForEach-Object { "
    "$paths = (Get-PnpDeviceProperty -InstanceId $_.InstanceId "
    "-KeyName DEVPKEY_Device_LocationPaths -ErrorAction SilentlyContinue).Data; "
    "if (!$env:ATS3085E_BENCH_USB_LOCATION -or $paths -contains $env:ATS3085E_BENCH_USB_LOCATION) { $_.InstanceId } "
    "}"
)
SHELL_HELP = re.compile(rb'\breboot\s+\[adfu\]')
ADFU_BANNER = re.compile(rb'\bVer[0-9.]+-adfu\b', re.IGNORECASE)
MASS_STORAGE_USB_PREFIX = r'USB\VID_10D6&PID_B00B'
WRITE_TERMINAL = b'finshed:a=1'
DEVICE_CRC = re.compile(
    rb'off-0x([0-9a-fA-F]+), size=0x([0-9a-fA-F]+), source data crc ([0-9a-fA-F]+)'
    rb'\s+calculate crc ([0-9a-fA-F]+)'
)


def capture(args):
    if args.config:
        settings = ['--config', str(args.config.resolve(strict=True))]
    else:
        # Short, untriggered capture on the six EPD probes seen in ATK-LogicView.
        settings = [
            '--mode', 'buffer', '--frequency', '1000000', '--time', '100',
            '--threshold', '0.9', '--trigger-position', '50',
        ]
        for channel in range(6):
            settings.extend(['--channel', f'{channel}:none'])
    command = [
        str(args.atk_cli.resolve(strict=True)), 'capture', 'run',
        '--format', 'both', '--output-dir', str(args.output.resolve()),
        '--json', *settings,
    ]
    if args.device_id:
        command.extend(['--device-id', args.device_id])

    finished = None
    with subprocess.Popen(command, stdout=subprocess.PIPE, encoding='utf-8-sig') as process:
        for line in process.stdout:
            event = json.loads(line)
            if event.get('event') == 'capture.finished':
                finished = event
            if event.get('error'):
                print(json.dumps(event, ensure_ascii=True), file=sys.stderr)
        if process.wait() != 0 or finished is None:
            raise RuntimeError('ATK CLI did not report a completed capture')

    folder = Path(finished['directory'])
    metadata = json.loads((folder / 'capture.json').read_text(encoding='utf-8-sig'))
    if metadata['status'] != 'complete' or not Path(metadata['atkdl']).is_file():
        raise RuntimeError(f'Capture output is incomplete: {folder}')
    for entry in metadata['bin']:
        if entry['validBits'] <= 0 or Path(entry['file']).stat().st_size != entry['bytes']:
            raise RuntimeError(f'Capture channel {entry["channel"]} is incomplete: {folder}')
    print(f'Saved {len(metadata["bin"])} channels: {folder}')


def send_line(port, data):
    for byte in data:
        port.write(bytes((byte,)))
        time.sleep(0.005)
    port.flush()


def read_until(port, pattern, deadline, log):
    data = b''
    while time.monotonic() < deadline:
        chunk = port.read(max(1, min(port.in_waiting, 4096)))
        log.write(chunk)
        if chunk:
            log.flush()
        data = (data + chunk)[-16384:]
        if pattern.search(data):
            return True
    return False


def actions_usb_devices(location):
    # The local Configuration Manager exposes the same present device instances
    # and location-path property even on benches without WMI query access.
    import ctypes as c
    from ctypes import wintypes as w
    cm = c.WinDLL('cfgmgr32')
    size = w.ULONG()
    flags = 0x101  # CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
    for _ in range(3):
        rc = cm.CM_Get_Device_ID_List_SizeW(c.byref(size), 'USB', flags)
        if rc:
            break
        ids = c.create_unicode_buffer(max(size.value, 1))
        rc = cm.CM_Get_Device_ID_ListW('USB', ids, len(ids), flags)
        if rc != 0x1a:  # CR_BUFFER_SMALL during enumeration
            break
    if not rc:
        devices = {s.upper() for s in ids[:].split('\0') if s.upper().startswith(r'USB\VID_10D6&PID_')}
        if not location:
            return devices
        matched = set()
        for dev in devices:
            node, typ = w.DWORD(), w.ULONG()
            buf = c.create_unicode_buffer(4096)
            size = w.ULONG(c.sizeof(buf))
            if cm.CM_Locate_DevNodeW(c.byref(node), dev, 0) or cm.CM_Get_DevNode_Registry_PropertyW(
                    node, 0x24, c.byref(typ), buf, c.byref(size), 0) or typ.value != 7:
                break
            if location.upper() in buf[:size.value // 2].upper().split('\0'):
                matched.add(dev)
        else:
            return matched
    result = subprocess.run(
        [shutil.which('pwsh.exe') or 'powershell.exe', '-NoProfile', '-NonInteractive',
         '-Command', ACTION_USB_QUERY],
        env={**os.environ, 'ATS3085E_BENCH_USB_LOCATION': location or ''},
        check=True, capture_output=True, text=True, timeout=12,
    )
    return set(result.stdout.upper().splitlines())


def programmer_devices(executable, output):
    # Config Tool 1.32.01 requires an output filename for -listdevices.
    subprocess.run(
        [str(executable), '-listdevices', str(output)],
        cwd=executable.parent, check=True, timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return output.read_text(encoding='utf-8-sig').splitlines()


def open_uart(args):
    import serial

    port = serial.Serial(baudrate=args.baud, timeout=0.1, write_timeout=2)
    port.dtr = port.rts = False
    port.port = args.port
    return port


def probe_uart(port, log):
    port.reset_input_buffer()
    send_line(port, b'\x03')
    time.sleep(0.1)
    send_line(port, b'dbg -h\r')
    if not read_until(port, SHELL_HELP, time.monotonic() + 3, log):
        raise RuntimeError(f'{port.port} did not advertise reboot [adfu]. See {log.name}')
    print(f'{port.port}: board Shell advertised reboot [adfu].', flush=True)


def eject_mass_storage(instance):
    # Ask Windows to flush and eject this USB device, honoring any open-handle veto.
    import ctypes as c
    from ctypes import wintypes as w

    cfg = c.WinDLL('cfgmgr32')
    locate = cfg.CM_Locate_DevNodeW
    locate.argtypes = [c.POINTER(w.DWORD), w.LPWSTR, w.ULONG]
    locate.restype = w.DWORD
    eject = cfg.CM_Request_Device_EjectW
    eject.argtypes = [w.DWORD, c.POINTER(c.c_int), w.LPWSTR, w.ULONG, w.ULONG]
    eject.restype = w.DWORD
    node = w.DWORD()
    result = locate(c.byref(node), instance, 0)
    if result:
        raise RuntimeError(f'Could not locate the USB storage device: {result:#x}')
    veto = c.c_int()
    name = c.create_unicode_buffer(512)
    result = eject(node, c.byref(veto), name, len(name), 0)
    if result:
        raise RuntimeError(f'Windows declined USB storage eject: {result:#x}, veto={veto.value} {name.value}')
    print(f'Ejected USB storage at the specified board port: {instance}', flush=True)


def enter_adfu(args, port, log):
    before = actions_usb_devices(args.usb_location)
    if any(device.startswith(ADFU_USB_PREFIX) for device in before):
        raise RuntimeError('An Actions ADFU USB device is already present at the specified port')
    mounted = [device for device in before if device.startswith(MASS_STORAGE_USB_PREFIX)]
    if mounted:
        if not args.usb_location or len(mounted) != 1 or not args.eject_udisk:
            raise RuntimeError('Actions USB mass storage is present at the specified port. Safely eject it first.')
        eject_mass_storage(mounted[0])
        before = actions_usb_devices(args.usb_location)
        deadline = time.monotonic() + 5
        while mounted[0] in before and time.monotonic() < deadline:
            time.sleep(.15)
            before = actions_usb_devices(args.usb_location)
        if any(device.startswith(MASS_STORAGE_USB_PREFIX) for device in before):
            raise RuntimeError('Actions USB mass storage is still present after safe eject')

    send_line(port, b'dbg reboot adfu\r')
    if read_until(port, ADFU_BANNER, time.monotonic() + 2, log):
        print('ADFU boot banner received.', flush=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        added = actions_usb_devices(args.usb_location) - before
        matches = sorted(device for device in added if device.startswith(ADFU_USB_PREFIX))
        if len(matches) == 1:
            print(f'New Actions ADFU USB device: {matches[0]}', flush=True)
            return
        if len(matches) > 1:
            raise RuntimeError('Multiple new Actions ADFU devices appeared')
        time.sleep(0.25)
    raise RuntimeError(f'Sent reboot once, but no new ADFU USB device appeared. See {log.name}')


def verify_flash_uart(data, version):
    banner = ADFU_BANNER.search(data)
    end = data.find(WRITE_TERMINAL, banner.end()) if banner else -1
    expected = rb'Version Name:\s*' + re.escape(version.encode('ascii')) + rb'\s'
    if end == -1 or not re.search(expected, data[end:]):
        raise RuntimeError('The UART log does not show ADFU completion followed by the expected firmware boot')
    crcs = DEVICE_CRC.findall(data[banner.end():end])
    if not crcs or any(source.lower() != readback.lower() for _, _, source, readback in crcs):
        raise RuntimeError('The UART log has missing or mismatched device CRCs')
    return len(crcs)


def download(args, port, log, executable, firmware, folder):
    devices = programmer_devices(executable, folder / 'actions-devices.txt')
    if [device for device in devices if device.upper().startswith('ADFU')] != ['ADFU0']:
        raise RuntimeError(f'Expected exactly one Actions ADFU device, found {devices}')
    product_log = executable.parent / 'product.log'
    offset = product_log.stat().st_size if product_log.exists() else 0
    expected = re.compile(rb'Version Name:\s*' + re.escape(args.version.encode('ascii')) + rb'\s')
    console_path = folder / 'actions-console.log'
    print(f'Actions Config Tool detected ADFU0. Downloading {firmware.name}.', flush=True)
    with console_path.open('xb') as console:
        process = subprocess.Popen(
            [str(executable), '-download', str(firmware), 'ADFU0'],
            cwd=executable.parent, stdout=console, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    deadline = time.monotonic() + 180
    tail = b''
    flashed = False
    version_seen = False
    boot_time = None
    while time.monotonic() < deadline:
        chunk = port.read(max(1, min(port.in_waiting, 16384)))
        if chunk:
            log.write(chunk)
            log.flush()
            tail = (tail + chunk)[-32768:]
            if not flashed and WRITE_TERMINAL in tail:
                flashed = True
                print(f'{port.port} received the ADFU write terminal.', flush=True)
            if not version_seen and expected.search(tail):
                version_seen = True
                boot_time = time.monotonic()
                print(f'{port.port} booted version {args.version}.', flush=True)
        code = process.poll()
        if code is not None and version_seen and time.monotonic() - boot_time >= 10:
            break
        if code not in (None, 0):
            break

    if product_log.exists():
        with product_log.open('rb') as raw:
            if product_log.stat().st_size >= offset:
                raw.seek(offset)
            evidence = raw.read()
        (folder / 'actions-product.log').write_bytes(evidence)
    if process.poll() is None:
        raise RuntimeError(f'Actions PID {process.pid} is still running. Inspect the logs before retrying.')
    if process.returncode or not flashed or not version_seen:
        raise RuntimeError(f'Actions exit={process.returncode}, write terminal={flashed}, expected boot={version_seen}')
    crc_count = verify_flash_uart(Path(log.name).read_bytes(), args.version)
    print(f'{port.port} verified {crc_count} device CRC pairs.', flush=True)


def flash(args):
    firmware = args.firmware.resolve(strict=True)
    executable = args.actions_cli.resolve(strict=True)
    digest = hashlib.sha256()
    with firmware.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    if firmware.suffix.lower() != '.fw' or digest.hexdigest() != args.sha256.lower():
        raise RuntimeError('The firmware file or SHA-256 does not match')
    folder = args.log_dir.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    (folder / 'firmware.sha256').write_text(f'{digest.hexdigest()}  {firmware.name}\n', encoding='utf-8')
    with (folder / f'{args.port}.log').open('xb') as log, open_uart(args) as port:
        probe_uart(port, log)
        enter_adfu(args, port, log)
        download(args, port, log, executable, firmware, folder)
    print(f'Flash and startup verified. Logs: {folder}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    logic = commands.add_parser('capture', help='Capture and save ATKDL, BIN and JSON')
    logic.add_argument('--atk-cli', type=Path, default=DEFAULT_ATK_CLI)
    logic.add_argument('--device-id', help='Device ID, required when several analyzers are present')
    logic.add_argument('--config', type=Path, help='Vendor capture JSON. Omit for a short smoke capture.')
    logic.add_argument('--output', type=Path, default=Path('.local/bench-capture'))
    programmer = commands.add_parser('actions-devices', help='List devices detected by Actions Config Tool')
    programmer.add_argument('--actions-cli', type=Path, default=DEFAULT_ACTIONS_CLI)
    writer = commands.add_parser('flash', help='Enter ADFU, download one checked package, and verify startup')
    writer.add_argument('--actions-cli', type=Path, default=DEFAULT_FLASH_CLI,
                        help='Config Tool CLI in a writable tool directory')
    writer.add_argument('--firmware', type=Path, required=True)
    writer.add_argument('--sha256', required=True)
    writer.add_argument('--version', required=True, help='Expected application Version Name')
    writer.add_argument('--port', required=True, help='Confirmed ATS3085E UART0 port')
    writer.add_argument('--baud', type=int, default=2000000)
    writer.add_argument('--usb-location', required=True, help='Windows location path of the board USB port')
    writer.add_argument('--eject-udisk', action='store_true', help='Safely eject storage at that USB port before reboot')
    writer.add_argument('--log-dir', type=Path, required=True, help='New directory for this run')
    for action, description in (
        ('probe', 'Check whether the board Shell advertises ADFU'),
        ('adfu', 'Reboot the specified board into ADFU and check USB enumeration'),
    ):
        uart = commands.add_parser(action, help=description)
        uart.add_argument('--port', required=True, help='Confirmed ATS3085E UART0 port')
        uart.add_argument('--baud', type=int, default=2000000)
        uart.add_argument('--log', type=Path, required=True, help='New path for the UART receive log')
        if action == 'adfu':
            uart.add_argument('--usb-location', required=True, help='Windows location path of the board USB port')
            uart.add_argument('--eject-udisk', action='store_true', help='Safely eject storage at that USB port before reboot')
    args = parser.parse_args()
    try:
        if args.action == 'capture':
            capture(args)
        elif args.action == 'actions-devices' and os.name == 'nt':
            with tempfile.TemporaryDirectory(prefix='actions-devices-') as folder:
                devices = programmer_devices(args.actions_cli.resolve(strict=True), Path(folder) / 'devices.txt')
            print('\n'.join(devices) or 'Actions Config Tool reported no devices.')
        elif args.action == 'flash' and os.name == 'nt':
            flash(args)
        elif os.name == 'nt':
            args.log.parent.mkdir(parents=True, exist_ok=True)
            with args.log.open('xb') as log, open_uart(args) as port:
                probe_uart(port, log)
                if args.action == 'adfu':
                    enter_adfu(args, port, log)
        else:
            raise RuntimeError('The Actions programmer and UART commands require Windows')
    except (OSError, ValueError, KeyError, RuntimeError, ImportError, subprocess.SubprocessError) as error:
        print(f'Stopped: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
