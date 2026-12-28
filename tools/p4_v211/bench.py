"""L27. Offline by default. --audit-recovery reads files only. --recover never installs."""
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
import packages
import recovery
from recovery import LOCATION, IDLE
from analyze import ANSI, FATAL, OLD, M, identity, records

HERE = Path(__file__).resolve().parent
ROOT = next((p for p in HERE.parents if (p/'tools/flash_boards.py').is_file()),HERE)
sys.path.insert(0, str(ROOT/'tools'))
board=None

OUT = HERE if (HERE/'SHA256SUMS.txt').is_file() else ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.11'
DEST = OUT/'logs/L27_01'
A = 'P4_V2_0_V2.0.11_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw'
U = 'P4_V2_0_V2.0.11_DIAG_UMA503_SPI_APP_ONLY.zip'
PORTS = dict(A=('COM4', 2000000), U=('COM6', 115200))
USB = 'PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)'
START = b'app p4pipebench all\r'
STATUS = b'app p4pipebench status\r'
VERSION='1.00_2612272319'
PIN={
    A:'6ca84b0c8cfe009545f9623cd260ce9f3f39c280f7b42eac011c6cde3f52ff08',
    U:'2539e24bc121585aea484d5599e44c3031fa0a23bc88c189ae40fedacc6f6def',
    'manifest.json':'4f4f9d82d1f86aa4ce6f63c3d845df8f4f0556078013187e63f553c37889b59e',
}

def need(ok, label):
    if not ok:
        raise RuntimeError(label)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def offline():
    inventory={}
    for line in (OUT/'SHA256SUMS.txt').read_text('utf8').splitlines():
        h, name = line.split('  ',1)
        path=(OUT/name).resolve()
        need(OUT in path.parents and name not in inventory and digest(path.read_bytes())==h,'inventory '+name)
        inventory[name]=h
    require_files={'evidence/launch.sha256','BOARD_TEST.md','BUILD.md','VERIFY.md','memory.csv'}
    need(require_files<=set(inventory),'incomplete inventory')
    need(inventory['evidence/launch.sha256']=='e2239334a9aabef9311915a556a822723d0a432e49a54bedc92e15b846159157'
         and inventory.get('recovery.sha256')==recovery.INDEX,'launcher or recovery index')
    for name,h in PIN.items():
        need(inventory.get(name)==h,'pinned '+name)
    for name in ['bench.py','capture.py','analyze.py','manifest.json','packages.py','L27.cmd',
                 'recovery.py','recovery.sha256']:
        need(inventory.get(name)==digest((HERE/name).read_bytes()),'capture tool '+name)
    need(len(M['cases'])==20 and M['pair']=='ee98dc66','plan')
    packages.verify_atf((OUT/A).read_bytes())
    app=packages.validate((OUT/U).read_bytes(),PIN[U])
    need(('P4V211 BOOT U '+identity('U')+' !').encode() in app and
         digest(app)=='05e28086d3e6eb57c9871ef9edae21f7a92d2ffb7330e9a2214ecd8bd451178e','V7 payload')
    for side,name in [('A','ATS/zephyr.bin'),('U','UMA/app.bin')]:
        data=(OUT/'evidence'/name).read_bytes()
        need(('P4V211 BOOT '+side+' '+identity(side)+' !').encode() in data and
             ('P4V211 READY '+side+' '+identity(side)+' !').encode() in data,'linked '+side)
        if side=='U':need(data==app,'V7 packaged app')
    print('PASS offline L27 inventory and pinned pair',flush=True)

def receipt(mod,trace):
    session=(trace/'session.log').read_text('utf8')
    need(session.rstrip().endswith('FLASH PASS: all selected boards verified') and
         all(name+' SHA256='+PIN[name] in session for name in (A,U)) and
         'Version='+VERSION+' COM4' in session,'receipt')
    rom,=re.findall(r'ASR ROM (COM[0-9]+) at '+re.escape(LOCATION),session)
    if mod is None:
        need(rom=='COM7' and 'PASS: APP_ONLY download and reboot' in session,'original COM7')
        recovery.readback(trace, VERSION)
    else:
        board.verify_ats_log((trace/'ATS3085E/COM4.log').read_bytes(),VERSION)
        mod.check_receipt((trace/'UMA503/adownload.log').read_bytes(),rom)
    for side,path in [('A','ATS3085E/COM4.log'),('U','UMA503/COM6.log')]:
        data=(trace/path).read_bytes()
        boot=('P4V211 BOOT '+side+' '+identity(side)+' !').encode()
        need(data.count(boot)==1,'flash BOOT '+side)
        tail=data[data.index(boot):]
        need(not OLD.search(tail) and not FATAL.search(tail) and b'p4pipebench all' not in tail and
             not re.search(rb'P4V211 (?!BOOT |RESOURCE |READY )', tail),'previous job')
    print('PASS flash receipts, 8 CRCs, V7 app only, paired boot',trace,flush=True)

