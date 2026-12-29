"""One-shot keyless dual-board fixture, or independently verified return to LIVE."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from clock_board import (ARC, ROOT, WORK, ORIGINAL_SHA, MARK, audit_journal, check_flash,
                         firmware, peer_ok, inventory, journal, volume, eject, ready, measure,
                         Capture, lock_once, require)
from loss_board import DIAG

CASES = [('1',4800,'b1f7b82c'),('2',9600,'f9b60936'),('16',76800,'67746a87'),
         ('full',3393986,'4d12f801')]
LOG = re.compile(rb'V219R (?:BEGIN run=\w+ mode=\w+|END run=\w+ rc=-?\d+ \w+|'
                 rb'ATS run=\w+ seq=\d+ bytes=\d+ crc=\w+ ms=\d+ rc=-?\d+ end=-?\d+|'
                 rb'UMA run=\w+ bytes=\d+ crc=\w+ PASS|RING rc=-?\d+ seq=\d+ bytes=\d+)|'
                 rb'SPI BOOT SYNC PASS tid=\d+|SPI [\w ]{1,32} ret=-?\d+|'
                 rb'(?:V219R|V219) ERR [\w= -]{1,100}')


def scope(label, mode):
    dest = ROOT/'.local/spi_scope'/label/mode
    cmd = ("import sys;sys.path.insert(0,'tools/p4_v220');import spi_scope as s;"
           "s.capture(s.Path(sys.argv[1]),'dl16:2127672634',25000000,1000)")
    proc = subprocess.Popen(['py','-3.9','-B','-c',cmd,str(dest)], stdout=subprocess.PIPE)
    event = proc.stdout.readline()
    require(event and json.loads(event)['event']=='armed', 'scope not armed')
    return proc


def trial(cap, path, number, label):
    mode,n,crc = CASES[number]
    folder = path/mode
    folder.mkdir()
    instrument = scope(label,mode) if mode in ('1','16') else None
    lock_once(folder/'once.lock', f'{label} memory {mode} {n} {crc}')
    idx = cap.send(4, b'p4219ring '+mode.encode())
    try:
        m,_,_ = cap.wait(4,idx,rb'V219R END run=([a-f0-9]{8}) rc=(-?\d+) (PASS|FAIL)',140)
        time.sleep(.8)
    finally:
        with (folder/'events.tsv').open('x',encoding='ascii') as f:
            for e in cap.lines[idx:]:
                if e.port not in (4,6):
                    continue
                for regex in [LOG, MARK, DIAG]:
                    hit = regex.search(e.data)
                    if hit:
                        print(e.ns,e.port,hit[0].decode(),sep='\t',file=f)
                        print(e.port,hit[0].decode(),flush=True)
                        break
        if instrument:
            require(instrument.wait(timeout=65)==0, 'capture failed')
    verify(cap,idx,m,folder,number)
    measure(cap,folder/'post.txt')


def verify(cap,idx,m,folder,number):
    mode,n,crc = CASES[number]
    run = m[1]
    require(m[2] == b'0' and m[3]==b'PASS', 'transfer failed')
    require(int(run,16) & 0xfff00003 == 0x21900000 + number, 'case id')
    cap.wait(4,idx,b'V219R BEGIN run='+run+b' mode='+mode.encode()+rb'\b',1)
    check = b' bytes=%d crc=%s' % (n,crc.encode())
    cap.wait(6,idx,b'V219R UMA run='+run+check+b' PASS',2)
    batches = (n+4799)//4800
    match,_,_ = cap.wait(4,idx,b'V219R ATS run='+run+b' seq=%d'%(batches+2)+check+
                         rb' ms=(\d+) rc=0 end=0',2)
    # A wake lock can take the system out of S2 during BOOT. Record that
    # transition separately and still require a return from HIGH_PERFORMANCE.
    cpu,_,_ = cap.wait(4,idx,rb'V219 CPU before=(70000000|93333333) enter=186666666 exit=186666666 after=(70000000|93333333) rc=0',2)
    if cpu[1]!=cpu[2]:
        lock_once(folder/'frequency-change.txt',cpu[0].decode())
    cap.wait(4,idx,rb'V219 READY grants=%d .* blocks=%d\b'%(5*batches+5,14*batches+10),2)
    require(not any(b'RX RECOVERY' in e.data or b'task suspended' in e.data
                    for e in cap.lines[idx:] if e.port==6),'peer fault')
    ms = int(match[1])
    lock_once(folder/'verified.pass',f'{run.decode()} bytes={n} crc={crc} ms={ms} Mbps={n*.008/ms:.4f}')


def run(pen, folder, sha, previous=69):
    label = f'L{pen}'
    restore = folder is None
    if restore:
        folder, sha = ROOT/'.local/resync01/w52', ORIGINAL_SHA
    path = (ARC if restore else ARC.parent/'V2.0.19') / label
    path.mkdir(exist_ok=True)
    fw = folder/'_firmware'
    reuse = not restore and not (path/'build.json').is_file()
    source = ARC/'L64' if restore else path.parent/'L73' if reuse else path
    info = firmware(73 if reuse else pen,source,fw)
    peer_ok(label+'-peer',sha)
    before = json.loads((WORK/f'L{previous}-media.json').read_text())
    log = (WORK/f'L{previous}.log').read_bytes()
    head = (WORK/f'L{previous}.head').read_bytes()
    audit_journal(log,head,'20261229033719')
    before['p4recov.log'] = hashlib.sha256(log).hexdigest()
    if reuse:
        require((source/'ats.pass').read_text().startswith(info['sha256']), 'prior install')
        with Capture() as cap:
            offset = cap.send(4,b'dbg reboot')
            cap.wait(4,offset,rb'fs \(/NOR:\) init success',40)
    dev,vol = volume()
    require(inventory(vol)==before,'FAT changed')
    eject(dev)
    time.sleep(1)
    with Capture() as cap:
        check_flash(cap,fw,head,WORK/(label+'-user.bin'))
        require(journal(cap)==log,'history changed')
        install = f'{info["sha256"]} {sha} journal={len(log)} FAT={len(before)}'
        lock_once(path/'installed.pass',install)
        if restore:
            tid = ready(cap)
            measure(cap,path/'resources.txt')
            require(journal(cap)==log,'journal after gate')
            lock_once(path/'verified.pass',install+f' paired {tid.decode()} LTE PASS')
            print('PASS L64 + R10 LIVE, paired full length, LTE, storage')
            return
        cap.at(b'AT+CGMM',rb'^UMA503-V7$')
        offset = cap.send(5,b'AT+CFUN=1,1')
        for marker in (b'V219R UMA MEMORY ONLY '+label.encode()+rb'\b',b'V219R UMA TABLE READY',
                       b'P4R10 RX precheck=32',b'SPI DMA READY',
                       b'SPI BOOT SYNC V2 ready'):
            cap.wait(6,offset,marker,55)
        boot = [m[0].decode() for e in cap.lines[offset:] if e.port==6 for m in
                [re.search(rb'V219R UMA MEMORY ONLY L\d+|P4TAB raw=\w+ alloc=\d+ begin=\w+ end=\w+ bytes=\d+ (?:PASS|FALLBACK|STOP)|'
                           rb'V219R UMA TABLE READY|P4R10 RX precheck=32|SPI DMA READY|SPI BOOT SYNC V2 ready',e.data)] if m]
        lock_once(path/'boot.txt','\n'.join(boot))
        require(any(s.endswith(' PASS') for s in boot), 'missing table self-test')
        measure(cap,path/'pre.txt')
        for i in range(len(CASES)):
            trial(cap,path,i,label)
        require(journal(cap)==log,'history changed after diagnostics')
        lock_once(path/'verified.pass',install+' memory 4/4')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('pen',type=int)
    cli.add_argument('--memory',type=Path)
    cli.add_argument('--peer-sha')
    cli.add_argument('--previous',type=int,default=69)
    args = cli.parse_args()
    if not __debug__ or args.pen<73 or bool(args.memory)!=bool(args.peer_sha):
        cli.error('new pen, assertions and matched arguments required')
    run(args.pen,args.memory,args.peer_sha,args.previous)
