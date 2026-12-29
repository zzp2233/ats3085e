"""Run independently registered, protected W52 clock diagnostics. No replay of uploads."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time

from board_prepare import ARC, ROOT, digest, flash_boards
from board_evidence import SIZE, AUDIO_SHA, require, audit_journal
from board_install import inventory, lock_once
from board_state import Capture, page, journal, snapshot
from loss_board import WORK, volume, verify_media, eject, query, ready, prep, evidence
from sclk_board import LOG, HEAD, measure
from recover import UMA_SHA, ORIGINAL_SHA
import live

RUN = ARC.parent/'V2.0.19/L66'
FW = ROOT/'.local/v219/dvfs4k/base/w52/_firmware'
NAME = 'p421966.jsn'
INPUT = WORK/NAME
MARK = re.compile(rb'V219 CPU before=\d+ enter=\d+ exit=\d+ after=\d+ rc=-?\d+|'
                  rb'V219 READY grants=\d+ sum=\d+ peak=\d+ pre=\d+ post=\d+ spi=\d+ blocks=\d+')


def peer_ok(out,sha):
    require(any((WORK/n/'verified.pass').is_file() and
                (WORK/n/'verified.pass').read_text().strip()==sha
                for n in [out,out+'-recovery']),'peer boot')


def firmware(pen,folder,fw):
    info=json.loads((folder/'build.json').read_bytes())
    require(digest(folder/info['package'])==info['sha256'] and
            digest(fw/'ota_firmware/app.bin')==info['payloads'][str(0x24000)],'firmware')
    flash_boards.verify_ats_log((WORK/f'ats-L{pen}/COM4.log').read_bytes(),info['version'])
    return info


def check_flash(cap,fw,head,out):
    data = (fw/'ota_firmware/app.bin').read_bytes()
    for off in (0,len(data)//1024*512,(len(data)-1)//512*512):
        part=data[off:off+512]
        require(page(cap,0x24000+off)[:len(part)]==part,'APP')
    require(page(cap,0x1000)+page(cap,0x1200)==(fw/'bin/param.bin').read_bytes(),'param')
    require(snapshot(cap,out)[b'P4_RECOVERY_HEAD']==head,'NVRAM head')


def stage():
    info=firmware(66,RUN,FW)
    peer_ok('L66-peer',UMA_SHA)
    dev,vol=volume()
    before=inventory(vol)
    log=verify_media(vol)
    require(log==LOG.read_bytes(),'journal')
    meta=json.loads((WORK/'nor-before/p4220d.jsn').read_bytes())
    rid=datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    require(rid.encode() not in log and all(rid.encode() not in p.read_bytes() for p in vol.glob('*.jsn'))
            and meta['sha256']==AUDIO_SHA and meta['fileSize']==SIZE,'source')
    data=json.dumps(dict(meta,localFileId=rid),separators=(',',':')).encode()
    with INPUT.open('xb') as f:
        f.write(data)
    require(prep.mounted()==(dev,vol),'changed volume')
    with (vol/NAME).open('xb') as f:
        require(f.write(data)==len(data),'short input')
        f.flush()
        os.fsync(f.fileno())
    before[NAME]=digest(INPUT)
    require(inventory(vol)==before,'media')
    with (WORK/'L66-media.json').open('x') as f:
        json.dump(before,f)
    eject(dev)
    time.sleep(1)
    with Capture() as cap:
        check_flash(cap,FW,HEAD.read_bytes(),WORK/'L66-stage.bin')
    lock_once(RUN/'stage.pass',info['sha256']+' '+digest(INPUT))


def upload():
    info=firmware(66,RUN,FW)
    peer_ok('L66-peer',UMA_SHA)
    require((RUN/'stage.pass').read_text().strip()==info['sha256']+' '+digest(INPUT),'identity')
    require(not (RUN/'once.lock').exists(),'consumed')
    rid=json.loads(INPUT.read_bytes())['localFileId']
    with Capture() as cap:
        measure(cap,RUN/'pre.txt')
        tid=ready(cap)
        sim=cap.at(b'AT+CIMI',rb'^(\d{14,16})$')[1]
        net=cap.at(b'AT+COPS?',rb'^\+COPS:\s*(\d+,\d+,"[^"\r\n]+",\d+)$')[1]
        require(hashlib.sha256(sim+b'/'+net).hexdigest()==
                (ROOT/'.local/v218/round1/fixture-network.sha256').read_text().strip(),'network')
        dbm=int(cap.at(b'AT+CESQ',rb'^\+CESQ:\s*(?:\d+,){5}(\d+)$')[1])-141
        require(-89<=dbm<=-79,'signal')
        require(journal(cap)==LOG.read_bytes(),'journal')
        lock_once(RUN/'once.lock',f'{digest(INPUT)} {info["sha256"]} {tid.decode()} rsrp_dbm={dbm}')
        print('L66 ATS_TLS once',dbm,flush=True)
        idx=cap.send(4,f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{NAME} --ats-tls'.encode())
        try:
            with (RUN/'events.tsv').open('x') as out:
                seen=live.collect(cap,idx,rid.encode(),b'L66',out,re.compile(rb'V218 H END t=\d+'),240)
        finally:
            lines=cap.lines[idx:]
            evidence(lines,rid,66,RUN/'diagnostic.tsv')
            with (RUN/'performance.tsv').open('x') as f:
                for e in lines:
                    m=MARK.search(e.data)
                    if e.port==4 and m:
                        print(e.ns,m[0].decode(),file=f,flush=True)
                        print(m[0].decode(),flush=True)
        measure(cap,RUN/'post.txt')
        row=query(cap,rid,RUN/'ledger.json')
        log=journal(cap)
        head=snapshot(cap,WORK/'L66-end.bin')[b'P4_RECOVERY_HEAD']
        require(log.startswith(LOG.read_bytes()),'changed records')
        audit_journal(log,head,'20261229033719')
        (WORK/'L66.log').write_bytes(log)
        (WORK/'L66.head').write_bytes(head)
        print('journal',len(log),flush=True)
        require(live.verify(seen,'B',b'L66')=='200','transaction')
        audit_journal(log,head,rid)
        require(row['state']=='SYNC_SUCCESS' and row['continuous']==row['uploaded']==SIZE,'server')
        stamps,err=live.clock_check(live.markers(lines,'B'))
        lock_once(RUN/'timing.txt',f'ms={stamps} max_discrepancy_ms={err}')
        print('verified',stamps,err,flush=True)


def restore():
    normal=ARC/'L64'
    fw=ROOT/'.local/resync01/w52/_firmware'
    info=firmware(70,normal,fw)
    peer_ok('L70-peer',ORIGINAL_SHA)
    path=ARC/'L70'
    path.mkdir(exist_ok=True)
    before=json.loads((WORK/'L69-media.json').read_text())
    log=(WORK/'L69.log').read_bytes()
    head=(WORK/'L69.head').read_bytes()
    audit_journal(log,head,'20261229033719')
    before['p4recov.log']=hashlib.sha256(log).hexdigest()
    dev,vol=volume()
    require(inventory(vol)==before,'FAT after rollback')
    eject(dev)
    time.sleep(1)
    with Capture() as cap:
        check_flash(cap,fw,head,WORK/'L70-end.bin')
        require(journal(cap)==log,'history after rollback')
        tid=ready(cap)
        measure(cap,path/'resources.txt')
        lock_once(path/'verified.pass',f'L64 {info["sha256"]} R10 {ORIGINAL_SHA} paired {tid.decode()} '
                  f'journal={len(log)} FAT={len(before)}')
        print('PASS normal W52/R10, user data intact, LTE ready, paired full length',tid)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action',choices=['stage','upload','restore'])
    if not __debug__:
        cli.error('requires assertions')
    {'stage':stage,'upload':upload,'restore':restore}[cli.parse_args().action]()
