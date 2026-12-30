"""Single-device Aboot SDK session. The caller owns UARTs and validates the reboot."""
import ctypes as ct
import hashlib
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import time

from uma_restore_round import board, PACKAGE, UMA, audit
from flash_boards import load_uma

DLL_SHA = '9880bf743133ecb920fea0040983bd95046708d6b86ab74af09e8fc1a98f7762'
OPTIONS = dict(baudRate=115200, usbOnly=True, usbAutoEnable=False, enableOnce=True,
               reboot=True, autoBoot=False, productionMode=False, atFallback=False, disabledGroups=[])
require = audit.require
PHASE = board.ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.29'


def group_number(group):
    require(group is not None and re.fullmatch(r'L[1-9][0-9]*', group), 'expected L followed by a positive integer')
    return int(group[1:])


def registered_group(phase, group):
    require(group_number(group) >= 196, 'live groups start at L196')
    archive = phase.resolve() / group
    require(archive.is_dir() and archive.resolve() == archive, 'registered archive path required')
    plan = archive / 'plan.txt'
    require(plan.resolve() == plan, 'group plan path mismatch')
    require(f'P4-UMA-ONECLICK {group}' in plan.read_text(encoding='utf-8-sig').splitlines(),
            f'plan.txt must contain the line P4-UMA-ONECLICK {group}')
    return archive


def round_intent(out, group, phase=PHASE):
    archive = registered_group(phase, group)
    out = out.resolve(strict=True)
    folder = out.parent
    root = archive / 'tmp'
    require(folder.parent == root and folder.name in ('R1', 'R2', 'R3', 'R4', 'R5') and
            out.name == 'uma-flash', 'SDK group and round path mismatch')
    launch = json.loads((root / 'oneclick.once.json').read_bytes())
    write = json.loads((folder / 'uma-install.once.json').read_bytes())
    require(launch['archive'] == group and launch['mode'] == 'run' and write['mode'] == 'APP_ONLY' and
            write['sha256'] == board.UMA_SHA and (folder / 'preflash.pass.json').is_file(), 'missing matching SDK intent')
    require(not (folder / 'sdk-enable.once.json').exists(), 'SDK already enabled for round')
    return folder


def verify_device(event):
    require((event.get('path'), event.get('locationInfo'), event.get('vendorId'), event.get('productId'))
            == ('COM7', board.UMA_USB, 0x2ecc, 0x3004), 'unexpected Aboot device')


def verify_package(event, app_size=264128):
    commands = event['commands']
    require([c['command'] for c in commands] == ['require']*3 + ['progress','call','call','partition','partition','flash'],
            'vendor command list differs')
    last = commands[-1]
    require((last['image'], last['partition'], last['imageSize']) == ('app.bin','app',app_size), 'APP_ONLY required')


def sdk(uma, data, live=False, package_sha=board.UMA_SHA):
    dll_path = uma.TOOL.with_name('aboot.dll')
    require(ct.sizeof(ct.c_void_p) == 8 and hashlib.sha256(dll_path.read_bytes()).hexdigest() == DLL_SHA,
            'pinned x64 Aboot library required')
    app = uma.validate(data, package_sha)
    lib = ct.CDLL(str(dll_path))
    events = queue.Queue()
    image = ct.create_string_buffer(data)
    callback_type = ct.CFUNCTYPE(None, ct.c_char_p, ct.c_void_p)

    @callback_type
    def receive(raw, context):
        events.put(raw)

    for name in ('engine_exit','engine_register_cb','download_stop'):
        getattr(lib, 'aboot_'+name).restype = None

    def send(fn, obj):
        require(fn(json.dumps(obj).encode('ascii')) == 0, 'SDK call failed: ' + fn.__name__)

    def read(timeout):
        raw = events.get(timeout=timeout)
        event = json.loads(raw)
        if event['event'] == 0:
            print(event['message'].rstrip(), flush=True)
        else:
            print(json.dumps(event, sort_keys=True), flush=True)
        return event

    require(lib.aboot_engine_init() == 0, 'engine initialization failed')
    lib.aboot_engine_register_cb(receive, None)
    send(lib.aboot_download_init, dict(address=ct.addressof(image), size=len(data)))
    deadline = time.monotonic() + 10
    while True:
        event = read(max(.01, deadline-time.monotonic()))
        if event['event'] == 1:
            verify_package(event, 264128 if package_sha == board.UMA_SHA else len(app))
            break
        require(time.monotonic() < deadline, 'package validation timeout')
    if live:
        require(uma.usb_state(board.UMA_USB) == 'ROM', 'COM7 not in download mode')
        send(lib.aboot_download_start, OPTIONS)
        enabled = False
        deadline = time.monotonic()+15
        while True:
            # After enable, wait for a terminal callback. Never stop an active write on a timer.
            event = read(None if enabled else max(.01, deadline-time.monotonic()))
            if event['event'] == 5 and not enabled:
                verify_device(event)
                require(event.get('status') == 'ONLINE' and not event.get('enabled'), 'unexpected device state')
                require(uma.usb_state(board.UMA_USB) == 'ROM', 'USB changed before enable')
                enabled = True
                send(lib.aboot_download_enable_device, dict(path='COM7'))
            if event['event'] == 6 and enabled and event.get('path') == 'COM7':
                if event.get('status') in ('FAILED','SUCCEEDED','OFFLINE'):
                    verify_device(event)
                    break
            require(enabled or time.monotonic() < deadline, 'no verified ROM device')
        # Do not stop on SUCCEEDED. The library still has a scheduled reboot to send.
        t = time.monotonic()
        while time.monotonic()-t < 12:
            try:
                read(.10)
            except queue.Empty:
                pass
            if time.monotonic()-t >= 1 and uma.usb_state(board.UMA_USB) == 'normal':
                break
        print('SDK post-result wait seconds=%.6f' % (time.monotonic()-t), flush=True)
        lib.aboot_download_stop()
        while read(10)['event'] != 3:
            pass
        require(event.get('status') == 'SUCCEEDED' and event.get('progress') == 100, 'no completed APP receipt')
    time.sleep(.25)
    lib.aboot_engine_exit()
    while not events.empty():
        read(0)


