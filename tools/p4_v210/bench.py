"""One installed L26 pair only. No download operations; --offline is the default."""
import argparse
import contextlib
import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
import time

import capture
from analyze import ANSI, FATAL, OLD, M, identity

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/'tools/flash_boards.py').is_file())
sys.path.insert(0, str(ROOT/'tools'))
import flash_boards as board

OUT = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.10'
TRACE = ROOT/'.local/bench-capture/FLASH_20261227_224536_454375'
DEST = OUT/'logs/L26_01'
A = 'P4_V2_0_V2.0.10_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw'
U = 'P4_V2_0_V2.0.10_DIAG_UMA503_SPI_APP_ONLY.zip'
PORTS = dict(A=('COM4', 2000000), U=('COM6', 115200))
USB = 'PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)'
LOCATION = 'Port_#0013.Hub_#0001'
START = b'app p4spibench all\r'
STATUS = b'app p4spibench status\r'
IDLE = b'L26 active=0 run=0 case=0 pass=0 rc=0 fatal=0'
PIN = {
    OUT/A: 'a28d89823ea83dab647ec46427e7e921f6c204e80c061d8aeeb74a43eefbd112',
    OUT/U: 'c6dfa986df0bdcd9f50bddff7505d62376fde9f4c820a12fd9a7433916eed067',
    OUT/'manifest.json': 'c52f3a2dd0cf75b9115faeaa72f2f8f91b8a49122d934556a84398add1ab42b6',
    OUT/'SHA256SUMS.txt': '1ca002e6be9b8363ba5f796d33e88caa5a4f8ffbf552606b071d217375ff764c',
    TRACE/'session.log': 'b9fa214228403b2aa16411391c0c1c42ad1c1887269d0d6ece37564ba741b386',
    TRACE/'ATS3085E/COM4.log': '2d064791b5b7df2c5f68d212d834530dcea1a50bdc891498ef1d758d8a0f3284',
    TRACE/'UMA503/COM6.log': '858608ce2c0f26c03f1e0cca617ed92820a1126836c053ba144f5a0d2b9b5a60',
    TRACE/'UMA503/adownload.log': '252c6b9901972f65583d964bfe806463f1f8c0bb1bda39f75e7b2c8c289c7ef5',
}


def need(ok, label):
    if not ok:
        raise RuntimeError(label)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def offline(mod):
    for p, h in PIN.items():
        need(digest(p.read_bytes()) == h, 'hash '+p.name)
    need((HERE/'manifest.json').read_bytes() == (OUT/'manifest.json').read_bytes(), 'manifest')
    need((M['pair'], M['A'], M['U'], len(M['cases'])) ==
         ('0d4d638b', '5e63ac246c15', '8a45179a484e', 42), 'pair')
    for p in (OUT/A, OUT/U, OUT/'manifest.json'):
        need(board.manifest_hash(p) == PIN[p], 'initial inventory')
    session = (TRACE/'session.log').read_text('utf8')
    need(session.rstrip().endswith('FLASH PASS: all selected boards verified') and
         all(p.name+' SHA256='+PIN[p] in session for p in (OUT/A, OUT/U)) and
         'Version=1.00_2612272204 COM4' in session and 'ASR ROM COM7 at '+LOCATION in session, 'receipt')
    a = (TRACE/'ATS3085E/COM4.log').read_bytes()
    u = (TRACE/'UMA503/COM6.log').read_bytes()
    board.verify_atf((OUT/A).read_bytes())
    board.verify_ats_log(a, '1.00_2612272204')
    mod.check_receipt((TRACE/'UMA503/adownload.log').read_bytes(), 'COM7')
    app = mod.validate((OUT/U).read_bytes(), PIN[OUT/U])
    need(app == (ROOT/'.local/t210/u1/tmp/image/app.bin').read_bytes(), 'UMA app.bin')
    fw, = (ROOT/'.local/t210/a1/_firmware').glob('*.fw')
    need(digest(fw.read_bytes()) == PIN[OUT/A], 'ATS staging')
    for s, data, img in [('A', a, (ROOT/'.local/t210/a1/zephyr/zephyr.bin').read_bytes()), ('U', u, app)]:
        boot = ('P4V210 BOOT '+s+' '+identity(s)+' !').encode()
        need(data.count(boot) == 1 and boot in img and boot.replace(b'BOOT', b'READY') in img, 'build '+s)
        tail = data[data.index(boot):]
        need(not OLD.search(tail) and not FATAL.search(tail) and b'p4spibench all' not in tail and
             not re.search(rb'P4V210 (?!BOOT |RESOURCE |READY )', tail), 'previous job')
    need(b'P4V210 RESOURCE U heap=876704 low=876704 rx=30 tx=29 tasks=1 !' in u, 'resource')
    print('PASS offline: pinned packages, manifests, builds, flash receipts, no BEGIN in receipts', flush=True)


