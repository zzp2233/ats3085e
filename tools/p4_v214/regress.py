"""L30 synthetic evidence and capture tests. No serial module or device needed."""
import argparse
import ast
import contextlib
import csv
import hashlib
import io
import runpy
import shutil
import sys
import tempfile
import unittest
import zipfile
import zlib
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch, Mock

import analyze
import capture
import bench
import recovery
bench.board=Mock(ATS_USB=bench.USB)
bench.board.ats.MASS_STORAGE_USB_PREFIX="storage"
bench.board.ats.ADFU_USB_PREFIX="adfu"

RUN = 1001
PORTS = {'A': ('COM4', 2000000), 'U': ('COM6', 115200)}
START = b'app p4echobench all\r'



def streams():
    # Temporary test harness only. No boot or receipt is attributed to hardware.
    src=(bench.OUT/'logs/dual.log').read_bytes().splitlines()
    logs={}
    for side in 'AU':
        def marker(name):
            return ('P4V214 '+name+' '+side+' '+analyze.identity(side)+' !').encode()
        lines=([b'dbg reboot',b'reboot',b'',b'system reboot, type 0x0!'] if side=='A' else [])
        lines.append(marker('BOOT'))
        if side=='U':
            lines.extend([b'P4V214 RESOURCE U heap=900000 low=870000 rx=30 tx=29 tasks=1 !',
                          b'SPI DMA READY L30 SSP2 RX30 TX29',b'SPI BOOT SYNC V2 ready L30'])
        lines.append(marker('READY'))
        if side=='A':
            lines.extend([b'app p4echobench all',b'SPI11 DMA open rx_reload=1 ring=1024 tx_finite=512 rxch=4 txch=3 rev=11c-r5'])
        else:
            lines.append(b'SPI BOOT SYNC PASS tid=39; paired session ready')
        lines.extend(v for v in src if v.startswith(b'P4V214 ') and v.split()[2]==side.encode())
        if side=='A':
            total=sum(int(v.split(b'bus=')[1].split()[0])//512 for v in lines if b'P4V214 BUS' in v)+11
            lines.extend([b'SPI11 DMA close blocks=%d stop=0/0 rx_starts=1'%total,
                          b'P4V214 END A r=39 i=0 pass=32 rc=0 ms=90000 !',
                          b'P4V214 IDLE A r=39 i=0 fatal=0 stop=0 !'])
        logs[side]=b'\r\n'.join(lines)+b'\r\n'
    return logs

def check(raw):
    return analyze.audit(raw,[],[],acquired=True)

def actual_status():
    data=(bench.OUT/'logs/L30_01/pre_A.log').read_bytes()
    return data[5399:5508]


def rehearsal_layout(root):
    # Temporary capture output only. The original FLASH history is read in place.
    out,_=layout(root)
    (out/'evidence').mkdir()
    for name in (bench.A,bench.U,'evidence/launch.sha256','evidence/L30_01.index','evidence/L30_01_02.index',
                 'logs/L30.install','logs/L30.receipt','logs/L30.recover'):
        shutil.copyfile(bench.OUT/name,out/name)
    for n in ('L30_01','L30_02'):shutil.copytree(bench.OUT/'logs'/n,out/'logs'/n)
    return out


class EchoRecovery(unittest.TestCase):
    def test_previous_gate_reproduction(self):
        # Load the pinned former parser and Gate definition in memory. Only
        # the fake two-port transport below can be reached by this test.
        src=bench.OUT/'evidence/continuous_before'
        parser=src/'analyze.py.orig'
        runner=src/'bench.py.orig'
        self.assertEqual(recovery.sha(parser),'488732e43d2f905910cfdddbce858853966bb6472f22fab3302bc309b9ad7190')
        self.assertEqual(recovery.sha(runner),'75f5f7e5137fff13c7f4d76ceec2cab09919d60e38a02dde1df4f7b412e24204')
        legacy={'__name__':'old_parser','__file__':analyze.__file__}
        exec(compile(parser.read_bytes(),str(parser),'exec'),legacy)
        node=next(n for n in ast.parse(runner.read_text('utf8')).body
                  if isinstance(n,ast.ClassDef) and n.name=='Gate')
        for folder in ('L30_01','L30_02'):
            original={s:(bench.OUT/'logs'/folder/('pre_'+s+'.log')).read_bytes() for s in 'AU'}
            start=original['A'].index(b'app p4')
            class Port(contextlib.AbstractContextManager):
                def __init__(self,data):self.buf=data
                def __exit__(self,*args):pass
                @property
                def in_waiting(self):return len(self.buf)
                def read(self,n):
                    result,self.buf=self.buf[:n],self.buf[n:]
                    return result
            ports={'A':Port(original['A'][:start]),'U':Port(original['U'])}
            timer=Mock()
            timer.now=1
            timer.monotonic.side_effect=lambda:timer.now
            timer.monotonic_ns.side_effect=lambda:int(timer.now*10**9)
            def tick(dt):timer.now+=dt
            timer.sleep.side_effect=tick
            sent=[]
            def send(port,cmd):
                sent.append(cmd)
                self.assertEqual(cmd,bench.STATUS)
                port.buf+=original['A'][start:]
            board=Mock()
            board.ats.send_line.side_effect=send
            checks=[]
            def old_status(data):
                checks.append(len(data))
                legacy['prior_status'](data)
            scope=dict(vars(bench),time=timer,storage=lambda:set(),board=board,
                       prior_status=old_status,adapters=Mock(),capture=capture)
            exec(compile(ast.Module(body=[node],type_ignores=[]),str(runner),'exec'),scope)
            mod,at=Mock(),Mock()
            mod.single_location.return_value=bench.LOCATION
            mod.usb.side_effect=lambda prefix:{'mock':bench.LOCATION} if prefix==mod.NORMAL else {}
            # A successful prior status reaches the dummy reset boundary.
            at.write.side_effect=RuntimeError('mock reset boundary')
            with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
                dest=Path(tmp)
                gate=scope['Gate'](mod,at,dest)
                gate.note('receipts '+recovery.TRACE)
                result=capture.capture(dest,PORTS,lambda name,rate:ports['A' if name=='COM4' else 'U'],
                                       timer.monotonic,tick,lambda:'',gate)
                self.assertEqual(result,'INCOMPLETE')
                self.assertEqual(sent,[bench.STATUS])
                self.assertFalse((dest/'start.reserved').exists())
                for side in 'AU':
                    self.assertEqual((dest/('pre_'+side+'.log')).read_bytes(),original[side])
                if folder=='L30_02':
                    self.assertEqual(checks,[729])
                    self.assertTrue((dest/'control.log').read_text().rstrip().endswith('STOP Incomplete'))
                    at.write.assert_not_called()
                else:
                    self.assertEqual(checks,[724,6123])
                    at.write.assert_called_once()
                print('SIMULATION ONLY previous Gate '+folder+' status scopes '+str(checks)+
                      ' mock reset boundary='+str(at.write.called),file=sys.stderr)

    def test_both_full_status_streams(self):
        for name,start,end in (('L30_01',5399,5508),('L30_02',643,897)):
            d=bench.OUT/'logs'/name
            buf=(d/'pre_A.log').read_bytes()
            self.assertEqual(analyze.IDLE_LINE.search(buf).end(),end)
            self.assertEqual(analyze._ECHO.search(buf).start('status'),start)
            for pos in range(start+1):
                self.assertEqual(analyze.IDLE_LINE.search(buf,pos).end(),end)
            for prefix in (buf,buf[start:],buf[start-1:],buf[start-12:]):
                analyze.status_echo(prefix)
            for cut in range(start,end):
                with self.assertRaises(analyze.Incomplete):analyze.status_echo(buf[:cut])
            analyze.status_echo(buf[:end])
            analyze.no_command((d/'pre_U.log').read_bytes())
            for stale in (buf+buf,buf+b'app p4echobench stop\r\n',buf+bench.IDLE+b'\r\n',
                          buf.replace(b'L30 active=',b'junk\r\nL30 active='),
                          buf.replace(b'L30 active=',b'\x1b[2KL30 active=')):
                with self.assertRaises(analyze.Incomplete):analyze.prior_status(stale)
        for before,after in ((b'CHG_CHARGE',b'CHG_OTHER'),(b'0x131962f',b'0x131962fall'),
                             (b'percent:68%',b'percent:101%'),(b'589',b'590'),
                             (b'\r\n\n[bat_drv]',b'\r\n\n\n[bat_drv]'),
                             (b'current:71ma',b'current:71ma\r\napp p4echobench all')):
            self.assertIn(before,buf)
            with self.assertRaises(analyze.Incomplete):analyze.status_echo(buf.replace(before,after,1))
        state=buf[662:845]
        ntc=b'[bat_drv][I][1387]: NTC ADC Value: 0x239\n\r\n'
        good=buf.replace(state,state+ntc)
        analyze.status_echo(good)
        with self.assertRaises(analyze.Incomplete):analyze.status_echo(buf.replace(state,(state+ntc)*3))

    def test_interrupted_bytes(self):
        first=bench.OUT/'logs/L30_01'
        recovery.prior_interruption(first)
        data=actual_status()
        bat=b'[bat_drv][I][122]: current avg: 72ma\r\n'
        self.assertEqual(data,b'app p4echobench statu'+bat+b's\r\n'+bench.IDLE+b'\r\n')
        analyze.prior_status(data)
        for cut in range(len(data)):
            with self.assertRaises(analyze.Incomplete):analyze.prior_status(data[:cut])
        for bad in (bat[:-1],bat+bat,bat.replace(b'72',b'99999'),bat.replace(b'122',b'123'),
                    b'noise\r\n',b'all\r\n',b'stop\r\n',b'P4V214 FAULT A !\r\n',b'\x1b[2K'):
            with self.assertRaises(analyze.Incomplete):analyze.status_echo(data.replace(bat,bad))
        for bad in (data+data,data.replace(b'statu',b'stat'),data.replace(b'run=0',b'run=1'),
                    data.replace(b'app ',b'junk app '),data.replace(b's\r\n',b's extra\r\n'),
                    data.replace(b'app ',b'\x1b[31mapp '),data+bench.IDLE+b'\r\n',
                    data+b'app p4echo'+bat+b'bench all\r\n',data+b'dbg reboot\r\n',
                    data+b'UART:~$ stop\r\n',data+b'all\r\n',data+b'SPI11 DMA open'):
            with self.assertRaises(analyze.Incomplete):analyze.prior_status(bad)

    def test_full_echo_boundaries(self):
        bat=b'[bat_drv][I][122]: current avg: 72ma\r\n'
        prompt=b'\x1b[1;32muart:~$ \x1b[m'
        a=streams()['A'].replace(b'app p4echobench all\r\n',actual_status()+prompt+b'app p4echobench all\r\n')
        for cmd in analyze._COMMANDS.values():
            for n in range(1,len(cmd)):
                log=a.replace(cmd[:n]+cmd[n:],cmd[:n]+bat+cmd[n:],1)
                if cmd.endswith(b'status'):
                    log=a.replace(actual_status(),cmd[:n]+bat+cmd[n:]+b'\r\n'+bench.IDLE+b'\r\n')
                m=analyze.command_echo(log)
                self.assertEqual(log[m.start('all'):m.end('all')],m['all'])
        for old,new in [(b'dbg reboot',b'dbg reboot adfu'),(b'dbg reboot',b'dbg reboot\r\ndbg reboot'),
                        (b'dbg reboot',b'dbg rebo'),(b'system reboot, type 0x0!',b'unknown'),
                        (b' all\r\n',b' all extra\r\n'),(b' all\r\n',b' all\r\nall\r\n'),
                        (b' all\r\n',b' a\x1b[2Kll\r\n'),(b' all\r\n',b' all\r\napp p4echobench stop\r\n'),
                        (b' all\r\n',b' all\r\napp p4echobench all\r\n'),
                        (b' all\r\n',b' a'+bat+bat+b'll\r\n'),(prompt,b'\x1b[31muart:~$ \x1b[m')]:
            with self.subTest(new=new),self.assertRaises(analyze.Incomplete):
                self.assertIn(old,a)
                analyze.command_echo(a.replace(old,new,1))

    def test_explicit_third_segment(self):
        for options in (['--recover'],['--recover-0'],['--recover-03','--install-run'],
                        ['--recover-03','--audit-recovery']):
            with patch.object(sys,'argv',[bench.__file__]+options),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                bench.arguments()

    def test_exact_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=rehearsal_layout(Path(tmp).resolve())
            logs=out/'logs'
            with patch.object(bench,'OUT',out):
                trace=bench.interrupted()
                bench.receipt(None,trace)
                for name in ('L30.receipt','L30.install','L30_01/pre_A.log','L30_01/pre_U.log',
                             'L30_01/control.log','L30_01/'+analyze.FILES['A'],'L30_01/RESULT.md',
                             'L30_01/SHA256SUMS.txt','../evidence/L30_01.index','../evidence/L30_01_02.index',
                             'L30.recover','L30_02/control.log','L30_02/pre_A.log','L30_02/pre_U.log',
                             'L30_02/'+analyze.FILES['U'],'L30_02/RESULT.md'):
                    p=logs/name
                    original=p.read_bytes()
                    p.write_bytes(original+b'x')
                    with self.assertRaises(RuntimeError):bench.interrupted()
                    p.write_bytes(original)
                for name in ('L30_01/start.reserved','L30_01/extra','L30.seal','L30_02/start.reserved',
                             'L30_02/extra','L30_03',recovery.NEXT_LOCK,'COM4.log'):
                    p=logs/name
                    p.touch()
                    with self.assertRaises(RuntimeError):bench.interrupted()
                    p.unlink()
                with patch.object(recovery,'original_index',return_value=b'changed FLASH history'):
                    with self.assertRaises(RuntimeError):bench.interrupted()
                with self.assertRaises(FileNotFoundError):recovery.verify(Path(tmp),out)
                dest=recovery.reserve_interruption(out)
                bench.interrupted(True)
                with self.assertRaises(RuntimeError):bench.interrupted()
                with self.assertRaises(FileExistsError):recovery.reserve_interruption(out)
                (dest/'start.reserved').touch()
                with self.assertRaises(RuntimeError):bench.interrupted(True)


class Evidence(unittest.TestCase):
    def test_pair(self):
        raw=streams()
        raw=replace(raw,'A',b'app p4echobench all',b'app p4echobench status\r\n'+bench.IDLE+b'\r\napp p4echobench all')
        self.assertEqual(check(raw),'PASS')
        for side,old,new in [('A',b'grant=20',b'grant=19'),('U',b'live=0',b'live=1'),
                             ('U',b'pair=923',b'pair=111'),('A',b'P4V214 BUS',b'P4V211 BUS'),
                             ('U',b'tid=39',b'tid=40'),('A',b'held=46748',b'held=46400'),
                             ('A',b'pass=32',b'pass=31'),('U',b'dc=',b'dc=7'),
                             ('A',b'http=201',b'http=200'),('A',b'drop=1',b'drop=0'),
                             ('A',b'stack=6744',b'stack=100'),('A',b'path=3',b'path=2'),
                             ('A',b'case=0',b'case=1'),('A',b'stop=0/0',b'stop=1/0'),
                             ('A',b'i=31 ',b'i=30 '),('A',b'P4V214 END',b'HardFault'),
                             ('A',b'echo',b'pipe'),('A',b'all\r',b'all\r\napp p4echobench all\r')]:
            with self.subTest(old=old),self.assertRaises(ValueError):check(replace(raw,side,old,new))
        bat=b'[bat_drv][I][122]: current avg: 71ma\r\n'
        btc=b'[BTC] .-^14-6-24\r\n'
        valid=replace(replace(raw,'A',b' all\r',b' '+bat+b'all\r'),'A',b' status\r',b' sta'+btc+b'tus\r')
        self.assertEqual(check(valid),'PASS')
        for bad in (b'noise\r\n',bat+bat,bat[:-2],b'all\r\n',b'stop\r\n'):
            with self.assertRaises(ValueError):check(replace(valid,'A',bat,bad))
    def test_prior_echo(self):
        for x in ('01','02'):
            data=(bench.OUT.parent/'V2.0.11/logs'/('L27_'+x)/'pre_A.log').read_bytes()
            data=analyze.ANSI.sub(b'',data).replace(b'p4pipe',b'p4echo').replace(b'L27 active=',b'L30 active=')
            analyze.prior_status(data)
            with self.assertRaises(ValueError):analyze.prior_status(data+b'app p4echobench all\r\n')
        trace=next((bench.OUT.parent/'V2.0.11/logs/L27_02').glob('*COM4.log')).read_bytes()
        trace=trace.replace(b'p4pipebench',b'p4echobench').replace(
            b'L27 active=',b'L30 active=').replace(b'P4V211 ',b'P4V214 ')
        start=analyze.command_echo(trace)
        analyze.status_echo(trace[:start.start()],fresh=True)
        with self.assertRaises(ValueError):analyze.command_echo(trace+b'all\r\n')
    def test_no_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises((OSError,RuntimeError)):recovery.verify(Path(tmp),Path(tmp))
            with self.assertRaises((OSError,RuntimeError)):bench.receipt(None,Path(tmp))

    def test_recovery_seal(self):
        # Exercise only the interrupted-capture ledger, never create flash output.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            trace=root/'.local/bench-capture/FLASH_20000101_000000_000000'
            trace.mkdir(parents=True)
            out=root/'mock'
            logs=out/'logs'
            first=logs/'L30_01'
            first.mkdir(parents=True)
            (logs/'L30.install').write_text('1000000000000000000\n')
            (logs/'L30.receipt').write_text(trace.name)
            (first/'RESULT.md').write_text('INCOMPLETE')
            for name in ('pre_U.log',*analyze.FILES.values()):(first/name).write_bytes(b'')
            (first/'pre_A.log').write_bytes(b'app p4echobench status\r\n'+bench.IDLE+b'\r\n')
            control=first/'control.log'
            events=['receipts '+trace.name,'COM4 + COM6 recording, COM6 receive only',
                    'CGMM exact UMA503-V7','prior ATS status idle, run=0, pass=0',
                    'one ordinary V7 reset, fresh evidence starts','V7 enum absent',
                    'V7 USB disconnected in reset, one ordinary ATS reboot','V7 enum same-port ROM']
            good=''.join('%d %s\n'%(i+1,e) for i,e in enumerate(events))+'181000000000 STOP TimeoutError dual ready timeout\n'
            for old,new in [('enum absent','enum normal'),('same-port ROM','foreign ROM'),
                            ('TimeoutError dual ready timeout','RuntimeError'),('CGMM','COM4 sent all')]:
                control.write_text(good.replace(old,new))
                with self.assertRaises(RuntimeError):recovery.seal(root,out,trace)
            control.write_text(good)
            marker=first/'start.reserved'
            marker.touch()
            with self.assertRaises(RuntimeError):recovery.seal(root,out,trace)
            marker.unlink()
            recovery.seal(root,out,trace)
            self.assertEqual(recovery.verify(root,out),trace)
            with self.assertRaises(OSError):bench.receipt(None,trace)
            extra=trace/'unexpected'
            extra.touch()
            with self.assertRaises(RuntimeError):recovery.verify(root,out)
            extra.unlink()
            dest=recovery.reserve(out)
            with self.assertRaises(FileExistsError):recovery.reserve(out)
            self.assertEqual(recovery.verify(root,out,True),trace)
            (dest/'start.reserved').touch()
            with self.assertRaises(RuntimeError):recovery.verify(root,out,True)
def replace(raw, side, old, new):
    assert old in raw[side]
    return {**raw, side: raw[side].replace(old, new, 1)}


def layout(root):
    """Only frozen inputs, never copy a field lock, receipt or capture."""
    out=root/bench.OUT.relative_to(bench.ROOT)
    (out/'logs').mkdir(parents=True)
    history=root/'.local/bench-capture'
    history.mkdir(parents=True)
    manifest=bench.OUT/'evidence/preflight_before/SHA256SUMS.txt.orig'
    for row in manifest.read_text('utf8').splitlines():
        h,name=row.split('  ',1)
        if name.startswith('logs/'):
            if recovery.sha(bench.OUT/name)!=h:raise AssertionError(name)
            shutil.copyfile(bench.OUT/name,out/name)
    return out,history


class Admission(unittest.TestCase):
    def test_windows_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            out,_=layout(Path(tmp).resolve())
            logs=out/'logs'
            self.assertEqual(len(list(logs.iterdir())),26)
            if sys.platform=='win32':
                self.assertEqual(sorted(p.name for p in logs.rglob('*COM*.log')),['compat2.log','compat3.log'])
            bench.frozen_logs(logs)
            for name in ('L30.install','l30.RECEIPT','L30.seal','L30.recover','L30_01','L30_02',
                         'start.reserved','control.log','pre_A.log','RESULT.md','timing.csv',
                         'COM4.log','x_cOm6.LoG','compat4.log','compat2.log.bak','partial.tmp',
                         analyze.FILES['A'],analyze.FILES['U'],analyze.LABEL+'_LOGS.zip'):
                with self.subTest(name=name):
                    p=logs/name
                    p.touch()
                    with self.assertRaises(RuntimeError):bench.frozen_logs(logs)
                    p.unlink()
            sub=logs/'other'
            sub.mkdir()
            with self.assertRaises(RuntimeError):bench.frozen_logs(logs)
            for name in ('compat2.log','compat3.log','dual.log'):
                p=logs/name
                p.rename(sub/name)
                with self.assertRaises(RuntimeError):bench.frozen_logs(logs)
                (sub/name).rename(p)
            sub.rmdir()
            for name in ('compat2.log','compat3.log','dual.log'):
                p=logs/name
                data=p.read_bytes()
                p.unlink()
                with self.assertRaises(RuntimeError):bench.frozen_logs(logs)
                for changed in (data[:-1],data+b'app p4echobench all\r'):
                    p.write_bytes(changed)
                    with self.assertRaises(RuntimeError):bench.frozen_logs(logs)
                p.write_bytes(data)
            bench.frozen_logs(logs)

    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp).resolve()
            self.assertEqual(bench.install_history(folder),set())
            trace=folder/'FLASH_20000101_000000_000000'
            trace.mkdir()
            with self.assertRaises((RuntimeError,OSError)):bench.install_history(folder)
            p=trace/'session.log'
            prefix='SIMULATION V2.0.11 SHA256='+'1'*64+'\n'
            for marker in ('',prefix,prefix+'ATS3085E starting\nSTOP: incomplete',
                           bench.PIN[bench.A]+' ATS3085E starting',bench.PIN[bench.U].upper()+' UMA503 STARTING',
                           bench.A,bench.U,bench.VERSION,'app p4echobench all','L30.install','P4V214 BEGIN'):
                p.write_text(marker)
                with self.assertRaises(RuntimeError):bench.install_history(folder)
            p.write_text(prefix+'OFFLINE PASS: simulation')
            self.assertEqual(bench.install_history(folder),{trace})
            (trace/'ATS3085E').mkdir()
            with self.assertRaises(RuntimeError):bench.install_history(folder)
            (folder/'FLASH_partial').mkdir()
            with self.assertRaises(RuntimeError):bench.flash_dirs(folder)

    def test_interrupted_install(self):
        for fault in ('check_missing','two_checks','wrong_version','check_write','changed_lock',
                      'new_log','changed_check','partial','two_writes','empty_receipt'):
            with self.subTest(fault=fault),tempfile.TemporaryDirectory() as tmp:
                simulate_install(self,Path(tmp).resolve(),Mock(),Mock(),Mock(side_effect=AssertionError),fault)

    def test_sdk_and_launcher(self):
        with patch.object(sys,'executable','python.exe'), self.assertRaises(RuntimeError):bench.runtime()
        if Path(sys.executable)==bench.SDK:
            bench.runtime()
            with patch.object(bench.importlib.util,'find_spec',return_value=None),self.assertRaises(RuntimeError):
                bench.runtime()
        bench.launchers()
        # Parse only. Do not import or execute any part of the hardware launcher.
        module=ast.parse((bench.ROOT/'tools/flash_boards.py').read_text('utf8'))
        main=next(f for f in module.body if isinstance(f,ast.FunctionDef) and f.name=='main')
        options={n.args[0].value:{k.arg:k.value for k in n.keywords} for n in ast.walk(main)
                 if isinstance(n,ast.Call) and getattr(n.func,'attr',None)=='add_argument'}
        self.assertEqual(options['files']['nargs'].value,'*')
        self.assertEqual(options['--check']['action'].value,'store_true')
        for name in ('--version','--ats-sha256','--uma-sha256'):self.assertIn(name,options)
        for name,value in zip(('--port','--at','--log'),('COM4','COM5','COM6')):
            self.assertEqual(options[name]['default'].value,value)
        self.assertEqual(options['--uma-root']['default'].id,'UMA_ROOT')