def flash(mode):
    command=[sys.executable,'-B',str(ROOT/'tools/flash_boards.py'),str(OUT/A),str(OUT/U),
             '--ats-sha256',PIN[A],'--uma-sha256',PIN[U],'--version',VERSION]
    subprocess.run(command+([mode] if mode else []),check=True,cwd=ROOT)

def storage():
    all_usb = board.ats.actions_usb_devices(None)
    need(board.ATS_USB == USB and len(all_usb) <= 1 and all_usb == board.ats.actions_usb_devices(USB)
         and all(x.startswith(board.ats.MASS_STORAGE_USB_PREFIX+'\\') for x in all_usb), 'ATS USB position')
    return all_usb


def preflight(mod):
    adapters(mod)
    print('Checking idle and original V7 adapter', flush=True)
    need(mod.preflight('COM5', 'COM6') == LOCATION, 'V7 location')
    tasks = subprocess.check_output(['tasklist.exe', '/FO', 'CSV', '/NH'])
    need(not re.search(rb'(?im)^"(?:ROMModifyCmd|AbootDownload|adownload|aboot)\.exe"', tasks), 'programmer busy')
    storage()

def adapters(mod):
    listed = list(mod.list_ports.comports())
    ports = {p.device: p for p in listed}
    for name in ('COM4', 'COM5', 'COM6'):
        need(sum(p.device==name for p in listed)==1,'adapter count '+name)
        p = ports[name]
        expected = ('9f4eedb6f1d8391b13681ce16a494fef7b5f9ea20e830e1013d2d1d5e17457a6' if name == 'COM4'
                    else '4698818b5024cc0f9809f605dfd0495541173a0823beb70a9166127671dde964')
        need((p.vid, p.pid) == ((0x403, 0x6001) if name == 'COM4' else (0x1a86, 0x55d2))
             and p.serial_number and digest(p.serial_number.encode()) == expected, 'adapter '+name)
    need('SERIAL-B' in ports['COM5'].description and 'SERIAL-A' in ports['COM6'].description,
         'adapter channel')



