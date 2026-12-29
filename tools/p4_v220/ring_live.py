"""Stage a fresh authorized test recording, run once and reconcile independently."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time

from clock_board import (RUN, ROOT, WORK, INPUT, Capture, volume, digest, require, inventory,
    prep, eject, check_flash, ready, lock_once, live, evidence, MARK, query, journal,
    snapshot, audit_journal, SIZE, firmware, peer_ok, measure)
from board_evidence import AUDIO_SHA, ENTRY
from board_state import JOURNAL_LIMIT
from recover import ORIGINAL
from loss_board import DIAG
import bench

PROFILE = re.compile(rb'V219R TIME hz=\d+ shift=\d+ n=\d+ unpack=\d+ valid=\d+ copy=\d+ send=\d+ recv=\d+ reply=\d+ pub=\d+')
OVERLAP = re.compile(rb'V219 overlap staged=(\d+) rc=(-?\d+)')


def state(n):
    label = f'L{n}'
    log = (WORK/(label+'.log')).read_bytes()
    head = (WORK/(label+'.head')).read_bytes()
    before = json.loads((WORK/(label+'-media.json')).read_bytes())
    before['p4recov.log'] = hashlib.sha256(log).hexdigest()
    audit_journal(log,head,'20261229033719')
    return log,head,before


def read_receipt(cap,rid,dest):
    # Only repeat the read-only GET on a transient transport failure.
    for attempt in range(3):
        try:
            return query(cap,rid,dest)
        except (TimeoutError,socket.timeout,ConnectionError):
            if dest.exists() or attempt==2:
                raise
            time.sleep(2**attempt)


def reserve(pen,vol,dev,before,log):
    name = f'p4219{pen}.jsn'
    path = WORK/name
    master = json.loads(INPUT.read_bytes())
    require(master['fileSize']==SIZE and master['sha256']==AUDIO_SHA
            and master['partSize']==4194304 and master['originalFileName']=='p4large35.m4a','recording')
    if not path.exists():
        rid = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        require(all(rid.encode() not in p.read_bytes() for p in WORK.glob('*.jsn')), 'used ID')
        with path.open('xb') as f:
            f.write(json.dumps(dict(master,localFileId=rid),separators=(',',':')).encode())
            f.flush()
            os.fsync(f.fileno())
    record = json.loads(path.read_bytes())
    rid = record['localFileId']
    require(re.fullmatch(r'[0-9]{14}',rid) and record==dict(master,localFileId=rid)
            and rid.encode() not in log and all(rid.encode() not in p.read_bytes()
            for p in vol.glob('*.jsn') if p.name.lower()!=name),'identity')
    require(prep.mounted()==(dev,vol),'volume changed')
    if not (vol/name).exists():
        require(inventory(vol)==before,'FAT before delivery')
        with (vol/name).open('xb') as f:
            f.write(path.read_bytes())
            f.flush()
            os.fsync(f.fileno())
    before[name] = digest(path)
    require(inventory(vol)==before,'FAT after delivery')
    copy = WORK/f'L{pen}-media.json'
    if not copy.exists():
        lock_once(copy,json.dumps(before))
    require(json.loads(copy.read_bytes())==before,'delivery differs')
    return rid,path


def archive(cap,pen,log):
    current = journal(cap)
    after = WORK/f'L{pen}-after.bin'
    if after.exists():
        after = after.with_name(after.stem+'-'+str(time.time_ns())+'.bin')
    head = snapshot(cap,after)[b'P4_RECOVERY_HEAD']
    require(current.startswith(log),'prior journal prefix')
    audit_journal(current,head,'20261229033719')
    for suffix,data in [('log',current),('head',head)]:
        path = WORK/f'L{pen}.{suffix}'
        if not path.exists():
            with path.open('xb') as f:
                f.write(data)
        require(path.read_bytes()==data,'unexpected history change')
    print('journal records',len(current)//ENTRY.size,flush=True)
    return current,head


def execute(cap,out,rid,manifest,route,alias):
    label = out.name
    suffix = ' --ats-tls' if route=='B' else ''
    offset = cap.send(4,('app p4uploadfile /NOR:/p4large35.m4a /NOR:/'+manifest.name+suffix).encode())
    scope = None
    try:
        if route=='B':
            m,_,_ = cap.wait(4,offset,rb'V218 (B BODY0|H END) t=\d+',210)
            if m[1]==b'B BODY0':
                print(label,'BODY0',flush=True)
                scope = subprocess.Popen(['py','-3.9','-B','-c',
                    "import sys;sys.path.insert(0,'tools/p4_v220');import spi_scope as s;"
                    f"s.capture(s.ROOT/'.local/spi_scope/{label}/body','dl16:2127672634',25000000,1000)"],
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        with (out/'events.tsv').open('x') as f:
            return live.collect(cap,offset,rid.encode(),alias.encode(),f,re.compile(rb'V218 H END t=\d+'),300)
    finally:
        lines = cap.lines[offset:]
        evidence(lines,rid,int(label[1:]),out/'diagnostic.tsv')
        with (out/'performance.tsv').open('x') as f:
            for e in lines:
                m = MARK.search(e.data) or OVERLAP.search(e.data)
                if e.port==4 and m:
                    print(e.ns,m[0].decode(),file=f)
                    print(m[0].decode(),flush=True)
                if e.port==6:
                    profile = PROFILE.search(e.data)
                    if profile:
                        print(e.ns,profile[0].decode(),file=f)
                        print(profile[0].decode(),flush=True)
        if scope:
            scope.communicate(timeout=150)
            print('DL16',scope.returncode,flush=True)


def run(pen,previous,install,folder,peer,route,peer_install=None,series=False,prior=()):
    label = f'L{pen}'
    alias = 'V218-'+label if series else label
    out = (RUN.parent.parent/'V2.0.18' if series else RUN.parent)/label
    out.mkdir(exist_ok=True)
    fw = folder/'_firmware'
    info = firmware(install,RUN.parent/f'L{install}',fw)
    peer_install = peer_install or install
    if peer_install==90:
        image, = (ORIGINAL.parents[2]/'V2.0.19/L90').glob('*_APP_ONLY.zip')
        require(install==89 and peer==digest(image), 'scheduled peer requires L89')
    elif install in (87,89) or peer_install in (87,89):
        require(install==peer_install and install in (87,89) and
                peer=='74dd470820b0216dc85024596d3ccfde6a54d70851a8bd4fa958552655eed992',
                'compact peers must match the installed pair')
    peer_ok(f'L{peer_install}-peer',peer)
    require(not (out/'once.lock').exists() and not (out/'events.tsv').exists(),'consumed')
    log,head,before = state(previous)
    require(len(log)+4*ENTRY.size<=JOURNAL_LIMIT,'journal read capacity')
    with Capture() as cap:
        delivery = []
        def release(c):
            dev,vol = volume()
            delivery.append(reserve(pen,vol,dev,before,log))
            eject(dev)
            time.sleep(1)
            check_flash(c,fw,head,WORK/f'{label}-stage-{time.time_ns()}.bin')
            require(journal(c)==log,'history')
        pre = len(cap.lines)
        try:
            if series:
                with (out/f'cal-{time.time_ns()}.log').open('x') as f:
                    tid,signal = bench.gate(cap,info['version'],f,True,media_check=release)
            else:
                idx = cap.send(4,b'dbg reboot')
                cap.wait(4,idx,rb'fs \(/NOR:\) init success',40)
                release(cap)
                tid = ready(cap)
        finally:
            with (out/f'gate-{time.time_ns()}.tsv').open('x',encoding='ascii') as f:
                for e in cap.lines[pre:]:
                    if e.port not in (4,6):
                        continue
                    m = (re.search(rb'W52 LOCAL ret=-?\d+ (?:PASS|FAIL)|SPI PAIR (?:HOST|SLAVE) pairs=\d+ blocks=\d+|'
                                   rb'SPI BOOT SYNC PASS tid=\d+|SPI STREAM DONE tid=\d+ bytes=\d+ crc32=\w+|'
                                   rb'V219R UMA LIVE L\d+ CAP=\w+ SINGLE(?: CRC_RAM| COMPACT| TX_OVERLAP)?',e.data) or DIAG.search(e.data))
                    if m:
                        print(e.ns,e.port,m[0].decode(),sep='\t',file=f)
                        if b'LOCAL ret' in m[0] or b'RECOVERY' in m[0]:
                            print(m[0].decode(),flush=True)
        rid,manifest = delivery[-1]
        peer_build = 87 if peer_install==89 else peer_install
        capability = '02190087' if peer_build in (87,90) else '02190076'
        marker = f'V219R UMA LIVE L{peer_build} CAP={capability} SINGLE'
        if peer_build==87:
            marker += ' COMPACT'
        elif peer_build==90:
            marker += ' TX_OVERLAP'
        boot,_,_ = cap.wait(6,pre,marker.encode(),2)
        require(not any(b'V219R UMA MEMORY' in e.data for e in cap.lines[pre:]), 'wrong peer')
        sim = cap.at(b'AT+CIMI',rb'^(\d{14,16})$')[1]
        net = cap.at(b'AT+COPS?',rb'^\+COPS:\s*(\d+,\d+,"[^"\r\n]+",\d+)$')[1]
        require(hashlib.sha256(sim+b'/'+net).hexdigest()==
                (ROOT/'.local/v218/round1/fixture-network.sha256').read_text().strip(),'network')
        dbm = signal if series else int(cap.at(b'AT+CESQ',rb'^\+CESQ:\s*(?:\d+,){5}(\d+)$')[1])-141
        def acceptable(value):
            return -89<=value<=-79 and max([value,*prior])-min([value,*prior])<=6
        if not acceptable(dbm):
            # No upload is authorized until two consecutive in-range readings.
            stable = 0
            with (out/f'signal-{time.time_ns()}.txt').open('x') as f:
                print(dbm,file=f,flush=True)
                for _ in range(25):
                    time.sleep(2)
                    dbm = int(cap.at(b'AT+CESQ',rb'^\+CESQ:\s*(?:\d+,){5}(\d+)$')[1])-141
                    print(dbm,file=f,flush=True)
                    stable = stable+1 if acceptable(dbm) else 0
                    if stable==2:
                        break
            require(stable==2,'signal unstable')
            cap.at(b'AT+CEREG?',rb'^\+CEREG:\s*\d+,[15]\b')
            cap.at(b'AT+CGATT?',rb'^\+CGATT:\s*1$')
            require(cap.at(b'AT+COPS?',rb'^\+COPS:\s*(\d+,\d+,"[^"\r\n]+",\d+)$')[1]==net,
                    'network changed')
        require(acceptable(dbm),'signal')
        boundary = max(i for i,e in enumerate(cap.lines) if e.port==6 and b'SPI BOOT SYNC PASS tid='+tid in e.data)
        require(not any(any(tag in e.data for tag in (b'Starting AROM', b'SW_RESET', b'Version Name:',
                b'SPI DMA READY')) for e in cap.lines[boundary+1:]),'board reset after gate')
        lock_once(out/'peer.txt',boot[0].decode())
        lock_once(out/'once.lock',f'{route} {digest(manifest)} {info["sha256"]} {peer} {tid.decode()} rsrp_dbm={dbm}')
        print(label,'once',route,dbm,flush=True)
        pre = len(cap.lines)
        seen = execute(cap,out,rid,manifest,route,alias)
        current,after = archive(cap,pen,log)
        row = read_receipt(cap,rid,out/'ledger.json')
        measure(cap,out/'resources.txt')
        require(live.verify(seen,route,alias.encode())=='200','transaction')
        audit_journal(current,after,rid)
        require(row['state']=='SYNC_SUCCESS' and row['continuous']==row['uploaded']==SIZE,'server')
        lines = cap.lines[pre:]
        if install == 89 and route == 'B':
            stage = [m.groups() for e in lines if e.port==4 for m in OVERLAP.finditer(e.data)]
            require(len(stage)==1 and 0 < int(stage[0][0]) <= (SIZE-1)//4608 and
                    stage[0][1]==b'0', 'missing or invalid overlap counter')
        stamps,err = live.clock_check(live.markers(lines,route))
        require(err<=bench.LIMIT_MS,'clock mismatch')
        lock_once(out/'timing.txt',f'ms={stamps} max_discrepancy_ms={err}')
        print('PASS',label,stamps,err,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pen',type=int)
    parser.add_argument('previous',type=int)
    parser.add_argument('install',type=int)
    parser.add_argument('folder',type=Path)
    parser.add_argument('peer')
    parser.add_argument('route',choices=['A','B'])
    parser.add_argument('--peer-install',type=int)
    a = parser.parse_args()
    require(__debug__ and a.pen>=a.install>=76 and a.previous<a.pen and
            re.fullmatch('[0-9a-f]{64}',a.peer),'arguments')
    run(a.pen,a.previous,a.install,a.folder,a.peer,a.route,a.peer_install)