def storage():
    all_usb = board.ats.actions_usb_devices(None)
    need(board.ATS_USB == USB and len(all_usb) <= 1 and all_usb == board.ats.actions_usb_devices(USB)
         and all(x.startswith(board.ats.MASS_STORAGE_USB_PREFIX+'\\') for x in all_usb), 'ATS USB position')
    return all_usb


def preflight(mod):
    inventory = {}
    for row in (OUT/'DELIVERY.sha256').read_text('utf8').splitlines():
        h, name = row.split('  ', 1)
        path = (OUT/name).resolve()
        need(OUT in path.parents and name not in inventory and digest(path.read_bytes()) == h,
             'delivery inventory')
        inventory[name] = h
    for name in ['bench.py', 'capture.py', 'analyze.py', 'manifest.json', 'L26.cmd']:
        need(inventory.get(name) == digest((HERE/name).read_bytes()), 'capture tools')
    print('PASS delivery inventory', flush=True)
    need(not DEST.exists() and not list((OUT/'logs').rglob('*COM*.log')), 'existing evidence')
    need(max(TRACE.parent.glob('FLASH_*')) == TRACE, 'newer flash session')
    print('Checking idle and original V7 adapter', flush=True)
    need(mod.preflight('COM5', 'COM6') == LOCATION, 'V7 location')
    tasks = subprocess.check_output(['tasklist.exe', '/FO', 'CSV', '/NH'])
    need(not re.search(rb'(?im)^"(?:ROMModifyCmd|AbootDownload|adownload|aboot)\.exe"', tasks), 'programmer busy')
    ports = {p.device: p for p in mod.list_ports.comports()}
    for name in ('COM4', 'COM5', 'COM6'):
        p = ports[name]
        expected = ('9f4eedb6f1d8391b13681ce16a494fef7b5f9ea20e830e1013d2d1d5e17457a6' if name == 'COM4'
                    else '4698818b5024cc0f9809f605dfd0495541173a0823beb70a9166127671dde964')
        need((p.vid, p.pid) == ((0x403, 0x6001) if name == 'COM4' else (0x1a86, 0x55d2))
             and p.serial_number and digest(p.serial_number.encode()) == expected, 'adapter '+name)
    print('Checking fixed ATS USB position', flush=True)
    storage()
    print('PASS idle, adapter pairing, V7 and ATS locations', flush=True)


