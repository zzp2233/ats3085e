"""Future L42 single-shot acquisition. Requires the desk-verified pair and physical receipts."""
import argparse
import hashlib
import json
import re
import sys
import time
import zipfile
from contextlib import ExitStack
from pathlib import Path

from board_prepare import flash_boards
from board_state import PRIVATE
from l42_audit import CANDIDATE_SHA, L42, ROUND, digest, inspect, require
from l42_trace import report, safe_line

R10_ZIP = '08ca46ec8e012bca67804917164c80a956ad8bf031f76aaa5bfee1697c9254ad'
R10_ELF = '894049acfe280ccebf82c404583c1ac4e1d06fe44de5ef7b89ac18d5d6fc22ec'
R10_APP = '866b0fbe1aa367f0a4ba627c8b9715684ecbdc049f21fa81eef59b4ef755d801'


def peer_install(folder, app):
    vendor = flash_boards.load_uma(flash_boards.UMA_ROOT)
    session = [re.sub(r'^\d{2}:\d{2}:\d{2}\.\d{6} ', '', line)
               for line in (folder/'session.log').read_text(encoding='utf-8').splitlines()]
    location = 'Port_#0013.Hub_#0001'
    ports = [m[1] for line in session for m in [re.fullmatch(r'ASR ROM (COM[0-9]+) at '+location,line)] if m]
    require(len(ports) == 1 and 'USB '+location+', AT=COM5, log=COM6' in session and
            any(s.endswith(' SHA256='+R10_ZIP) for s in session) and
            f'APP_ONLY app.bin bytes={len(app)} SHA256={R10_APP}' in session and
            'adownload rc=0' in session and 'PASS: APP_ONLY download and reboot' in session,
            'same-port R10 writer session')
    vendor.check_receipt((folder/'adownload.log').read_bytes(), ports[0])
    boot = (folder/'COM6.log').read_bytes()
    boot = boot[max(0,boot.rfind(b'Starting AROM'),boot.rfind(b'SW_RESET')):]
    require(all(mark in boot for mark in [b'Q217 SYNTHETIC ONLY R10', *vendor.boot_markers(app)]),
            'independent R10 diagnostic UART boot')


def check_pair(receipt, package, elf):
    r = json.loads(receipt.read_text(encoding='utf-8-sig'))
    require(r['round'] == 'P4_V2_0/V2.0.20/L42' and r['w52_package'] == CANDIDATE_SHA and
            r['w52_readback'] == L42.payloads[0x24000] and r['w52_version'] == '1.00_2612282150',
            'L42 W52 installation receipt')
    require(r['r10_profile'] == 'TRACE_ONLY_NETWORK_DISABLED' and
            r['r10_package'] == digest(package) == R10_ZIP and
            r['r10_elf'] == digest(elf) == R10_ELF, 'R10 build handover')
    image = elf.read_bytes()
    require(all(text in image for text in (b'Q217 SYNTHETIC ONLY R10', b'Q217 PARTIAL tid=%u slot=%u',
                b'Q217 NEXT pre_rx=%08X pre_tx=%08X', b'Q217_PREFILL', b'Q217_TIMEOUT')),
            'R10 trace format differs from the reviewed interface')
    with zipfile.ZipFile(package) as z:
        require(z.namelist().count('app.bin') == 1, 'ambiguous R10 APP')
        app = z.read('app.bin')
        require(hashlib.sha256(app).hexdigest() == r['r10_app'] == R10_APP, 'R10 APP digest')
    peer_install(PRIVATE/'L42/r10-diag', app)
    require(digest(PRIVATE/'L42/ats-diag-readback/physical-app.bin') == r['w52_readback'],
            'complete W52 physical readback')
    require(all(r[k] is True for k in ('pair_reviewed', 'fat_verified', 'nvram_tail_verified')),
            'same-installation preservation and pair receipts required')
    return r


