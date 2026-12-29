"""One independent V219 PUT with a clock-only DL16 capture during the body."""
import subprocess
import argparse
from clock_board import (RUN, FW, WORK, INPUT, Capture, volume, digest, require, inventory,
    hashlib, datetime, timezone, json, os, prep, time, eject, check_flash, ready, lock_once,
    re, live, evidence, MARK, query, journal, snapshot, audit_journal, SIZE, firmware, peer_ok, UMA_SHA)


def run(pen):
    require(pen in (67,68,69),'pen')
    label=f'L{pen}'
    previous=f'L{pen-1}'
    if pen==68:
        prev=RUN.parent/previous
        receipt=json.loads((prev/'ledger.json').read_bytes())
        rows=(prev/'events.tsv').read_text()
        require(receipt['state']=='SYNCING' and receipt['uploaded']==receipt['continuous']==0
                and 'INIT code=-1002' in rows and 'STAGE PUT ' not in rows
                and 'PART_RANGE' not in rows and 'H END' in rows,'previous nonempty')
    out = RUN.parent/label
    out.mkdir(exist_ok=True)
    info=firmware(66,RUN,FW)
    peer_ok('L66-peer',UMA_SHA)
    if pen==69:
        prev=RUN.parent/previous
        require((prev/'timing.txt').is_file() and ' ret=0 PASS' in (prev/'events.tsv').read_text(),
                'previous evidence')
        audit_journal((WORK/'L68.log').read_bytes(),(WORK/'L68.head').read_bytes(),
                      json.loads((WORK/'p421968.jsn').read_bytes())['localFileId'])
    manifest=WORK/f'p4219{pen}.jsn'
    log=(WORK/f'{previous}.log').read_bytes()
    anchor=(WORK/f'{previous}.head').read_bytes()
    require(not manifest.exists() and not (out/'once.lock').exists(),'already staged')
    with Capture() as cap:
        idx=cap.send(4,b'dbg reboot')
        cap.wait(4,idx,rb'fs \(/NOR:\) init success',40)
        dev,vol=volume()
        before=json.loads((WORK/f'{previous}-media.json').read_text())
        before['p4recov.log']=hashlib.sha256(log).hexdigest()
        require(inventory(vol)==before,'FAT')
        rid=datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        require(rid.encode() not in log and all(rid.encode() not in p.read_bytes() for p in vol.glob('*.jsn')),'identity')
        data=json.dumps(dict(json.loads(INPUT.read_bytes()),localFileId=rid),separators=(',',':')).encode()
        with manifest.open('xb') as f:
            f.write(data)
        require(prep.mounted()==(dev,vol),'device')
        with (vol/manifest.name).open('xb') as f:
            require(f.write(data)==len(data),'delivery')
            f.flush()
            os.fsync(f.fileno())
        before[manifest.name]=digest(manifest)
        require(inventory(vol)==before,'verification')
        with (WORK/f'{label}-media.json').open('x') as f:
            json.dump(before,f)
        eject(dev)
        time.sleep(1)
        check_flash(cap,FW,anchor,WORK/f'{label}-stage.bin')
        tid=ready(cap)
        dbm=int(cap.at(b'AT+CESQ',rb'^\+CESQ:\s*(?:\d+,){5}(\d+)$')[1])-141
        require(-89<=dbm<=-79,'signal')
        lock_once(out/'once.lock',f'{digest(manifest)} {info["sha256"]} {tid.decode()} rsrp_dbm={dbm}')
        offset=cap.send(4,f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{manifest.name} --ats-tls'.encode())
        scope=None
        try:
            m,_,_=cap.wait(4,offset,rb'V218 (B BODY0|H END) t=\d+',180)
            if m[1]==b'B BODY0':
                scope=subprocess.Popen(['py','-3.9','-B','-c',
                    "import sys;sys.path.insert(0,'tools/p4_v220');import spi_scope as s;"
                    f"s.capture(s.ROOT/'.local/spi_scope/{label}/body','dl16:2127672634',25000000,20000)"],
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            with (out/'events.tsv').open('x') as f:
                seen=live.collect(cap,offset,rid.encode(),label.encode(),f,re.compile(rb'V218 H END t=\d+'),240)
        finally:
            lines=cap.lines[offset:]
            evidence(lines,rid,pen,out/'diagnostic.tsv')
            with (out/'performance.tsv').open('x') as f:
                for e in lines:
                    m=MARK.search(e.data)
                    if e.port==4 and m:
                        print(e.ns,m[0].decode(),file=f)
            if scope:
                reply=scope.communicate(timeout=150)[0]
                print('DL16 returncode',scope.returncode,flush=True)
                if scope.returncode:
                    print(reply[-350:])
        after=journal(cap)
        head=snapshot(cap,WORK/f'{label}-after.bin')[b'P4_RECOVERY_HEAD']
        require(after.startswith(log),'history')
        audit_journal(after,head,'20261229033719')
        (WORK/f'{label}.log').write_bytes(after)
        (WORK/f'{label}.head').write_bytes(head)
        print('journal',len(after),flush=True)
        require(live.verify(seen,'B',label.encode())=='200','transaction')
        audit_journal(after,head,rid)
        row=query(cap,rid,out/'ledger.json')
        require(row['state']=='SYNC_SUCCESS' and row['continuous']==row['uploaded']==SIZE,'server')
        stamps,err=live.clock_check(live.markers(lines,'B'))
        lock_once(out/'timing.txt',f'ms={stamps} max_discrepancy_ms={err}')


if __name__=='__main__':
    require(__debug__,'assertions required')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pen',type=int,choices=[67,68,69])
    run(parser.parse_args().pen)