class Gate:
    def __init__(self, mod, at, folder, guard=None):
        self.mod, self.at, self.folder = mod, at, folder
        self.guard = guard
        self.offset = None
        self.sent = self.ejected = self.authorized = False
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

            def drain(seconds, status=False, quiet=False):
                earliest = time.monotonic()+.2
                until = time.monotonic()+seconds
                while time.monotonic() < until:
                    for s, p in handles.items():
                        chunk = p.read(max(1, min(65536, p.in_waiting)))
                        if chunk:
                            files[s].write(chunk)
                            pre[s].extend(chunk)
                            data = ANSI.sub(b'', pre[s])
                            need(not OLD.search(data) and not FATAL.search(data) and
                                 not re.search(rb'P4V211 (?!READY )|p4pipebench all', data)
                                 and capture.safe_to_pack(pre), 'unexpected prior activity')
                            if b'P4V211 READY ' in data and b'!' in data.split(b'P4V211 READY ')[-1]:
                                need(s == 'A' and ('P4V211 READY A '+identity('A')+' !').encode() in data,
                                     'prior identity')
                    if status and IDLE in ANSI.sub(b'', pre['A'][offset:]).splitlines():
                        return
                    if quiet and time.monotonic()>=earliest and not any(p.in_waiting for p in handles.values()):
                        return
                    time.sleep(.01)
                need(not status and not quiet, 'missing idle status')

            drain(.4)
            need(self.mod.query(self.at, b'AT+CGMM', b'UMA503-V7'), 'V7 model')
            self.note('CGMM exact UMA503-V7')
            self.eject(storage())
            drain(1)
            offset = len(pre['A'])
            board.ats.send_line(handles['A'], STATUS)
            drain(12, True)
            need(not storage() and self.mod.single_location() == LOCATION, 'location changed')
            drain(2,quiet=True)
            prior=ANSI.sub(b'', pre['A'])
            need(prior.count(b'L27 active=') == 1 and IDLE in prior.splitlines()
                 and not any(p.in_waiting for p in handles.values()), 'ambiguous status')
            for s in 'AU':
                tags=[(tag,' '.join(fields)) for tag,fields,_ in records(pre[s],s)]
                need(not tags or (s=='A' and tags==[('READY',identity('A'))]),'prior identity')
            self.note('prior ATS status idle, run=0, pass=0')
        adapters(self.mod)
        self.original=self.mod.usb(self.mod.NORMAL)
        need(list(self.original.values())==[LOCATION] and not self.mod.usb(self.mod.ROM),'reset identity')
        self.note('one ordinary V7 reset, fresh evidence starts')
        self.rebooted=self.stable=False
        self.since=self.last_sample=self.phase=None
        self.samples=0
        self.handles=handles
        self.deadline=time.monotonic()+25
        cmd=b'AT+CFUN=1,1\r\n'
        need(self.at.write(cmd)==len(cmd),'V7 short write')
        self.at.flush()

    def usb_state(self):
        live=self.mod.usb(self.mod.NORMAL)
        rom=self.mod.usb(self.mod.ROM)
        need(not live or live==self.original, 'wrong V7 normal identity or location')
        need(not rom or list(rom.values())==[LOCATION], 'wrong V7 ROM location or count')
        need(not (live and rom), 'ambiguous V7 USB')
        return 'normal' if live else 'same-port ROM' if rom else 'absent'

    def poll(self,boot,ready):
        now=time.monotonic()
        if now<self.scan:return
        self.scan=now+.15
        state=self.usb_state()
        now=time.monotonic()
        if state!=self.phase:
            self.note('V7 enum '+state)
            self.phase=state
        if not self.rebooted:
            need(now<self.deadline and 'A' not in boot,'no confirmed disconnect')
            if state!='normal':
                self.note('V7 USB disconnected in reset, one ordinary ATS reboot')
                board.ats.send_line(self.handles['A'],b'dbg reboot\r')
                self.rebooted=True
                self.reboot_time=time.monotonic()
            return
        if state!='normal':
            self.since=None
            need(not self.stable,'V7 lost after stabilization')
            return
        if not self.stable:
            if self.since is None or now-self.last_sample>1:
                self.since=now
                self.samples=0
            self.last_sample=now
            self.samples+=1
            if now-self.since>=3 and self.samples>=10 and now-self.reboot_time>=16:
                adapters(self.mod)
                need(self.usb_state()=='normal' and self.mod.single_location()==LOCATION,'final USB changed')
                self.stable=True
                self.note('V7 original samples=%d stable_ms=%d after_reboot_ms=%d' %
                          (self.samples,int((now-self.since)*1000),int((now-self.reboot_time)*1000)))
                self.note('original V7 USB stable and adapters matched')
        if self.stable and 'A' in boot and not self.ejected:
            nodes=storage()
            if nodes:
                self.eject(nodes)
                self.ejected=True
            self.scan=time.monotonic()+1

    def allow(self,handles,raw):
        if not self.stable or not self.ejected:return False
        if self.offset is None:
            if self.guard:self.guard()
            need(self.usb_state()=='normal' and
                 self.mod.query(self.at,b'AT+CGMM',b'UMA503-V7'),'fresh V7 model')
            adapters(self.mod)
            need(not storage() and self.mod.single_location() == LOCATION, 'final location')
            need(b'L27 active=' not in ANSI.sub(b'',raw['A']),'unsolicited status')
            self.offset = len(raw['A'])
            self.deadline = time.monotonic()+8
            self.send(handles['A'], STATUS)
            return False
        need(time.monotonic() < self.deadline, 'fresh status timeout')
        buf = ANSI.sub(b'', raw['A'][self.offset:])
        if IDLE not in buf.splitlines():
            return False
        need(ANSI.sub(b'',raw['A']).count(b'L27 active=') == 1, 'ambiguous fresh status')
        if any(p.in_waiting for p in handles.values()):
            return False
        need(raw['U'].count(b'SPI DMA READY L27 SSP2 RX30 TX29')==1 and
             raw['U'].count(b'SPI BOOT SYNC V2 ready L27')==1,
             'V7 markers')
        for s in 'AU':
            tags=[tag for tag,_,_ in records(raw[s],s)]
            need(tags==(['BOOT','READY'] if s=='A' else ['BOOT','RESOURCE','READY']) and
                 not re.search(rb'p4pipebench\s+(?:all|stop)|SPI11 DMA open',ANSI.sub(b'',raw[s])),
                 'unexpected prior activity')
        need(not self.mod.usb(self.mod.ROM) and self.mod.usb(self.mod.NORMAL)==self.original
             and self.mod.single_location()==LOCATION,'final USB changed')
        if not getattr(self,'checked_storage',False):
            need(not storage(),'storage returned before start')
            adapters(self.mod)
            if self.guard:self.guard()
            self.checked_storage=True
            self.deadline=time.monotonic()+8
            return False
        need(self.usb_state()=='normal' and time.monotonic()<self.deadline,'final USB changed')
        if any(p.in_waiting for p in handles.values()):return False
        self.authorized=True
        self.note('fresh dual BOOT READY + idle confirmed')
        return True

    def send(self, port, line):
        need(line in (START, STATUS, b'app p4pipebench stop\r'), 'command')
        if line == START:
            need(self.authorized and not self.sent and self.offset is not None, 'repeat')
            self.sent = True
            with (self.folder/'start.reserved').open('x') as f:
                print(time.monotonic_ns(), file=f)
            self.note('single all reserved')
        board.ats.send_line(port, line)
        self.note('COM4 sent '+line.split()[-1].decode())


