"""Recover the original accepted R10 at the pinned ROM after the first write receipt."""
import subprocess
import time
import sys
from types import SimpleNamespace

from flash import ATS, ATS_SHA, FLASH, UMA, UMA_SHA, check, flash503 as u, idle, lock, install_ats
from bench import LOCATION, FW_VERSION, prep


def finish_console(proc):
    """Flush the vendor stdout via Ctrl+C in the writer's dedicated console."""
    script = '''
import ctypes as c, os, sys
from time import sleep
k=c.windll.kernel32
pid=int(sys.argv[1])
k.FreeConsole()
assert k.AttachConsole(pid)
ids=(c.c_uint32*16)()
n=k.GetConsoleProcessList(ids,16)
assert set(ids[:n])=={pid,os.getpid()}
assert k.SetConsoleCtrlHandler(None,True) and k.GenerateConsoleCtrlEvent(0,0)
sleep(.2)
'''
    subprocess.run([sys.executable,'-B','-c',script,str(proc.pid)],check=True)
    proc.wait(timeout=12)

ORIGINAL_SHA = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
ORIGINAL = UMA.parents[2]/'V2.0.17/live/P4_V2_0_V2.0.17_DIAG_UMA503_R10_LIVE_APP_ONLY.zip'


def write_rom(path, digest, directory, trace):
    data = path.read_bytes()
    app = u.validate(data, digest)
    port = u.wait_rom(LOCATION)
    check(port=='COM7' and u.usb_state(LOCATION)=='ROM','ROM identity')
    idle()
    image = directory/'verified.zip'
    with image.open('xb') as f:
        f.write(data)
    lock(directory/'writer.lock',digest)
    log=bytearray()
    with (directory/'adownload.log').open('xb') as vendor, (directory/'COM6.log').open('xb') as stream:
        proc=subprocess.Popen([str(u.TOOL),'-p',port,'-s','115200','-r','-q',image.name],
            cwd=directory,stdout=vendor,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+100
        while proc.poll() is None:
            u.capture_uart(trace,stream,log)
            check(time.monotonic()<deadline,'vendor process pending; inspect writer before continuing')
        check(proc.returncode==0,'vendor exit')
        u.check_receipt((directory/'adownload.log').read_bytes(),port)
        print('APP_ONLY receipt verified',flush=True)
        return app, log


def execute():
    check(__debug__ and (FLASH/'UMA503.lock').read_text().strip()==UMA_SHA,'first flash lock')
    u.check_receipt((FLASH/'UMA503/adownload.log').read_bytes(),'COM7')
    check(u.usb_state(LOCATION)=='ROM','pinned ROM')
    out=FLASH/'R10_original_recovery'
    out.mkdir()
    with u.uart('COM5') as at,u.uart('COM6') as trace:
        check(not u.query(at,b'AT+CGMM',b'UMA503-V7'), 'AT already responding')
        app,log=write_rom(ORIGINAL,ORIGINAL_SHA,out,trace)
        with (out/'COM6.log').open('ab') as stream:
            u.confirm_boot(trace,at,stream,log,LOCATION,u.boot_markers(app),print)
    lock(out/'verified.pass',ORIGINAL_SHA)


if __name__=='__main__':
    if sys.argv[1:] == ['install-timing']:
        check((FLASH/'R10_original_recovery/verified.pass').read_text().strip()==ORIGINAL_SHA,'recovery receipt')
        check(prep.sha(ATS)==ATS_SHA and prep.sha(UMA)==UMA_SHA,'paired images')
        out=FLASH/'timing_after_recovery'
        out.mkdir(exist_ok=True)
        check(not list(out.iterdir()),'previous timing writer evidence exists')
        u.check_idle=idle
        check(u.preflight('COM5','COM6')==LOCATION,'pinned native USB')
        with u.uart('COM5') as at,u.uart('COM6') as trace:
            check(u.query(at,b'AT+CGMM',b'UMA503-V7') and
                  u.query(at,b'AT$MYDOWNLOAD=?',b'$MYDOWNLOAD: (0,1)'), 'model/download support')
            at.write(b'AT$MYDOWNLOAD=1\r\n')
            at.flush()
            check(u.wait_rom(LOCATION)=='COM7','ROM transition')
            check(u.usb_state(LOCATION)=='ROM','stable ROM')
            raw=UMA.read_bytes()
            app=u.validate(raw,UMA_SHA)
            (out/'verified.zip').write_bytes(raw)
            lock(out/'writer.lock',UMA_SHA)
            # The previous -q session stopped the engine before its scheduled
            # reboot reached the COM port. Keep this single-port upgrade open
            # until the reboot, model and application have been verified.
            with (out/'adownload.log').open('xb') as vendor,(out/'COM6.log').open('xb') as stream:
                si=subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow=0
                proc=subprocess.Popen([str(u.TOOL),'-p','COM7','-s','115200','-r','verified.zip'],
                    cwd=out,stdout=vendor,stderr=subprocess.STDOUT,startupinfo=si,
                    creationflags=subprocess.CREATE_NEW_CONSOLE)
                deadline=time.monotonic()+60
                log=bytearray()
                while True:
                    u.capture_uart(trace,stream,log)
                    receipt=(out/'adownload.log').read_bytes()
                    if all(tag in log for tag in u.boot_markers(app)) and u.usb_state(LOCATION)=='normal':
                        break
                    check(proc.poll() is None and time.monotonic()<deadline,'inspect vendor writer')
                check(u.query(at,b'AT+CGMM',b'UMA503-V7'),'post-write model')
                finish_console(proc)
                u.check_receipt((out/'adownload.log').read_bytes(),'COM7')
        lock(FLASH/'UMA503.pass',UMA_SHA)
        cfg=SimpleNamespace(firmware=ATS,sha256=ATS_SHA,version=FW_VERSION,
            actions_cli=prep.bench.DEFAULT_FLASH_CLI,port='COM4',baud=2000000,
            usb_location=prep.LOCATION,eject_udisk=True,log_dir=FLASH/'ATS3085E')
        install_ats(cfg)
    elif not sys.argv[1:]:
        execute()
    else:
        raise SystemExit('unexpected arguments')