def acquire(r, out, before_post=None):
    import serial
    from serial.tools.list_ports import comports

    ports = {p.device: p for p in comports()}
    for n in (4,5,6):
        key = 'COM%d'%n
        info = ports.get(key)
        require(info is not None and info.hwid and info.hwid != 'n/a', key+' device unavailable')
        binding = hashlib.sha256((info.hwid+'\n'+(info.location or '')).encode()).hexdigest()
        require(binding == r[key+'_binding'], key+' physical binding mismatch')
    with ExitStack() as stack:
        uart, log, pending = {}, {}, {4:b'',6:b''}
        sent = stack.enter_context((out/'commands.tsv').open('x',encoding='ascii',buffering=1))
        # Only whitelisted observations go to disk. Raw command windows stay in memory.
        raw = {4:bytearray(),6:bytearray()}
        for n, baud in ((4,2000000),(6,115200)):
            log[n] = stack.enter_context((out/f'COM{n}.tsv').open('xb'))
            p = serial.Serial(None,baudrate=baud,timeout=0,write_timeout=2)
            p.dtr = p.rts = False
            p.port = f'COM{n}'
            uart[n] = stack.enter_context(p)

        def pump():
            for n,p in uart.items():
                b = p.read(p.in_waiting or 1)
                if not b:
                    continue
                raw[n].extend(b)
                if len(raw[n]) > 262144:
                    del raw[n][:-131072]
                rows = (pending[n]+b).split(b'\n')
                pending[n] = rows.pop()[-8192:]
                for row in rows:
                    value = safe_line(row)
                    if value:
                        log[n].write(str(time.monotonic_ns()).encode()+b'\t'+value+b'\n')
                log[n].flush()
            time.sleep(.003)

        def wait(fn, seconds):
            end = time.monotonic()+seconds
            while time.monotonic() < end:
                pump()
                if fn():
                    return True
            return False

        def send(cmd):
            raw[4].clear()
            wire = cmd+b'\r'
            print(time.monotonic_ns(), 'COM4', 'attempt', cmd.decode('ascii'), sep='\t',file=sent)
            require(uart[4].write(wire) == len(wire), 'incomplete UART send')
            print(time.monotonic_ns(), 'COM4', 'written', cmd.decode('ascii'), sep='\t',file=sent)

        def shell(cmd, pattern, seconds):
            send(cmd)
            return wait(lambda: re.search(pattern+rb'[\s\S]*?uart:~\$',raw[4]), seconds)

        require(shell(b'app -h',rb'\bp4quiet\s+:',8), 'diagnostic shell entry')
        # Same one-shot cold-peer preparation as the accepted L31_16 trial.
        # COM6 is already recording. COM5 is used only for the checked normal restart.
        vendor = flash_boards.load_uma(flash_boards.UMA_ROOT)
        require(vendor.usb_state('Port_#0013.Hub_#0001') == 'normal', 'normal R10 USB')
        with vendor.uart('COM5') as at:
            require(vendor.query(at,b'AT+CGMM',b'UMA503-V7') and
                    vendor.query(at,b'AT+CFUN=?',b'+CFUN: (0,1,4,5,6),(0-1)'), 'R10 restart capability')
            uart[6].reset_input_buffer()
            raw[6].clear()
            pending[6] = b''
            restart = b'AT+CFUN=1,1\r\n'
            require(at.write(restart) == len(restart), 'short R10 restart command')
            at.flush()
        require(wait(lambda: all(s in raw[6] for s in (b'Q217 SYNTHETIC ONLY R10', b'SPI BOOT SYNC V2 ready')),
                     90), 'fresh diagnostic R10 boot')
        require(shell(b'app p4quiet clear',rb'',8), 'clear RAM trace')
        # No earlier attempt in these logs may contribute a frame or a terminal.
        require(not any(marker in raw[6] for marker in (b'Q217 BEGIN',b'Q217 PARTIAL',b'SPI HTTPS QUIET')),
                'prior traffic on this boot')
        if before_post is not None:
            before_post()
        send(b'app p4quiet http-post')
        terminal = wait(lambda: re.search(rb'QT RESULT [^\r\n]+ret=-?\d+[\s\S]*?uart:~\$',raw[4]), 150)
        if terminal:
            # Show once even for a failing POST or a short ATS trace.
            require(shell(b'app p4quiet show',rb'QT END',25), 'ATS show incomplete')
            with (out/'registers.tsv').open('xb') as regs:
                for addr in (b'40001028',b'400680f0'):
                    pattern = addr+rb':\s*([0-9a-fA-F]{8})\b'
                    require(shell(b'dbg mdw '+addr+b' 1',pattern,6),'register readback')
                    values = re.findall(pattern,raw[4])
                    require(len(values)==1,'ambiguous register readback')
                    regs.write(addr+b'\t'+values[0]+b'\n')
        # A bounded drain also collects the deferred R10 report when Q217 END is absent.
        wait(lambda: False, 5)
        require(terminal, 'POST terminal missing')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt', type=Path, required=True)
    p.add_argument('--r10-zip', type=Path, required=True)
    p.add_argument('--r10-elf', type=Path, required=True)
    args = p.parse_args()
    receipt = check_pair(args.receipt,args.r10_zip,args.r10_elf)
    # Desktop already expanded these exact two packages with Production.Preprocess.
    inspect()
    out = ROUND/'single-shot'
    out.mkdir(exist_ok=False)
    (out/'pair.sha256').write_text(digest(args.receipt)+'\n',encoding='ascii')
    try:
        acquire(receipt,out)
    except Exception as exc:
        # Avoid echoing transport exception text that could contain device identity.
        (out/'acquisition.failed').write_text(type(exc).__name__+'\n', encoding='ascii')
        raise SystemExit('Acquisition stopped. Retain single-shot and both UART files.')
    finally:
        if all((out/f'COM{n}.tsv').exists() for n in (4,6)):
            result = report(out)
            if (out/'acquisition.failed').exists():
                result['outcome'] = 'FAIL_OR_INCOMPLETE'
                result['gaps'].append('acquisition stopped')
            (out/'result.json').write_text(json.dumps(result,indent=2),encoding='ascii')
    sys.exit(bool(result['gaps']))
