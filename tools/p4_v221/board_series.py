"""Bounded W52 and R10 local transfer endurance. No live uploads."""
import argparse
import json
from pathlib import Path
import re
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/p4_v220'))
from sclk_board import ARC, WORK, Capture, measure
from board_evidence import require, audit_journal
from board_state import snapshot, journal
from board_install import lock_once
from board_network_recovery import registered
from board_prepare import flash_boards

ROUNDS=12
EVENT=re.compile(rb'W52 LOCAL (?:tid=\d+ bytes=\d+ groups=\d+ credits=\d+ resent=\d+ crc32=[\da-f]+|ret=-?\d+ (?:PASS|FAIL))|'
                 rb'SPI PAIR (?:HOST|SLAVE) pairs=\d+ blocks=\d+|SPI STREAM DONE tid=\d+ bytes=\d+ crc32=[\da-f]+|'
                 rb'SPI BOOT SYNC PASS tid=\d+|SPI DMA task suspended ret=-?\d+|SPI RX RECOVERY \w+|'
                 rb'P4R7 IDLE reject=\w+ ret=-?\d+ rx_rem=\d+ tx_rem=\d+|SPI RESYNC \w+|SPI PROBE FIRST \w+|'
                 rb'P4 STACK \w+ unused=\d+|SPI11 FAIL before_cleanup stage=\w+ ret=-?\d+')


def run(pen):
    OUT=ARC.parent/f'V2.0.21/L{pen}'
    OUT.mkdir(parents=True,exist_ok=True)
    if pen==100:
        from ring_live import state, firmware, peer_ok, check_flash
        from local_start import STATUS
        fw=ROOT/'.local/v219/l89/w52/_firmware'
        info=firmware(89,ARC.parent/'V2.0.19/L89',fw)
        stamp=(ARC.parent/'V2.0.18/L98/once.lock').read_text().split()
        require(stamp[2]==info['sha256'] and (ARC/'L99/verified.pass').is_file(),'warm pair')
        peer_ok('L90-peer',stamp[3])
        receipt='warm after L99 '+' '.join(stamp[2:4])
        before,head,_=state(98)
    else:
        info=json.loads((ARC/'L64/build.json').read_bytes())
        flash_boards.verify_ats_log((WORK/'ats-L70/COM4.log').read_bytes(),info['version'])
        receipt=(ARC/'L70/verified.pass').read_text()
        require(info['sha256'] in receipt and 'journal=9440 FAT=52' in receipt,'L70')
        before=(WORK/'L69.log').read_bytes()
        head=(WORK/'L69.head').read_bytes()
    audit_journal(before,head,'20261229033719')
    with Capture() as cap:
        cap.at(b'AT+CGMM',rb'^UMA503-V7$')
        registered(cap)
        if pen==100:
            check_flash(cap,fw,head,WORK/'L100-before.bin')
        require(journal(cap)==before,'initial log')
        if pen==72:
            from loss_board import volume, eject
            from board_install import inventory
            import hashlib
            idx=cap.send(4,b'dbg reboot')
            cap.wait(4,idx,rb'fs \(/NOR:\) init success',40)
            dev,vol=volume()
            expected=json.loads((WORK/'L69-media.json').read_text())
            expected['p4recov.log']=hashlib.sha256(before).hexdigest()
            require(inventory(vol)==expected,'FAT after restart')
            eject(dev)
            idx=cap.send(5,b'AT+CFUN=1,1')
            for marker in (b'P4R10 RX precheck=32',b'SPI DMA READY',b'SPI BOOT SYNC V2 ready'):
                cap.wait(6,idx,marker,55)
            registered(cap)
        measure(cap,OUT/'before.txt')
        lock_once(OUT/'start.lock',str(ROUNDS)+' local only '+receipt.strip())
        with (OUT/'events.tsv').open('x') as ev:
            for n in range(1,ROUNDS+1):
                t0=time.perf_counter_ns()
                offset=cap.send(4,b'app p4local')
                try:
                    result,end,_=cap.wait(4,offset,rb'W52 LOCAL ret=(-?\d+) (PASS|FAIL)',95)
                    time.sleep(1.6)
                finally:
                    lines=cap.lines[offset:]
                    for e in lines:
                        m=(STATUS if pen==100 else EVENT).search(e.data)
                        if m:
                            print(n,e.ns,e.port,m[0].decode(),sep='\t',file=ev,flush=True)
                require(result[1]==b'0' and result[2]==b'PASS','board rejected')
                match,_,_=cap.wait(4,offset,rb'W52 LOCAL tid=(\d+) bytes=3393986 groups=71 credits=707 resent=0 crc32=6abe20cd',1)
                cap.wait(6,offset,b'SPI STREAM DONE tid='+match[1]+b' bytes=3393986 crc32=6abe20cd',2)
                require(not any(tag in e.data for e in lines for tag in (
                    b'SPI RX RECOVERY begin',b'SPI DMA task suspended',b'SPI11 FAIL',b'Starting AROM',
                    b'P4 FILE begin',b'SPI DMA READY',b'SW_RESET')), 'unexpected reset or fault')
                print(n,'PASS',(end.ns-t0)//1000000,'ms',flush=True)
                if n in (1,6,12):
                    measure(cap,OUT/f'after-{n}.txt')
        require(journal(cap)==before and snapshot(cap,WORK/f'L{pen}-after.bin')[b'P4_RECOVERY_HEAD']==head,
                'durable history')
        registered(cap)
        lock_once(OUT/'passed.txt',f'{ROUNDS} local paired streams, LTE attached, P4 recovery log and head unchanged')


if __name__=='__main__':
    require(__debug__,'assertions required')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pen',type=int,choices=(71,72,100))
    run(parser.parse_args().pen)