def simulate_install(test,root,mod,at,acquire,fault=None):
    """Isolated temporary path, synthetic check only. No flash receipt is written."""
    out,history=layout(root)
    old=history/'FLASH_19991231_235959_000000'
    old.mkdir()
    (old/'session.log').write_text('SIMULATION V2.0.11 SHA256='+'1'*64+'\nOFFLINE PASS: simulation')
    (out/'evidence').mkdir()
    for name in (bench.A,bench.U,'evidence/launch.sha256'):
        shutil.copyfile(bench.OUT/name,out/name)
    lock=out/'logs/L30.install'
    dest=out/'logs/L30_01'
    args=argparse.Namespace(install_run=True,recover=False,audit_recovery=False)
    board=bench.board
    board.load_uma.return_value=mod
    board.verify_atf.side_effect=bench.packages.verify_atf
    mod.validate.side_effect=bench.packages.validate
    mod.uart.return_value=contextlib.nullcontext(at)
    seen=[]
    def child(argv,check,cwd):
        test.assertTrue(lock.is_file() and check and cwd==root)
        test.assertFalse(dest.exists())
        first=not seen
        expected=[str(bench.SDK),'-B','-X','utf8',str(root/'tools/flash_boards.py'),
                  str(out/bench.A),str(out/bench.U),'--ats-sha256',bench.PIN[bench.A],
                  '--uma-sha256',bench.PIN[bench.U],'--version',bench.VERSION]
        test.assertEqual(argv,expected+(['--check'] if first else []))
        trace=history/('FLASH_20000101_00000%d_000000'%len(seen))
        seen.append(trace)
        if fault=='check_missing':return
        trace.mkdir()
        if first:
            (trace/'UMA503').mkdir()
            (trace/'probe.log').touch()
            (trace/'session.log').write_text(
                'SIMULATION ONLY\n%s SHA256=%s Version=%s COM4\n%s SHA256=%s\n'
                'CHECK PASS: package and UART checks only. No reboot, eject or download\n'%(
                    bench.A,bench.PIN[bench.A],'wrong' if fault=='wrong_version' else bench.VERSION,
                    bench.U,bench.PIN[bench.U]),encoding='utf8')
            if fault=='two_checks':(history/'FLASH_20000101_000000_000001').mkdir()
            if fault=='check_write':(trace/'UMA503/adownload.log').touch()
        elif fault=='partial':
            raise RuntimeError('simulated interruption')
        elif fault=='two_writes':
            (history/'FLASH_20000101_000001_000001').mkdir()
    def preflight(adapter):
        test.assertTrue(lock.is_file())
        test.assertIs(adapter,mod)
        if len(seen)==1:
            if fault=='changed_lock':lock.write_text('changed')
            if fault=='new_log':(out/'logs/partial.log').touch()
            if fault=='changed_check':(seen[0]/'session.log').write_text('interrupted')
    receipt=bench.receipt if fault=='empty_receipt' else Mock()
    with contextlib.ExitStack() as stack:
        for obj,key,value in [(bench,'ROOT',root),(bench,'OUT',out),(bench,'board',board),
                              (bench,'preflight',Mock(side_effect=preflight)),(bench,'receipt',receipt),
                              (bench.subprocess,'run',child),(bench.subprocess,'Popen',Mock(side_effect=AssertionError)),
                              (capture,'capture',acquire)]:
            stack.enter_context(patch.object(obj,key,value))
        spec=bench.importlib.util.find_spec('serial')
        stack.enter_context(patch.dict(sys.modules,{'flash_boards':board,'serial':None}))
        stack.enter_context(patch.object(bench.importlib.util,'find_spec',return_value=spec))
        if Path(sys.executable)!=bench.SDK:stack.enter_context(patch.object(bench,'runtime'))
        if fault:
            with test.assertRaises((RuntimeError,OSError)):bench.controlled(args)
            test.assertTrue(lock.is_file())
            test.assertFalse(dest.exists() or (out/'logs/L30.receipt').exists())
            with test.assertRaises(RuntimeError):bench.controlled(args)
            test.assertEqual(len(seen),2 if fault in ('partial','two_writes','empty_receipt') else 1)
            acquire.assert_not_called()
            mod.uart.assert_not_called()
            test.assertFalse(bench.subprocess.Popen.called)
            return
        test.assertEqual(bench.controlled(args),0)
        test.assertEqual(len(seen),2)
        test.assertEqual(bench.preflight.call_count,3)
        test.assertGreaterEqual(bench.receipt.call_count,5)
        test.assertEqual((out/'logs/L30.receipt').read_text(),seen[-1].name)
        with test.assertRaises(RuntimeError):bench.controlled(args)
        test.assertEqual(len(seen),2)
        test.assertEqual(bench.preflight.call_count,3)
        test.assertFalse(bench.subprocess.Popen.called)
    with test.assertRaises(OSError):bench.receipt(None,seen[-1])
    test.assertTrue((dest/'start.reserved').is_file())
    raw={s:(dest/analyze.FILES[s]).read_bytes() for s in 'AU'}
    analyze.inventory(dest)
    times=analyze.acquisition(dest,raw)
    test.assertGreaterEqual(times['tail_ns'],10**10)
    test.assertEqual(analyze.analyze(raw,controlled=True,source=dest)[0],'PASS')
    with zipfile.ZipFile(dest/(analyze.LABEL+'_LOGS.zip')) as archive:
        test.assertIsNone(archive.testzip())
        test.assertFalse({'pre_A.log','pre_U.log'} & set(archive.namelist()))
        for name in archive.namelist():test.assertEqual(archive.read(name),(dest/name).read_bytes())
        test.assertEqual(len(archive.read('cases.csv').splitlines()),33)
    print('SIMULATION ONLY L30_01 26 logs, SDK argv check + install, receipt mocked, '
          'dual END/IDLE 32/32, tail_ns=%d, ZIP verified, repeat blocked'%times['tail_ns'],file=sys.stderr)


