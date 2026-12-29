"""One offline p4local trial on the still-running L89/L90 pair after a series."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from ring_live import ROOT, WORK, RUN, state, Capture, lock_once, measure, require, journal
from clock_board import firmware, peer_ok, check_flash
from board_state import snapshot
from board_network_recovery import registered
from quiet_scope import sample, check
from spi_scope import cs_edges, span, transitions

sys.path.insert(0,str(ROOT/'tools/p4_v221'))
from board_series import EVENT

FAULT = re.compile(rb'SPI RX FAULT slot=([01]) (head|tail)=([0-9a-fA-F]{8}(?:/[0-9a-fA-F]{8}){3})')
STATUS = re.compile(
    rb'SPI PROBE FIRST reason=-?\d+ slot=\d+ blocks=\d+ rxrecover=\d+ resync=\d+|'
    rb'SPI DMA PROBE_FIRST (?:[a-z0-9_]+=[0-9A-Fa-f]+ ?){3,16}|'
    rb'SPI PROBE DESC rx=[\da-fA-F]+ tx=[\da-fA-F]+|'
    rb'SPI RX RECOVERY begin reason=-?\d+ slot=\d+|'
    rb'SPI RESYNC end tid=\d+ ret=-?\d+ count=\d+|'
    rb'SPI RESYNC required tid=\d+ (?:peer RX boundary reset|invalid=\d+ rx=[\da-fA-F]+/[\da-fA-F]+)|'
    rb'SPI RESYNC (?:begin|PASS) tid=\d+|' + EVENT.pattern)


def analyze(folder, faults):
    meta, = folder.rglob('capture.json')
    cfg = json.loads(meta.read_text(encoding='utf-8-sig'))
    channels = {c['channel']:c for c in cfg['bin']}
    require(cfg['status']=='complete' and cfg['frequencyHz']==25000000 and set(channels)=={1,2,3,5}
            and cfg.get('actualStopMode','natural')=='natural','capture')
    files = {i:meta.parent/f'channel_{i}.bin' for i in channels}
    for i,row in channels.items():
        require(files[i].stat().st_size==row['bytes']==(row['validBits']+7)//8,'short channel')
    n = min(c['validBits'] for c in channels.values())
    rows, start, prev = [], None, None
    for pos, high in cs_edges(files[2],n):
        if not high:
            start = pos
        elif start and 0 < pos-start <= 250000:
            clocks = span(files[3],start-1,pos)
            up = list(transitions((clocks>>1)&~clocks))
            wire = sample(files[1],start,pos,up)
            row = dict(edges=len(up), gap_us=(start-prev)/25 if prev else None,
                       ready=span(files[5],start,start+1), **check(wire))
            if wire:
                row.update(hz=round(25000000*4095/(up[-1]-up[0])),slots={})
                for slot in (0,1):
                    if (slot,'head') in faults and (slot,'tail') in faults:
                        head, tail = faults[slot,'head'],faults[slot,'tail']
                        row['slots'][slot] = dict(
                            head_diff_bits=bin(int.from_bytes(wire[:16],'little')^int.from_bytes(head,'little')).count('1'),
                            tail_diff_bits=bin(int.from_bytes(wire[-16:],'little')^int.from_bytes(tail,'little')).count('1'),
                            witness=tail[8:12].hex(), expected=wire[504:508].hex())
            rows.append(row)
            start,prev = None,pos
            if len(rows)==8:
                break
    return dict(windows=rows,fault_parts=len(faults))


def run(pen,previous):
    label = f'L{pen}'
    out = RUN.parent.parent/'V2.0.20'/label
    prior = RUN.parent.parent/'V2.0.18'/f'L{previous}'
    log,head,_ = state(previous)
    fw = ROOT/'.local/v219/l89/w52/_firmware'
    info = firmware(89,RUN.parent/'L89',fw)
    stamps = (prior/'once.lock').read_text().split()
    peer_ok('L90-peer',stamps[3])
    require(stamps[2]==info['sha256'] and (prior/'sample.csv').exists(),'previous transaction')
    require(pen==previous+1 and not (out/'once.lock').exists(),'new trial required')
    out.mkdir(exist_ok=True)
    folder = ROOT/'.local/spi_scope'/label/f'local-{time.time_ns()}'
    with Capture() as cap:
        registered(cap)
        check_flash(cap,fw,head,WORK/f'{label}-warm-{time.time_ns()}.bin')
        require(journal(cap)==log,'prior history')
        cmd = ("import sys;sys.path.insert(0,'tools/p4_v220');import spi_scope as s;"
               "s.capture(s.Path(sys.argv[1]),'dl16:2127672634',25000000,100,local_start=True)")
        proc = subprocess.Popen(['py','-3.9','-B','-u','-c',cmd,str(folder)],stdout=subprocess.PIPE)
        armed = proc.stdout.readline()
        require(armed and json.loads(armed)['event']=='armed' and proc.poll() is None,'scope')
        lock_once(out/'once.lock',f'local only after L{previous} '+folder.name)
        start=cap.send(4,b'app p4local')
        faults={}
        try:
            match,_,_=cap.wait(4,start,rb'W52 LOCAL ret=(-?\d+) (PASS|FAIL)',95)
            time.sleep(2)
        finally:
            with (out/'events.tsv').open('x') as f:
                for e in cap.lines[start:]:
                    m = STATUS.search(e.data)
                    if m and e.port in (4,6):
                        print(e.ns,e.port,m[0].decode(),sep='\t',file=f)
                    hit = FAULT.search(e.data)
                    if hit and e.port==6:
                        key=int(hit[1]),hit[2].decode()
                        require(key not in faults,'duplicate fault slot')
                        faults[key]=b''.join(int(x,16).to_bytes(4,'little') for x in hit[3].split(b'/'))
            proc.communicate(timeout=150)
            if proc.returncode==0:
                result=analyze(folder,faults)
                lock_once(out/'scope.json',json.dumps(result,indent=2))
        measure(cap,out/'resources.txt')
        require(journal(cap)==log and snapshot(cap,WORK/f'{label}-end.bin')[b'P4_RECOVERY_HEAD']==head,'history')
        registered(cap)
        lock_once(out/'storage.pass','unchanged journal and head, LTE attached')
        print(label,match[0].decode(),len(faults),'fault records')
        require(match[1]==b'0' and match[2]==b'PASS','local failure')
        row,_,_=cap.wait(4,start,rb'W52 LOCAL tid=(\d+) bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd',1)
        cap.wait(6,start,b'SPI STREAM DONE tid='+row[1]+b' bytes=3393986 crc32=6abe20cd',1)
        lock_once(out/'verified.pass','paired full local without reboot')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pen',type=int)
    parser.add_argument('previous',type=int)
    args=parser.parse_args()
    require(__debug__,'assertions required')
    run(args.pen,args.previous)
