"""Check the guarded W52 control candidates against records already committed as DONE."""
import argparse
import json
import re
import subprocess
import time

from board_evidence import audit_journal, check_command, require
from board_install import lock_once
from board_prepare import digest, ROOT, ARC, flash_boards
from board_state import Capture, journal, page, snapshot
from loss_board import cold, ready, verify_media, volume, eject, AUDIT, WORK, EVIDENCE, evidence
from recover import ORIGINAL_SHA

BUILD = ROOT/'.local/sclk02/w52/_firmware'
FOLDER = ARC/'L60'
LOG = AUDIT/'after-59.log'
HEAD = AUDIT/'after-59.head'
TARGETS = {60:(40,'p4220a.jsn'),61:(41,'p4220b.jsn'),62:(57,'p422057.jsn'),63:(58,'p422058.jsn')}


def use_resync():
    global BUILD, FOLDER, TARGETS
    BUILD=ROOT/'.local/resync01/w52/_firmware'
    FOLDER=ARC/'L64'
    TARGETS={64:(41,'p4220b.jsn'),65:(46,'p4220d.jsn')}


def measure(cap,dest):
    rows = []
    for cmd in (b'kernel stacks',b'dbg kheap'):
        offset=cap.send(4,cmd)
        time.sleep(2)
        for line in cap.lines[offset:]:
            if line.port!=4:
                continue
            m=re.search(rb'shell_uart \(real size \d+\):\s+unused \d+|\d+ free bytes, \d+ allocated bytes, overhead = \d+ bytes',line.data)
            if m:
                rows.append(m[0].decode())
    lock_once(dest,'\n'.join(rows))


def verify():
    info = json.loads((FOLDER/'build.json').read_bytes())
    require(info['sha256']==digest(FOLDER/info['package']) and
            info['mother']==('5589a4af20d7aab6e442f158b6f1c18c8129825edfd3b1c7b3e3d8831413d1b1'
                             if FOLDER.name=='L60' else 'dc61b7081a7650f703e1ca70d1053c6f9579d4141004aad4580355f44e530540') and
            info['payloads'][str(0x24000)]==digest(BUILD/'ota_firmware/app.bin'), 'candidate')
    require((WORK/'L60-peer/verified.pass').read_text().strip()==ORIGINAL_SHA, 'peer')
    flash_boards.verify_ats_log((WORK/('ats-'+FOLDER.name)/'COM4.log').read_bytes(),info['version'])
    return info['sha256']


def accept():
    identity = verify()
    dev,vol = volume()
    require(verify_media(vol)==LOG.read_bytes(),'media')
    for prior, name in TARGETS.values():
        expected = (AUDIT if prior>=57 else WORK/'nor-before')/name
        require(digest(expected)==digest(vol/name),'manifest')
    eject(dev)
    time.sleep(1)
    with Capture() as cap:
        app = (BUILD/'ota_firmware/app.bin').read_bytes()
        for off in (0,len(app)//1024*512,(len(app)-1)//512*512):
            part = app[off:off+512]
            require(page(cap,0x24000+off)[:len(part)]==part,'flash APP')
        require(page(cap,0x1000)+page(cap,0x1200)==(BUILD/'bin/param.bin').read_bytes(),'param')
        require(snapshot(cap,WORK/(FOLDER.name+'-user.bin'))[b'P4_RECOVERY_HEAD']==HEAD.read_bytes(),'NVRAM')
    lock_once(FOLDER/'installed.pass',identity+' original R10, journal and head unchanged')


def exercise(pen):
    identity = verify()
    require((FOLDER/'installed.pass').read_text().startswith(identity),'unverified board')
    folder = ARC/f'L{pen}'
    folder.mkdir(exist_ok=True)
    prior,name = TARGETS[pen]
    source = (AUDIT if prior>=57 else WORK/'nor-before')/name
    rid = json.loads(source.read_bytes())['localFileId']
    audit_journal(LOG.read_bytes(),HEAD.read_bytes(),rid)
    require(not (folder/'once.lock').exists(),'already sent')
    with Capture() as cap:
        if pen!=min(TARGETS):
            require(cold(cap)==LOG.read_bytes(),'history')
        if pen>=64:
            measure(cap,folder/'pre.txt')
        tid = ready(cap)
        print('PASS paired',pen,tid,flush=True)
        scope = None
        if pen in (60,61,64):
            scope = subprocess.Popen(['py','-3.9','-B','tools/p4_v220/spi_scope.py','capture',f'L{pen}'],
                                      stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            msg = scope.stdout.readline()
            require(b'armed' in msg,'scope not armed')
        lock_once(folder/'once.lock',f'{digest(source)} {identity} {tid.decode()}')
        idx = cap.send(4,f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{name}'.encode())
        try:
            m,_,_ = cap.wait(4,idx,b'P4 FILE result id='+rid.encode()+rb' bytes=3393986 ret=-?\d+ (?:PASS|FAIL)',240)
            print('result',pen,m[0].split(b' ret=')[-1],flush=True)
            time.sleep(11)
        finally:
            lines = cap.lines[idx:]
            evidence(lines,rid,prior,folder/'events.tsv')
            if scope:
                scope.communicate(timeout=150)
                print('scope',scope.returncode,flush=True)
        rows = [m[0].decode() for e in lines if e.port==4 for m in [EVIDENCE.search(e.data)]
                if m and m[0].startswith(b'P4 ')]
        resync = 'P4 STAGE INIT_RESYNC code=-1002 value=1'
        retried = rows.count(resync)
        if retried:
            require(pen>=64 and retried==1 and rows.index(resync)==3,'unexpected resync')
            rows.remove(resync)
        if pen>=64:
            measure(cap,folder/'post.txt')
        require(journal(cap)==LOG.read_bytes(),'changed journal')
        require(snapshot(cap,WORK/f'L{pen}-end.bin')[b'P4_RECOVERY_HEAD']==HEAD.read_bytes(),'changed anchor')
        lock_once(folder/'storage.pass','46 records, journal and anchor byte identical')
        require(check_command(rows,True,legacy=True)==rid,'unexpected recording')
        lock_once(folder/'reentry.pass',f'L{prior} done=1 resync={retried} one successful INIT no PUT no COMPLETE')
        print('PASS',pen,flush=True)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--resync', action='store_true')
    cli.add_argument('action')
    a = cli.parse_args()
    if a.resync:
        use_resync()
    if a.action=='accept':
        accept()
    else:
        exercise(int(a.action))