def simulate_recovery(test,root,mod,at,acquire,prior):
    out=rehearsal_layout(root)
    dest=out/'logs/L30_03'
    with patch.object(sys,'argv',[bench.__file__,'--recover-03']):
        args=bench.arguments()
    test.assertTrue(args.recover)
    test.assertFalse(args.install_run or args.audit_recovery)
    board=bench.board
    board.load_uma.return_value=mod
    board.verify_atf.side_effect=bench.packages.verify_atf
    mod.validate.side_effect=bench.packages.validate
    mod.uart.return_value=contextlib.nullcontext(at)
    with contextlib.ExitStack() as stack:
        forbidden=Mock(side_effect=AssertionError('no launcher or downloads'))
        for obj,key,val in [(bench,'OUT',out),(bench,'board',board),(bench,'preflight',Mock()),
                            (bench,'flash',forbidden),(bench.subprocess,'Popen',forbidden),
                            (capture,'capture',acquire)]:
            stack.enter_context(patch.object(obj,key,val))
        spec=bench.importlib.util.find_spec('serial')
        stack.enter_context(patch.dict(sys.modules,{'flash_boards':board,'serial':None}))
        stack.enter_context(patch.object(bench.importlib.util,'find_spec',return_value=spec))
        if Path(sys.executable)!=bench.SDK:stack.enter_context(patch.object(bench,'runtime'))
        test.assertEqual(bench.controlled(args),0)
        with test.assertRaises(RuntimeError):bench.controlled(args)
        with test.assertRaises(RuntimeError):bench.interrupted(True)
        forbidden.assert_not_called()
        bench.preflight.assert_called_once_with(mod)
        mod.uart.assert_called_once_with('COM5')
    raw={s:(dest/analyze.FILES[s]).read_bytes() for s in 'AU'}
    for side in 'AU':test.assertEqual((dest/('pre_'+side+'.log')).read_bytes(),prior[side])
    analyze.inventory(dest)
    times=analyze.acquisition(dest,raw)
    test.assertEqual(times['echo_offset'],raw['A'].index(b'app p4echobench a['))
    test.assertIn(b'[bat_drv][I][589]',raw['A'])
    test.assertGreaterEqual(times['tail_ns'],10**10)
    test.assertEqual(analyze.analyze(raw,controlled=True,source=dest)[0],'PASS')
    with zipfile.ZipFile(dest/(analyze.LABEL+'_LOGS.zip')) as archive:
        test.assertIsNone(archive.testzip())
        test.assertFalse({'pre_A.log','pre_U.log'} & set(archive.namelist()))
        test.assertEqual(len(archive.read('cases.csv').splitlines()),33)
        for name in archive.namelist():test.assertEqual(archive.read(name),(dest/name).read_bytes())
    print('SIMULATION ONLY L30_03 pre_A/U full %d/%d bytes, real prior segments + readback, hardware mocked, no flash, '%(len(prior['A']),len(prior['U']))+
          'one all, dual END/IDLE 32/32, tail_ns=%d ZIP PASS repeat refused'%times['tail_ns'],file=sys.stderr)