def run(uma, out, note):
    """Use the same physical preflight, markers, and recovery gates as flash503."""
    group = out.resolve(strict=True).parents[2].name
    round_intent(out, group)
    data = PACKAGE.read_bytes()
    markers = uma.boot_markers(uma.validate(data, board.UMA_SHA))
    script = str(Path(__file__).resolve())
    python = [sys.executable, '-B', '-u', script]
    with (out / 'sdk-inspect.log').open('xb') as log:
        subprocess.run(python+['inspect'], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=20)
    location = uma.preflight('COM5', 'COM6')
    require(location == board.UMA_USB, 'unexpected V7 location')
    note(f'{PACKAGE} SHA256={board.UMA_SHA}')
    image = out/'verified.zip'
    proc = None
    try:
        with uma.uart('COM6') as trace, uma.uart('COM5') as at, (out/'adownload.log').open('xb') as receipt, (out/'COM6.log').open('xb') as stream:
            require(uma.query(at,b'AT+CGMM',b'UMA503-V7'), 'wrong model')
            require(uma.query(at,b'AT$MYDOWNLOAD=?',b'$MYDOWNLOAD: (0,1)'), 'no download support')
            with image.open('xb') as f:
                f.write(data)
            trace.reset_input_buffer()
            note('Requesting download mode once, Aboot SDK delayed stop')
            at.write(b'AT$MYDOWNLOAD=1\r\n')
            at.flush()
            require(uma.wait_rom(location)=='COM7','expected commissioned COM7')
            start = time.monotonic()
            proc = subprocess.Popen(python + ['authorized', group], cwd=out, stdout=receipt, stderr=subprocess.STDOUT)
            note(f'SDK pid={proc.pid}')
            log = bytearray()
            while proc.poll() is None:
                uma.capture_uart(trace,stream,log)
                if time.monotonic()-start > 90:
                    raise TimeoutError(f'SDK pid={proc.pid} still running. No retry or reset.')
            note(f'aboot SDK rc={proc.returncode}')
            require(proc.returncode == 0, 'SDK did not exit cleanly')
            uma.check_receipt((out/'adownload.log').read_bytes(), 'COM7')
            note('SUCCEEDED: program "app" done')
            uma.confirm_boot(trace,at,stream,log,location,markers,note)
            note(f'Elapsed since SDK launch: {time.monotonic()-start:.3f}s')
            note('PASS: APP_ONLY download and reboot')
    finally:
        if proc is None or proc.poll() is not None:
            image.unlink(missing_ok=True)


def main():
    sys.path.append(str(board.ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.23/L102/tmp/pydeps'))
    uma = load_uma(UMA)
    if sys.argv[1:] == ['inspect']:
        sdk(uma, PACKAGE.read_bytes())
        return
    require(len(sys.argv) == 3 and sys.argv[1] == 'authorized', 'explicit SDK group required')
    group = sys.argv[2]
    parent = round_intent(Path.cwd(), group)
    audit.persist_once(parent / 'sdk-enable.once.json', dict(archive=group, usb=board.UMA_USB, port='COM7', time_ns=time.time_ns()))
    sdk(uma, Path('verified.zip').read_bytes(), live=True)


if __name__ == '__main__':
    main()
