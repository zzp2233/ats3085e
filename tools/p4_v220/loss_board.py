"""Controlled V220 board exercises after the protected timing series."""
import argparse
from datetime import datetime, timezone
import json
import os
import re
import time

from board_accept import eject, gate, page, prep, snapshot
from board_evidence import AUDIO_SHA, SIZE, audit_journal, require, ENTRY
from board_install import inventory, lock_once
from board_prepare import ARC, ROOT, digest, flash_boards
from board_state import Capture, journal
from board_network_recovery import registered, restore, set_function
from timed_series import WORK, registration
from live import EVIDENCE
import lifeiot_direct as api

RELEASE = ARC/'L57'
FOLDER = ROOT/'.local/loss01/w52/_firmware'
AUDIT = WORK/'loss'
CASES = {57: '20261229043821', 58: '20261229043822'}
DIAG = re.compile(rb'P4 STACK \w+ unused=\d+|SPI QUIET REARM ret=-?\d+ count=\d+ slot=\d+|'
                  rb'P4R7 IDLE reject=\w+ ret=-?\d+ rx_rem=\d+ tx_rem=\d+|'
                  rb'SPI DMA task suspended ret=-?\d+|SPI RX RECOVERY \w+|SPI HTTPS TLS ready method=PUT')


def volume():
    end = time.monotonic()+25
    while True:
        try:
            return prep.mounted()
        except RuntimeError:
            if time.monotonic() >= end:
                raise
            time.sleep(.3)


def verify_media(vol):
    before = inventory(WORK/'nor-before')
    before.update({x['file']: x['digest'] for x in registration()})
    actual = inventory(vol)
    log = (vol/'P4RECOV.LOG').read_bytes()
    require(log.startswith((WORK/'before-journal.bin').read_bytes()), 'log prefix')
    require(all(actual.get(k)==v for k,v in before.items() if k!='p4recov.log'), 'missing original file')
    require(all(re.fullmatch('p4220(57|58|59).jsn', k) and actual[k] == digest(AUDIT/k)
                for k in set(actual)-set(before)), 'unexpected volume changes')
    return log