class Controlled(unittest.TestCase):
    def test_adapters(self):
        mod=Mock()
        def port(name,vid,pid,channel,serial):
            return Mock(device=name,vid=vid,pid=pid,description=channel,serial_number=serial)
        a=port('COM4',0x403,0x6001,'A','ats')
        at=port('COM5',0x1a86,0x55d2,'SERIAL-B','uma')
        log=port('COM6',0x1a86,0x55d2,'SERIAL-A','uma')
        mod.list_ports.comports.return_value=[a,at,log]
        with patch.object(bench,'digest',side_effect=lambda data:{
                b'ats':'9f4eedb6f1d8391b13681ce16a494fef7b5f9ea20e830e1013d2d1d5e17457a6',
                b'uma':'4698818b5024cc0f9809f605dfd0495541173a0823beb70a9166127671dde964'
                }.get(data,'unknown')):
            bench.adapters(mod)
            for obj,key,bad in ((at,'description','SERIAL-A'),(log,'serial_number','other'),(a,'pid',0)):
                with patch.object(obj,key,bad),self.assertRaises(RuntimeError):bench.adapters(mod)
            mod.list_ports.comports.return_value.append(log)
            with self.assertRaises(RuntimeError):bench.adapters(mod)

    def test_locations(self):
        ats = bench.board.ats
        node = ats.MASS_STORAGE_USB_PREFIX+'\\TEST'
        for devices, pinned in [({node}, set()), ({ats.ADFU_USB_PREFIX+'TEST'}, set()),
                                ({node, node+'2'}, {node})]:
            with patch.object(ats, 'actions_usb_devices', side_effect=[devices, pinned]), \
                    patch.object(ats, 'eject_mass_storage') as eject:
                with self.assertRaises(RuntimeError):
                    bench.storage()
                eject.assert_not_called()

    def test_controlled_capture(self):
        replay=('resume01','resume02','resume01split','resume02split')
        success=('', 'rom', 'flap', 'direct_rom','install')+replay
        for fault in success+('model','busy','veto','wrong_boot','no_drop','changed','active','firmware',
                             'moved','foreign_rom','two_rom','two_normal','both','stuck','unstable',
                             'lost','wrong_model','prior_all','fault_before','late_fault','extra_status',
                             'no_ready','no_marker','bad_guard','rogue_cmd','bad_reboot','bad_status','changed_control','late_storage_fault',
                             'extra_pre','partial_pre','unrequested','foreign_pre','continuous','short_tx',
                             'wrong_reset_status','extra_after','fake_gap','broken_all','duplicate_all'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()):
                d = Path(tmp)
                raw = streams()
                case='L30_01' if fault.startswith('resume01') else 'L30_02'
                prior={side:(bench.OUT/'logs'/case/('pre_'+side+'.log')).read_bytes() for side in 'AU'}
                second=(bench.OUT/'logs/L30_02/pre_A.log').read_bytes()
                burst=second[662:845]
                split=fault.endswith('split')
                if fault in replay:
                    raw=replace(raw,'A',b'dbg reboot',b'dbg re'+burst+b'boot')
                if fault=='bad_reboot':raw=replace(raw,'A',b'dbg reboot',b'dbg reboot adfu')
                if fault == 'wrong_boot':
                    raw = replace(raw, 'U', b'build=', b'build=x')
                if fault == 'firmware':
                    raw = replace(raw, 'A', b'P4V214 CASE', b'P4V214 FAULT')
                if fault=='no_ready':raw=replace(raw,'U',b'P4V214 READY',b'missing')
                if fault=='no_marker':raw=replace(raw,'U',b'SPI DMA READY',b'missing')
                clock, events = [0.0], []
                def advance(dt):
                    clock[0] += max(.01 if split else .05, dt)

                class Port(contextlib.AbstractContextManager):
                    def __init__(self, side):
                        self.side = side
                        self.buf = b''
                        self.tx = bytearray()
                        self.reads = 0
                        self.start, token, rest = raw[side].partition(b'app p4echobench all' if side=='A' else b'SPI BOOT SYNC PASS')
                        self.rest = token+rest

                    def __exit__(self, *args):
                        pass

                    @property
                    def in_waiting(self):
                        return len(self.buf)

                    def read(self, n):
                        if self.side=='A' and fault=='continuous':return b'[BTC] .-^12-6-24\r\n'
                        if split and self.buf:
                            self.reads+=1
                            if self.reads%7==0:return b''
                            n=min(n,47 if not gate.sent else 251)
                            # Force reads ending at the idle token, CR, LF and inside SGR.
                            for suffix in (b'P4V214 ',b'fatal=0',b'fatal=0\r',b'fatal=0\r\n',b'\x1b[1;',b'\x1b[m'):
                                i=self.buf.find(suffix)
                                if i>=0:n=min(n,i+len(suffix))
                            if self.buf.startswith((b'\r',b'\n',b'\x1b')):n=1
                        chunk, self.buf = self.buf[:n], self.buf[n:]
                        return chunk

                    def write(self, data):
                        self_test.assertEqual(self.side,'A')
                        self_test.assertTrue(0<len(data)<=4)
                        if fault=='short_tx':return len(data)-1
                        self.tx.extend(data)
                        if self.tx.endswith(b'\r'):
                            send(self,bytes(self.tx))
                            self.tx.clear()
                        return len(data)

                    def flush(self):
                        self_test.assertFalse(self.tx)

                self_test=self
                a, u = Port('A'), Port('U')
                cut=prior['A'].index(b'app p4echobench')
                if fault in replay:
                    a.buf=prior['A'][:cut]
                    u.buf=prior['U'][:len(prior['U'])//2]
                if fault=='unrequested':a.buf=second
                if fault=='foreign_pre':a.buf=b'P4V214 READY A wrong !\r\n'
                if fault=='prior_all':a.buf=b'app p4echobench all\r\n'
                ports = {PORTS['A']: a, PORTS['U']: u}
                def send(p, data):
                    self.assertIs(p, a)
                    events.append(data)
                    if data == bench.STATUS:
                        busy = fault == ('active' if events.count(data) == 2 else 'busy')
                        if fault in replay:
                            if events.count(data)==1:
                                a.buf+=prior['A'][cut:]
                                u.buf+=prior['U'][len(prior['U'])//2:]
                            else:
                                a.buf+=second
                        elif fault=='fake_gap':
                            a.buf+=second.replace(b'current:71ma',b'current:all')
                        elif fault=='partial_pre':
                            a.buf+=second[:895]
                        elif fault=='extra_pre':
                            a.buf+=second+second
                        else:
                            a.buf+=b'app p4echobench status\r\n'+(b'L30 active=1' if busy else bench.IDLE)+b'\r\n'
                        if events.count(data)==2:
                            if fault=='wrong_reset_status':a.buf+=second
                            if fault=='late_fault':u.buf+=b'P4V214 FAULT U !'
                            if fault=='bad_status':a.buf=a.buf.replace(b'status',b'statu')
                            if fault=='rogue_cmd':a.buf+=b'app p4echobench all\r\n'
                            if fault=='extra_status':a.buf+=bench.IDLE+b'\r\n'
                    elif data == b'dbg reboot\r':
                        nodes.add('test')
                        a.buf += a.start
                        if fault=='fault_before':a.buf+=b'HardFault'
                    elif data == START:
                        if fault in replay:a.buf+=a.rest.replace(b' all\r\n',b' a'+burst+b'll\r\n')
                        elif fault=='broken_all':a.buf+=a.rest.replace(b' all\r\n',b' al\r\n')
                        elif fault=='duplicate_all':a.buf+=b'app p4echobench all\r\n'+a.rest
                        else:a.buf+=a.rest
                        u.buf += u.rest

                def reset(cmd):
                    events.append(cmd)
                    u.buf += u.start
                    return len(cmd)

                mod, at = Mock(), Mock()
                at.write.side_effect = reset
                mod.query.return_value = fault != 'model'
                if fault=='wrong_model':mod.query.side_effect=[True,False]
                mod.single_location.return_value = bench.LOCATION
                def usb(prefix):
                    elapsed=clock[0]-getattr(gate,'reboot_time',clock[0])
                    transient=(fault in ('rom','direct_rom','install')+replay and elapsed<2 or
                               fault=='flap' and 14<elapsed<15 or fault=='stuck')
                    if prefix==mod.ROM:
                        if not at.write.called:return {}
                        if fault=='direct_rom' or b'dbg reboot\r' in events:
                            if fault=='foreign_rom':return {'rom':'wrong'}
                            if fault=='two_rom':return {'r':bench.LOCATION,'s':bench.LOCATION}
                            if transient or fault=='both':return {'rom':bench.LOCATION}
                        return {}
                    if at.write.called and b'dbg reboot\r' not in events and fault!='no_drop':return {}
                    if at.write.called and fault=='changed':return {'other':bench.LOCATION}
                    if at.write.called:
                        if fault=='moved':return {'pinned':'wrong'}
                        if fault=='two_normal':return {'pinned':bench.LOCATION,'more':bench.LOCATION}
                        if transient or fault in ('two_rom','foreign_rom') or fault=='unstable' and int(elapsed)%2:return {}
                        if fault=='lost' and gate.stable:return {}
                    return {'pinned':bench.LOCATION}
                mod.usb.side_effect=usb
                def guard():
                    if fault=='bad_guard':raise RuntimeError('guard')
                    if fault=='changed_control' and getattr(gate,'storage_verified',False):
                        (d/'control.log').write_text('unknown')
                def storage():
                    if getattr(gate,'checked_storage',False):
                        if fault=='extra_after':a.buf+=second
                        if fault in replay:a.buf+=b'[bat_drv][I][122]: current avg: 72ma\r\n'
                        if fault=='late_storage_fault':a.buf+=b'HardFault\r\n'
                    return set(nodes)
                gate = bench.Gate(mod, at, d,guard)
                nodes = set() if fault in replay and case=='L30_02' else {'test'}
                def eject(_):
                    if fault == 'veto':
                        raise RuntimeError()
                    nodes.clear()
                with patch.object(bench,'adapters'), patch.object(bench, 'storage', storage), \
                        patch.object(bench.board.ats, 'eject_mass_storage', eject), \
                        patch.object(bench.time, 'monotonic', lambda: clock[0]), \
                        patch.object(bench.time, 'monotonic_ns', lambda: int(clock[0]*1e9)), \
                        patch.object(bench.time, 'sleep', advance):
                    if fault in ('install',)+replay:
                        original=capture.capture
                        def acquire(folder,channels,**kw):
                            nonlocal gate
                            gate=kw['gate']
                            self.assertEqual(folder.name,'L30_03' if fault in replay else 'L30_01')
                            return original(folder,channels,lambda *args:ports[args],lambda:clock[0],
                                            advance,kw['key'],gate)
                        if fault in replay:simulate_recovery(self,d.resolve(),mod,at,acquire,prior)
                        else:simulate_install(self,d.resolve(),mod,at,acquire)
                        self.assertEqual(events,[bench.STATUS,b'AT+CFUN=1,1\r\n',b'dbg reboot\r',bench.STATUS,START])
                        continue
                    gate.note('receipts '+recovery.TRACE)
                    gate.note(recovery.SOURCE)
                    result = capture.capture(d, PORTS, lambda *args: ports[args], lambda: clock[0],
                                             advance, lambda: '', gate)
                if fault in success:
                    logs={s:(d/analyze.FILES[s]).read_bytes() for s in 'AU'}
                    analyze.inventory(d)
                    analyze.acquisition(d,logs)
                    control=d/'control.log'
                    text=control.read_text()
                    if fault=='flap':self.assertGreaterEqual(gate.last_sample-gate.reboot_time,18)
                    for before,after in [('stable_ms=','stable_ms=0 '),(recovery.BOTH,'wrong'),
                                         ('pre status offset=', 'pre status offset=999'),
                                         ('fresh idle complete end=', 'fresh idle complete end=99'),
                                         ('all offset=', 'all offset=99'),
                                         ('V7 USB disconnected','missing'),('single all reserved','missing')]:
                        control.write_text(text.replace(before,after))
                        with self.assertRaises(analyze.Incomplete):analyze.acquisition(d,logs)
                    control.write_text(text)
                    with patch.object(sys,'argv',[analyze.__file__,tmp]), self.assertRaises(SystemExit) as status:
                        runpy.run_path(analyze.__file__,run_name='__main__')
                    self.assertEqual(status.exception.code,0)
                    self.assertEqual(analyze.analyze(logs,d,controlled=True)[0],'PASS')
                    marks=(d/'timing.csv').read_text().splitlines(True)
                    (d/'timing.csv').write_text(''.join(marks[:-1]))
                    with self.assertRaises(analyze.Incomplete):analyze.inventory(d)
                    self.assertEqual(analyze.analyze(logs,d,controlled=True)[0],'INCOMPLETE')
                if fault not in ('prior_all','foreign_pre'):mod.query.assert_called_with(at, b'AT+CGMM', b'UMA503-V7')
                self.assertEqual(result, 'PASS' if fault in success else 'INCOMPLETE',(d/'RESULT.md').read_text('utf8'))
                self.assertEqual(events.count(START), int(fault in success+('firmware','duplicate_all','broken_all')))
                if fault in ('model', 'busy', 'veto','prior_all','extra_pre','partial_pre','unrequested','foreign_pre','continuous','short_tx','fake_gap'):
                    at.write.assert_not_called()
                    self.assertNotIn(b'dbg reboot\r', events)
                else:
                    at.write.assert_called_once_with(b'AT+CFUN=1,1\r\n')
                    self.assertEqual(events.count(b'dbg reboot\r'), int(fault not in ('no_drop','wrong_boot')))
                if fault in success:
                    self.assertEqual(events, [bench.STATUS, b'AT+CFUN=1,1\r\n', b'dbg reboot\r',
                                              bench.STATUS, START])
                    with self.assertRaises(RuntimeError):
                        gate.send(a, START)


if __name__ == '__main__':
    unittest.main(verbosity=2)
