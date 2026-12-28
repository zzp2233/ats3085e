"""L30. Offline by default. --audit-recovery reads files only. --recover-03 never installs."""
import argparse
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import capture
import packages
import recovery
from recovery import LOCATION, IDLE
from analyze import ANSI, FATAL, OLD, M, identity, records, status_echo, prior_status, reboot_echo, boundary, IDLE_LINE, no_command

HERE = Path(__file__).resolve().parent
ROOT = next((p for p in HERE.parents if (p/'tools/flash_boards.py').is_file()),HERE)
sys.path.insert(0, str(ROOT/'tools'))
board=None

OUT = HERE if (HERE/'SHA256SUMS.txt').is_file() else ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.14'
SDK = Path('C:/Actions/ZEPHYR_SDK/1.10/Python38/python.exe')
# Sorted, exact names and bytes of the 26 original flat logs (including compat2/3).
LOGS_SHA256 = 'caaf97fabafbd23e663b7375496fd9ed8d1054689555863f5aa99c3f3c4024f5'
A = 'P4_V2_0_V2.0.14_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw'
U = 'P4_V2_0_V2.0.14_DIAG_UMA503_SPI_APP_ONLY.zip'
PORTS = dict(A=('COM4', 2000000), U=('COM6', 115200))
USB = 'PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)'
START = b'app p4echobench all\r'
STATUS = b'app p4echobench status\r'
VERSION='1.00_2612280144'
PIN={
    A:'86985bffce2d67908636a9e918f24969f2790c60238fcc7e5a1f24e977c97301',
    U:'847cf2b96e7b671a1c2433e8a1a9f19b698a9c2c61f64fc63f837264085a989b',
    'manifest.json':'1df9c944c8128f4ef39947a8153b378cc902d74e8b86b7af2c7a0b94c2627c0a',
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
         ,'launcher or recovery index')
    for name,h in PIN.items():
        need(inventory.get(name)==h,'pinned '+name)
    for name in ['bench.py','capture.py','analyze.py','manifest.json','packages.py',
                 'recovery.py']:
        need(inventory.get(name)==digest((HERE/name).read_bytes()),'capture tool '+name)
    need(M==dict(count=32,pair='923fa0b9',A='6e69fe619fb4',U='c32dc7046614'),'plan')
    packages.verify_atf((OUT/A).read_bytes())
    app=packages.validate((OUT/U).read_bytes(),PIN[U])
    need(('P4V214 BOOT U '+identity('U')+' !').encode() in app and
         digest(app)=='29b7207dbae10e58bdc6db1f7589ca48ae0c16ef4fca6b2cc00bd897e563fdd0','V7 payload')
    for side,name in [('A','ATS/zephyr.bin'),('U','UMA/app.bin')]:
        data=(OUT/'evidence'/name).read_bytes()
        need(('P4V214 BOOT '+side+' '+identity(side)+' !').encode() in data and
             ('P4V214 READY '+side+' '+identity(side)+' !').encode() in data,'linked '+side)
        if side=='U':need(data==app,'V7 packaged app')
        if side=='U':need(b'SPI BOOT SYNC PASS tid=%u; paired session ready' in data,'V7 sync marker')
    for name,h in [('ATS/zephyr.elf','a947c74b4bc5f2a047e4a413d27d7e60b1180e4867fbec0a7a7f8ad6451e56f7'),
                   ('ATS/zephyr.bin','2ab6b66d6c5e4b555b23abd83d74b15aceb3abc6ec50e86e1525a6460a2110de'),
                   ('UMA/app.elf','cab6242d1a8e4e09397ea4c39e63e21edc84ec3ce1184dc880605e2fc1867ef7')]:
        need(inventory.get('evidence/'+name)==h,'linked image '+name)
    need(inventory.get('evidence/L30_01.index')==recovery.INDEX and
         inventory.get('evidence/L30_01_02.index')==recovery.BOTH,'L30 prior indexes')
    print('PASS offline L30 inventory and pinned pair',flush=True)