class Gate:
    def __init__(self, mod, at, folder):
        self.mod, self.at, self.folder = mod, at, folder
        self.offset = None
        self.sent = self.ejected = False
        self.scan = 0

    def note(self, event):
        with (self.folder/'control.log').open('a', encoding='utf8') as log:
            print(time.monotonic_ns(), event, file=log)
        print(event, flush=True)

    def failure(self, reason):
        self.note('STOP '+reason)

    def eject(self, nodes):
        if nodes:
            need(nodes == storage(), 'USB changed')
            with contextlib.redirect_stdout(io.StringIO()):
                board.ats.eject_mass_storage(next(iter(nodes)))
            self.note('ATS storage safe eject requested')
            need(not storage(), 'eject not confirmed')

    def prepare(self, handles):
        # The pre-reset streams remain separate. Never splice flash-receipt bytes.
        self.note('COM4 + COM6 recording, COM6 receive only')
        pre = {s: bytearray() for s in 'AU'}
        with contextlib.ExitStack() as stack:
            files = {s: stack.enter_context((self.folder/('pre_'+s+'.log')).open('xb', buffering=0)) for s in 'AU'}

            def drain(seconds, status=False):
                until = time.monotonic()+seconds
                while time.monotonic() < until:
                    for s, p in handles.items():
                        chunk = p.read(max(1, min(65536, p.in_waiting)))
                        if chunk:
                            files[s].write(chunk)
                            pre[s].extend(chunk)
                            data = ANSI.sub(b'', pre[s])
                            need(not OLD.search(data) and not FATAL.search(data) and
                                 not re.search(rb'P4V210 (?!READY )|p4spibench all', data)
                                 and capture.safe_to_pack(pre), 'unexpected prior activity')
                            if b'P4V210 READY ' in data and b'!' in data.split(b'P4V210 READY ')[-1]:
                                need(s == 'A' and ('P4V210 READY A '+identity('A')+' !').encode() in data,
                                     'prior identity')
                    if status and IDLE in ANSI.sub(b'', pre['A'][offset:]).splitlines():
                        return
                    time.sleep(.01)
                need(not status, 'missing idle status')

            drain(.4)
            need(self.mod.query(self.at, b'AT+CGMM', b'UMA503-V7'), 'V7 model')
            self.note('CGMM exact UMA503-V7')
            self.eject(storage())
            drain(1)
            offset = len(pre['A'])
            board.ats.send_line(handles['A'], STATUS)
            drain(12, True)
            need(ANSI.sub(b'', pre['A']).count(b'L26 active=') == 1, 'ambiguous status')
            self.note('prior ATS status idle, run=0, pass=0')
            need(not storage() and self.mod.single_location() == LOCATION, 'location changed')
            drain(.2)
        self.note('one normal ATS reboot, fresh evidence starts')
        board.ats.send_line(handles['A'], b'dbg reboot\r')
        self.note('one V7 reset')
        cmd = b'AT+CFUN=1,1\r\n'
        need(self.at.write(cmd) == len(cmd), 'V7 short write')
        self.at.flush()

    def poll(self, boot, ready):
        if 'A' in boot and 'A' not in ready and not self.ejected and time.monotonic() >= self.scan:
            nodes = storage()
            if nodes:
                self.eject(nodes)
                self.ejected = True
            self.scan = time.monotonic()+2

    def allow(self, handles, raw):
        if self.offset is None:
            need(not storage() and self.mod.single_location() == LOCATION, 'final location')
            self.offset = len(raw['A'])
            self.deadline = time.monotonic()+8
            self.send(handles['A'], STATUS)
            return False
        need(time.monotonic() < self.deadline, 'fresh status timeout')
        buf = ANSI.sub(b'', raw['A'][self.offset:])
        if IDLE not in buf.splitlines():
            return False
        need(buf.count(b'L26 active=') == 1, 'ambiguous fresh status')
        if any(p.in_waiting for p in handles.values()):
            return False
        need(b'SPI DMA READY L26 SSP2 RX30 TX29' in raw['U'] and b'SPI BOOT SYNC V2 ready L26' in raw['U'],
             'V7 markers')
        self.note('fresh dual BOOT READY + idle confirmed')
        return True

    def send(self, port, line):
        need(line in (START, STATUS, b'app p4spibench stop\r'), 'command')
        if line == START:
            need(not self.sent and self.offset is not None, 'repeat')
            self.sent = True
            with (self.folder/'start.reserved').open('x') as f:
                print(time.monotonic_ns(), file=f)
            self.note('single all reserved')
        board.ats.send_line(port, line)
        self.note('COM4 sent '+line.split()[-1].decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    for action in ('offline', 'check', 'run'):
        group.add_argument('--'+action, action='store_true')
    args = parser.parse_args()
    mod = board.load_uma(board.UMA_ROOT)
    offline(mod)
    if not (args.check or args.run):
        return 0
    preflight(mod)
    with mod.uart('COM5') as at:
        if args.check:
            with capture.openport(*PORTS['A']), capture.openport(*PORTS['U']):
                need(mod.query(at, b'AT+CGMM', b'UMA503-V7'), 'V7 model')
            print('PASS ports + CGMM, no eject/reset/start')
            return 0
        DEST.mkdir(exist_ok=False)
        verdict = capture.capture(DEST, PORTS, key=lambda: '', gate=Gate(mod, at, DEST))
        return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('STOP', type(exc).__name__, '请核对预检或最后一条控制记录，勿重试发令。')
        sys.exit(2)