def main():
    global board
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    group=parser.add_mutually_exclusive_group()
    for action in ('offline','audit-recovery','recover','check','install-run','run'):
        group.add_argument('--'+action,action='store_true')
    args=parser.parse_args()
    offline()
    if not (args.check or args.install_run or args.run or args.audit_recovery or args.recover):return 0
    for row in (OUT/'evidence/launch.sha256').read_text('utf8').splitlines():
        h,name=row.split('  ',1)
        need(digest(Path(name).read_bytes())==h,'launcher changed')
    dest=DEST
    guard=None
    if args.audit_recovery or args.recover:
        trace=recovery.verify(ROOT,OUT)
        receipt(None,trace)
        if args.audit_recovery:
            print('PASS L27_01 interrupted before reservation, recovery unused',flush=True)
            return 0
    else:
        need(not DEST.exists() and not list((OUT/'logs').rglob('*COM*.log'))
             and not (OUT/'logs'/recovery.LOCK).exists(),'existing evidence')
    import flash_boards as board
    mod=board.load_uma(board.UMA_ROOT)
    board.verify_atf((OUT/A).read_bytes())
    app=mod.validate((OUT/U).read_bytes(),PIN[U])
    need(('P4V211 BOOT U '+identity('U')+' !').encode() in app,'app.bin identity')
    logs=ROOT/'.local/bench-capture'
    lock=OUT/'logs/L27.install'
    lock.parent.mkdir(parents=True,exist_ok=True)
    if args.check or args.install_run:
        need(not lock.exists(),'install already reserved')
        for f in logs.glob('FLASH_*/session.log'):
            data=f.read_text('utf8')
            need(not (any(PIN[x] in data for x in (A,U)) and
                 ('UMA503 starting' in data or 'ATS3085E starting' in data)),'previous write possible')
        flash('--offline')
        preflight(mod)
        flash('--check')
        if args.check:return 0
        preflight(mod)
        with lock.open('x') as handle:print(time.time_ns(),file=handle)
        flash('')
    if not args.recover:
        trace=max(logs.glob('FLASH_*'))
    receipt(mod,trace)
    if args.recover:
        recovery.verify(ROOT,OUT)
        dest=recovery.reserve(OUT)
        guard=lambda:recovery.verify(ROOT,OUT,reserved=True)
        guard()
    preflight(mod)
    with mod.uart('COM5') as at:
        if not args.recover:dest.mkdir(exist_ok=False)
        gate=Gate(mod,at,dest,guard)
        gate.note('receipts '+trace.name)
        if args.recover:gate.note('L27_02 recovery L27_01 '+recovery.INDEX)
        verdict=capture.capture(dest,PORTS,key=lambda:'',gate=gate)
        return 0 if verdict=='PASS' else 1

if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        print('STOP',type(exc).__name__,str(exc) if isinstance(exc,RuntimeError) else '',
              '保留供电及回执。禁止自动重试或结束下载进程。')
        sys.exit(2)