def receipt(mod,trace):
    session=(trace/'session.log').read_text('utf8')
    need(session.rstrip().endswith('FLASH PASS: all selected boards verified') and
         all(name+' SHA256='+PIN[name] in session for name in (A,U)) and
         'Version='+VERSION+' COM4' in session,'receipt')
    rom,=re.findall(r'ASR ROM (COM[0-9]+) at '+re.escape(LOCATION),session)
    recovery.readback(trace,VERSION,rom)
    if mod is None:
        need(rom.startswith('COM') and 'PASS: APP_ONLY download and reboot' in session,'original V7 receipt')
    else:
        board.verify_ats_log((trace/'ATS3085E/COM4.log').read_bytes(),VERSION)
        mod.check_receipt((trace/'UMA503/adownload.log').read_bytes(),rom)
    for side,path in [('A','ATS3085E/COM4.log'),('U','UMA503/COM6.log')]:
        data=(trace/path).read_bytes()
        boot=('P4V214 BOOT '+side+' '+identity(side)+' !').encode()
        need(data.count(boot)==1,'flash BOOT '+side)
        tail=data[data.index(boot):]
        need(not OLD.search(tail) and not FATAL.search(tail) and b'p4echobench all' not in tail and
             not re.search(rb'P4V214 (?!BOOT |RESOURCE |READY )', tail),'previous job')
    print('PASS flash receipts, 8 CRCs, V7 app only, paired boot',trace,flush=True)

def runtime():
    need(sys.version_info[:2]==(3,8) and Path(sys.executable)==SDK
         and sys.flags.utf8_mode and sys.dont_write_bytecode,
         'use SDK Python38/python.exe -B -X utf8')
    spec=importlib.util.find_spec('serial')
    need(spec and spec.origin and (Path(spec.origin).parent/'tools/list_ports.py').is_file(),
         'SDK pyserial unavailable')