def backup():
    AUDIT.mkdir(exist_ok=True)
    with Capture() as c:
        c.at(b'AT+CGMM',rb'^UMA503-V7$')
        log = journal(c)
        head = snapshot(c, AUDIT/'before-user.bin')[b'P4_RECOVERY_HEAD']
        audit_journal(log,head,'20261229033719')
        idx = c.send(4,b'dbg reboot')
        c.wait(4,idx,rb'fs \(/NOR:\) init success',40)
        dev,vol = volume()
        require(verify_media(vol)==log, 'host and device journal differ')
        (AUDIT/'before.log').write_bytes(log)
        (AUDIT/'before.head').write_bytes(head)
        (AUDIT/'original.json').write_text(json.dumps(inventory(vol)))
        eject(dev)
        print('verified history',len(log)//ENTRY.size)


def stage():
    info = json.loads((RELEASE/'build.json').read_bytes())
    require(digest(RELEASE/info['package'])==info['sha256'] and
            digest(FOLDER/'ota_firmware/app.bin')==info['payloads'][str(0x24000)],'firmware')
    flash_boards.verify_ats_log((WORK/'ats-L57/COM4.log').read_bytes(),info['version'])
    dev, vol = volume()
    require(inventory(vol) == json.loads((AUDIT/'original.json').read_bytes()), 'FAT changed')
    log = verify_media(vol)
    meta = json.loads((WORK/'nor-before/p4220d.jsn').read_bytes())
    require(meta['fileSize']==SIZE and meta['sha256']==AUDIO_SHA,'audio')
    for pen, rid in list(CASES.items())+[(59,datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S'))]:
        path = AUDIT/f'p4220{pen}.jsn'
        require(rid.encode() not in log and all(rid.encode() not in p.read_bytes() for p in vol.glob('*.jsn')),
                'already registered')
        data = json.dumps(dict(meta, localFileId=rid),separators=(',',':')).encode()
        with path.open('xb') as f:
            f.write(data)
        require(prep.mounted()==(dev,vol),'volume changed')
        with (vol/path.name).open('xb') as f:
            require(f.write(data)==len(data),'short input write')
            f.flush()
            os.fsync(f.fileno())
        require(path.read_bytes()==(vol/path.name).read_bytes(),'write mismatch')
    require(verify_media(vol)==log,'delivery journal')
    eject(dev)
    time.sleep(1)
    with Capture() as c:
        data = (FOLDER/'ota_firmware/app.bin').read_bytes()
        for off in [0,len(data)//1024*512,(len(data)-1)//512*512]:
            ex=data[off:off+512]
            require(page(c,0x24000+off)[:len(ex)]==ex,'installed APP')
        require(page(c,0x1000)+page(c,0x1200)==(FOLDER/'bin/param.bin').read_bytes(),'version')
        head=snapshot(c,AUDIT/'installed-user.bin')[b'P4_RECOVERY_HEAD']
        require(head==(AUDIT/'before.head').read_bytes(),'changed recovery anchor')
    lock_once(AUDIT/'ready.pass',info['sha256'])


def query(c, rid, dest):
    dev = c.at(b'AT+CGSN',rb'^"(\d{15})"$')[1].decode()
    obj = api.query_parts(dev,api.signing_key(ROOT/'.local/p4_local_direct/device_key.bin'),rid)
    res = obj.get('result') or {}
    row = dict(method='GET',status=obj.get('status'), state=res.get('syncStatus'),
               uploaded=res.get('uploadedBytes'),continuous=res.get('contiguousUploadedBytes'),
               absent='同步会话不存在' in str(obj))
    require(row['state'] in (None,'SYNCING','SYNC_SUCCESS','SYNC_FAILED') and
            all(v is None or type(v) is int for v in [row['uploaded'],row['continuous']]),'account data')
    with dest.open('x') as f:
        json.dump(row,f)
    print('ledger',row,flush=True)
    return row


def cold(cap):
    idx = cap.send(4, b'dbg reboot')
    cap.wait(4,idx,rb'fs \(/NOR:\) init success',40)
    dev,vol = volume()
    before = verify_media(vol)
    eject(dev)
    time.sleep(1)
    return before


def ready(cap):
    cap.at(b'AT+CGMM',rb'^UMA503-V7$')
    idx = cap.send(5,b'AT+CFUN=1,1')
    for marker in (b'P4R10 RX precheck=32',b'SPI DMA READY',b'SPI BOOT SYNC V2 ready'):
        cap.wait(6,idx,marker,55)
    return gate(cap)


def evidence(lines,rid,pen,path):
    with path.open('x',encoding='ascii') as out:
        for e in lines:
            m = EVIDENCE.search(e.data) or DIAG.search(e.data)
            if m:
                msg = re.sub(rb' id=(\d+)',lambda x: b' id='+(f'L{pen}'.encode()
                    if x[1]==rid.encode() else b'UNEXPECTED'),m[0])
                print(e.ns,e.port,msg.decode(),sep='\t',file=out)


def one(pen):
    require(pen in (57,58,59),'case')
    info = json.loads((RELEASE/'build.json').read_bytes())
    require((AUDIT/'ready.pass').read_text().strip()==info['sha256'],'not staged')
    path = ARC/f'L{pen}'
    path.mkdir(exist_ok=True)
    require(not (path/'once.lock').exists(),'already attempted')
    name = f'p4220{pen}.jsn'
    identity = AUDIT/name
    rid = json.loads(identity.read_bytes())['localFileId']
    require(rid == CASES.get(pen,rid) and re.fullmatch('[0-9]{14}',rid),'ID')
    with Capture() as cap:
        before = cold(cap) if pen!=57 else (AUDIT/'before.log').read_bytes()
        require(rid.encode() not in before,'not fresh')
        tid = ready(cap)
        print('PASS local',tid.decode(),flush=True)
        if pen==59:
            from board_network_recovery import rf_off_supported
            require(rf_off_supported(cap.at(b'AT+CFUN=?',rb'^\+CFUN:\s*\(([^)]+)\)')[1]),'radio')
        lock_once(path/'once.lock',' '.join([digest(identity),info['sha256'],tid.decode()]))
        offset = cap.send(4,f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{name}'.encode())
        print('once L',pen,flush=True)
        try:
            terminal = b'P4 FILE result id='+rid.encode()+rb' bytes=3393986 ret=-?\d+ (?:PASS|FAIL)'
            if pen==59:
                deadline = time.monotonic()+140
                while not any(e.port==6 and b'V218 A BODY0' in e.data for e in cap.lines[offset:]):
                    if any(e.port==4 and re.search(terminal,e.data) for e in cap.lines[offset:]):
                        break
                    require(time.monotonic()<deadline,'missing BODY0')
                    time.sleep(.1)
                else:
                    time.sleep(5)
                    require(not any(b'V218 A BODY1' in e.data for e in cap.lines[offset:]),'past body')
                    try:
                        set_function(cap,4)
                        cap.at(b'AT+CFUN?',rb'^\+CFUN:\s*4$')
                        cap.at(b'AT+CGATT?',rb'^\+CGATT:\s*0$')
                        lock_once(path/'detached.pass',str(time.monotonic_ns()))
                        time.sleep(12)
                    finally:
                        restore(cap)
                        lock_once(path/'attached.pass',str(time.monotonic_ns()))
            m,_,_ = cap.wait(4,offset,terminal,240)
            print('result',m[0].split(b' ret=')[-1],flush=True)
            time.sleep(11)
        finally:
            evidence(cap.lines[offset:],rid,pen,path/'events.tsv')
        query(cap,rid,path/'ledger.json')
        after = journal(cap)
        head = snapshot(cap,AUDIT/f'after-{pen}.bin')[b'P4_RECOVERY_HEAD']
        require(after.startswith(before),'journal prefix')
        audit_journal(after,head,'20261229033719')
        (AUDIT/f'after-{pen}.log').write_bytes(after)
        (AUDIT/f'after-{pen}.head').write_bytes(head)
        phases = []
        for i in range(len(before),len(after),ENTRY.size):
            item = ENTRY.unpack_from(after,i)
            require(item[1].rstrip(b'\0')==rid.encode(),'journal key')
            phases.append(item[3])
        print('new phases',phases,flush=True)
        lock_once(path/'journal.txt',f'prefix_preserved=1 anchor_match=1 phases={phases}')


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action',choices=['backup','stage','57','58','59'])
    args = cli.parse_args()
    if args.action.isdigit():
        one(int(args.action))
    else:
        {'backup':backup,'stage':stage}[args.action]()