def local_entry(p):
    need(not getattr(p.lstat(),'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
         and p.resolve(strict=True)==p,'redirected evidence')


def frozen_logs(folder,owned=()):
    # Never glob for "COM": on Windows it also matches the offline compatibility logs.
    local_entry(folder)
    rows=[]
    found=set()
    for p in sorted(folder.iterdir(),key=lambda x:x.name):
        local_entry(p)
        if p.name in owned:
            found.add(p.name)
            continue
        need(p.is_file(),'existing evidence: unexpected log directory')
        rows.append(recovery.sha(p)+'  '+p.name+'\n')
    need(found==set(owned) and digest(''.join(rows).encode())==LOGS_SHA256,
         'existing evidence or changed offline logs')


def flash_dirs(folder):
    local_entry(folder)
    traces=set()
    for p in folder.iterdir():
        need(not re.search(r'l30|v2\.0\.14|p4echobench|^start\.reserved$',p.name,re.I),
             'unexpected L30 flash evidence')
        if not p.name.lower().startswith('flash_'):continue
        local_entry(p)
        need(p.is_dir() and re.fullmatch(r'FLASH_\d{8}_\d{6}_\d{6}',p.name),'ambiguous flash directory')
        traces.add(p)
    return traces


def install_history(folder):
    traces=flash_dirs(folder)
    markers=(PIN[A],PIN[U],VERSION,'v2.0.14','p4echobench','p4v214','923fa0b9','l30')
    for trace in traces:
        session=trace/'session.log'
        local_entry(session)
        data=session.read_text('utf8').lower()
        need(not any(m in data for m in markers),'previous L30 session or possible write')
        need(re.search(r'sha256=[a-f0-9]{64}\b',data) and
             re.search(r'(?:offline pass:|check pass:|flash pass:|stop:)[^\n]*\Z',data.rstrip()),
             'incomplete flash history')
        if (' starting' in data or (trace/'ATS3085E').exists() or (trace/'UMA503/adownload.log').exists()
                or (trace/'UMA503/COM6.log').exists() or (trace/'UMA503/verified.zip').exists()):
            need(data.rstrip().endswith('flash pass: all selected boards verified') and
                 ' starting' in data,'unresolved previous write')
    return traces


def next_trace(folder,previous):
    current=flash_dirs(folder)
    need(previous<current and len(current)==len(previous)+1 and max(current) not in previous,
         'ambiguous receipt')
    return max(current)


def check_session(trace):
    session=trace/'session.log'
    for p in (session,trace/'probe.log',trace/'UMA503'):local_entry(p)
    raw=session.read_bytes()
    data=raw.decode('utf8')
    need(data.rstrip().endswith('CHECK PASS: package and UART checks only. No reboot, eject or download')
         and all(name+' SHA256='+PIN[name] in data for name in (A,U))
         and 'Version='+VERSION+' COM4' in data and ' starting' not in data.lower()
         and {p.name for p in trace.iterdir()}=={'session.log','probe.log','UMA503'}
         and (trace/'probe.log').is_file() and not any((trace/'UMA503').iterdir()),
         'ambiguous check session')
    return digest(raw)


def flash(mode):
    need(mode in ('--check',''),'flash mode')
    command=[str(SDK),'-B','-X','utf8',str(ROOT/'tools/flash_boards.py'),str(OUT/A),str(OUT/U),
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



def send_command(port,line):
    # Preserve the command and final CR. Bound each burst to four bytes and
    # verify short writes. No retry of a partial or ambiguous command.
    need(line in (STATUS,START,b'dbg reboot\r',b'app p4echobench stop\r'),'command')
    for start in range(0,len(line),4):
        packet=line[start:start+4]
        need(port.write(packet)==len(packet),'ATS short write')
        if start+4<len(line):time.sleep(.005)
    port.flush()


class Gate:
    def __init__(self, mod, at, folder, guard=None):
        self.mod, self.at, self.folder = mod, at, folder
        self.guard = guard
        self.offset = None
        self.sent = self.ejected = self.authorized = False
        self.scan = 0
        self.notes=[]
        self.phase_label='prepare'
        self.quiet_mark=None

    def note(self, event):
        row=str(time.monotonic_ns())+' '+event
        with (self.folder/'control.log').open('a' if self.notes else 'x', encoding='utf8') as log:
            print(row,file=log)
        self.notes.append(row)
        print(event, flush=True)

    def failure(self, reason):
        self.note('STOP '+reason+' stage='+self.phase_label)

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
                started=last_a=time.monotonic()
                until = time.monotonic()+seconds
                while time.monotonic() < until:
                    for s, p in handles.items():
                        chunk = p.read(max(1, min(65536, p.in_waiting)))
                        if chunk:
                            files[s].write(chunk)
                            pre[s].extend(chunk)
                            need(len(pre[s])<=1048576,'pre stream too large')
                            if s=='A':last_a=time.monotonic()
                            data = ANSI.sub(b'', pre[s])
                            need(not OLD.search(data) and not FATAL.search(data) and
                                 not re.search(rb'P4V214 (?!READY )[^!]{0,506}!|p4echobench all', data)
                                 and capture.safe_to_pack(pre), 'unexpected prior activity')
                            if b'P4V214 READY ' in data and b'!' in data.split(b'P4V214 READY ')[-1]:
                                need(s == 'A' and ('P4V214 READY A '+identity('A')+' !').encode() in data,
                                     'prior identity')
                    if status:
                        match=IDLE_LINE.search(pre['A'],offset)
                        if match:
                            self.note('pre idle complete end=%d read=%d'%(match.end(),len(pre['A'])))
                            return
                    if (quiet and time.monotonic()-started>=.10 and time.monotonic()-last_a>=.025
                            and boundary(pre['A']) and not any(p.in_waiting for p in handles.values())):
                        return
                    time.sleep(.01)
                need(not status and not quiet, 'missing idle status')

            drain(.4)
            need(self.mod.query(self.at, b'AT+CGMM', b'UMA503-V7'), 'V7 model')
            self.note('CGMM exact UMA503-V7')
            self.eject(storage())
            drain(1)
            self.phase_label='pre-drain'
            until=time.monotonic()+3
            while True:
                drain(until-time.monotonic(),quiet=True)
                for side in 'AU':
                    no_command(pre[side])
                    tags=[(tag,' '.join(fields)) for tag,fields,_ in records(pre[side],side)]
                    need(not tags or (side=='A' and tags==[('READY',identity('A'))]),'prior identity')
                if not any(p.in_waiting for p in handles.values()):break
            offset=len(pre['A'])
            self.note('pre status offset=%d'%offset)
            self.phase_label='pre-status'
            send_command(handles['A'],STATUS)
            drain(12, True)
            need(not storage() and self.mod.single_location() == LOCATION, 'location changed')
            drain(3,quiet=True)
            self.phase_label='pre-echo-window'
            prior=ANSI.sub(b'', pre['A'])
            prior_status(pre['A'][offset:])
            self.phase_label='pre-echo-full'
            prior_status(pre['A'])
            no_command(pre['U'])
            need(b'p4echobench' not in pre['U'] and b'L30 active=' not in pre['U']
                 and b'SPI BOOT SYNC PASS' not in pre['U'],'unexpected prior activity')
            self.pre_hash={s:digest(pre[s]) for s in 'AU'}
            need(prior.count(b'L30 active=') == 1 and IDLE in prior.splitlines()
                 and not any(p.in_waiting for p in handles.values()), 'ambiguous status')
            for s in 'AU':
                tags=[(tag,' '.join(fields)) for tag,fields,_ in records(pre[s],s)]
                need(not tags or (s=='A' and tags==[('READY',identity('A'))]),'prior identity')
            self.note('prior ATS status idle, run=0, pass=0')
        adapters(self.mod)
        self.original=self.mod.usb(self.mod.NORMAL)
        need(list(self.original.values())==[LOCATION] and not self.mod.usb(self.mod.ROM),'reset identity')
        self.phase_label='reset'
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
                send_command(self.handles['A'],b'dbg reboot\r')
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

    def drained(self,handles,raw):
        # Re-enter the dual read loop while bytes arrive. Never discard input.
        size=len(raw['A'])
        now=time.monotonic()
        if (self.quiet_mark is None or self.quiet_mark[0]!=size or
                handles['A'].in_waiting or not boundary(raw['A'])):
            self.quiet_mark=(size,now)
            return False
        return now-self.quiet_mark[1]>=.025 and not handles['U'].in_waiting

    def allow(self,handles,raw):
        if not self.stable or not self.ejected:return False
        if not getattr(self,'queried',False):
            self.phase_label='reboot-echo'
            if self.guard:self.guard()
            need(self.usb_state()=='normal' and
                 self.mod.query(self.at,b'AT+CGMM',b'UMA503-V7'),'fresh V7 model')
            adapters(self.mod)
            need(not storage() and self.mod.single_location() == LOCATION, 'final location')
            self.queried=True
            self.deadline=time.monotonic()+3
            return False
        if self.offset is None:
            need(time.monotonic()<self.deadline,'fresh drain timeout')
            if not self.drained(handles,raw):return False
            reboot_echo(raw['A'])
            no_command(raw['U'])
            need(self.usb_state()=='normal','final USB changed')
            if any(p.in_waiting for p in handles.values()):return False
            need(b'L30 active=' not in ANSI.sub(b'',raw['A']),'unsolicited status')
            self.offset = len(raw['A'])
            self.note('fresh status offset=%d'%self.offset)
            self.phase_label='fresh-status'
            self.deadline = time.monotonic()+12
            self.send(handles['A'], STATUS)
            return False
        need(time.monotonic() < self.deadline, 'fresh status timeout')
        buf = raw['A'][self.offset:]
        match=IDLE_LINE.search(buf)
        if not match:return False
        if self.phase_label=='fresh-status':
            self.note('fresh idle complete end=%d read=%d'%(self.offset+match.end(),len(raw['A'])))
            self.phase_label='fresh-echo'
        if not self.drained(handles,raw):return False
        self.phase_label='fresh-echo-window'
        status_echo(buf)
        self.phase_label='fresh-echo-full'
        status_echo(raw['A'],fresh=True)
        no_command(raw['U'])
        need(b'p4echobench' not in raw['U'] and b'L30 active=' not in raw['U'],'unexpected prior activity')
        need(ANSI.sub(b'',raw['A']).count(b'L30 active=') == 1, 'ambiguous fresh status')
        if any(p.in_waiting for p in handles.values()):
            return False
        need(b'SPI BOOT SYNC PASS' not in raw['U'] and raw['U'].count(b'SPI DMA READY L30 SSP2 RX30 TX29')==1 and
             raw['U'].count(b'SPI BOOT SYNC V2 ready L30')==1,
             'V7 markers')
        for s in 'AU':
            tags=[tag for tag,_,_ in records(raw[s],s)]
            need(tags==(['BOOT','READY'] if s=='A' else ['BOOT','RESOURCE','READY']) and
                 not re.search(rb'p4echobench\s+(?:all|stop)|SPI11 DMA open',ANSI.sub(b'',raw[s])),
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
        # The storage query can span many UART log lines. Drain its backlog
        # before the final file/USB check instead of starting another slow query.
        if not getattr(self,'storage_verified',False):
            need(not storage() and self.usb_state()=='normal' and time.monotonic()<self.deadline,'final USB changed')
            self.storage_verified=True
            self.quiet_mark=None
            return False
        if self.guard:self.guard()
        for side in 'AU':
            need(recovery.sha(self.folder/('pre_'+side+'.log'))==self.pre_hash[side] and
                 recovery.sha(self.folder/recovery.FILES[side])==digest(raw[side]),'capture changed')
        need((self.folder/'control.log').read_text('utf8').splitlines()==self.notes,'changed control')
        need(self.usb_state()=='normal' and time.monotonic()<self.deadline,'final USB changed')
        if any(p.in_waiting for p in handles.values()):return False
        self.note('all offset=%d'%len(raw['A']))
        self.phase_label='all'
        self.authorized=True
        self.note('fresh dual BOOT READY + idle confirmed')
        return True

    def send(self, port, line):
        need(line in (START, STATUS, b'app p4echobench stop\r'), 'command')
        if line == START:
            need((self.folder/'control.log').read_text('utf8').splitlines()==self.notes,'changed control')
            need(self.authorized and not self.sent and self.offset is not None, 'repeat')
            self.sent = True
            with (self.folder/'start.reserved').open('x') as f:
                print(time.monotonic_ns(), file=f)
            self.note('single all reserved')
        send_command(port, line)
        self.note('COM4 sent '+line.split()[-1].decode())


def arguments():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    group=parser.add_mutually_exclusive_group()
    for action in ('offline','install-run','audit-recovery'):
        group.add_argument('--'+action,action='store_true')
    group.add_argument('--recover-03',dest='recover',action='store_true')
    return parser.parse_args()


def main():
    args=arguments()
    offline()
    need(not args.install_run,'L30 installed, no second install')
    if not (args.audit_recovery or args.recover):return 0
    return controlled(args)


def launchers():
    for row in (OUT/'evidence/launch.sha256').read_text('utf8').splitlines():
        h,name=row.split('  ',1)
        need(digest(Path(name).read_bytes())==h,'launcher changed')


def interrupted(reserved=False):
    owned={'L30.install','L30.receipt','L30_01','L30_02',recovery.LOCK}
    if reserved:owned.update((recovery.NEXT_LOCK,recovery.SEGMENT))
    frozen_logs(OUT/'logs',owned)
    history=ROOT/'.local/bench-capture'
    flash_dirs(history)
    trace=recovery.verify_interruption(ROOT,OUT,reserved)
    check_session(history/recovery.CHECK)
    return trace


def controlled(args):
    global board
    need(sum((args.install_run,args.recover,args.audit_recovery))==1,'action')
    runtime()
    launchers()
    logs=ROOT/'.local/bench-capture'
    evidence=OUT/'logs'
    lock=evidence/'L30.install'
    if args.install_run:
        frozen_logs(evidence)
        previous=install_history(logs)
    else:
        trace=interrupted()
        receipt(None,trace)
        if args.audit_recovery:
            print('PASS L30_01+02 pre-reset idle, exact receipts and history, L30_03 unused')
            return 0
    import flash_boards as board
    mod=board.load_uma(board.UMA_ROOT)
    board.verify_atf((OUT/A).read_bytes())
    app=mod.validate((OUT/U).read_bytes(),PIN[U])
    need(('P4V214 BOOT U '+identity('U')+' !').encode() in app,'app.bin identity')
    if args.install_run:
        # Persistent exclusive reservation precedes all access to the bench.
        with lock.open('x') as handle: print(time.time_ns(),file=handle)
        reservation=recovery.sha(lock)
        def before_write(expected):
            frozen_logs(evidence,{lock.name})
            need(recovery.sha(lock)==reservation and flash_dirs(logs)==expected,'lock or history changed')
        before_write(previous)
        preflight(mod)
        flash('--check')
        check=next_trace(logs,previous)
        check_hash=check_session(check)
        previous.add(check)
        preflight(mod)
        before_write(previous)
        need(check_session(check)==check_hash,'changed check session')
        flash('')
        trace=next_trace(logs,previous)
        receipt(mod,trace)
        frozen_logs(evidence,{lock.name})
        with (evidence/'L30.receipt').open('x') as mark:mark.write(trace.name)
        dest=evidence/'L30_01'
        dest.mkdir()
    else:
        dest=recovery.reserve_interruption(OUT)
        receipt(mod,trace)
    def guard():
        if args.install_run:
            frozen_logs(evidence,{lock.name,'L30.receipt',dest.name})
            need(recovery.sha(lock)==reservation and check_session(check)==check_hash and
                 flash_dirs(logs)==previous|{trace},'changed install records')
        need(trace==max(logs.glob('FLASH_*')) and (evidence/'L30.receipt').read_text()==trace.name
             and lock.is_file() and not (dest/'start.reserved').exists(),'changed receipt or previous start')
        receipt(None,trace)
        need(snapshot=={p:recovery.sha(p) for p in trace.rglob('*') if p.is_file()},
             'receipt contents changed')
        if args.recover:need(interrupted(True)==trace,'changed recovery source')
    snapshot={p:recovery.sha(p) for p in trace.rglob('*') if p.is_file()}
    guard()
    preflight(mod)
    with mod.uart('COM5') as at:
        gate=Gate(mod,at,dest,guard)
        gate.note('receipts '+trace.name)
        if args.recover:gate.note(recovery.SOURCE)
        verdict=capture.capture(dest,PORTS,key=lambda:'',gate=gate)
    if args.install_run and verdict=='INCOMPLETE' and not (dest/'start.reserved').exists():
        recovery.seal(ROOT,OUT,trace)
        print('Stopped before start. Sealed for offline review only.')
    return 0 if verdict=='PASS' else 1
if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        print('STOP',type(exc).__name__,str(exc) if isinstance(exc,RuntimeError) else '',
              '保留供电及回执。禁止自动重试或结束下载进程。')
        sys.exit(2)
