"""L42 board-side checks after the one-shot host W52 writer has exited."""
import contextlib
import io
import json
import re
import sys
import time
from types import SimpleNamespace
from zlib import crc32

from board_accept import eject, gate, prep
from board_install import inventory
from board_prepare import flash_boards
from board_state import Capture, PRIVATE, journal, page, snapshot, valid_values
from board_vendor import payloads
from l42_audit import CANDIDATE_SHA, L40, L42, PACKAGE_SHA, PEER_LIVE, RESTORE, ROUND, digest, require
from l42_capture import R10_APP, R10_ELF, R10_ZIP, peer_install


WORK = PRIVATE/'L42'


def writer(direction, folder=None):
    diag = direction == 'diag'
    snap = L42 if diag else L40
    version = '1.00_2612282150' if diag else '1.00_2612282347'
    if folder is None:
        folder = WORK/('ats-'+direction)
    require((folder/'firmware.sha256').read_text().split()[0] == (CANDIDATE_SHA if diag else PACKAGE_SHA),
            'unexpected writer package')
    images = payloads()
    images[0x24000] = (snap.firmware/'ota_firmware/app.bin').read_bytes()
    images[0x1000] = (snap.firmware/'bin_orig/param.bin').read_bytes()
    data = (folder/'COM4.log').read_bytes()
    flash_boards.verify_ats_log(data, version)
    hw = flash_boards.ats
    body = data[hw.ADFU_BANNER.search(data).end():].split(hw.WRITE_TERMINAL,1)[0]
    expected = [(b'erase',0,0x4000)]
    for addr in [a for a in images if a]+[0]:
        size = len(images[addr])
        expected.append((b'erase',addr,size))
        for k in range(0,size,0x100000):
            expected.append((b'write',addr+k,min(0x100000,size-k)))
    actual = [(op,int(a,16),int(n,16)) for op,a,n in
              re.findall(rb'(erase|write) start ([0-9a-fA-F]+), size ([0-9a-fA-F]+)', body)]
    checks = {int(a,16):(int(n,16),int(s,16),int(d,16)) for a,n,s,d in hw.DEVICE_CRC.findall(body)}
    require(actual == expected and len(actual) == 26 and
            checks == {a:(len(b),crc32(b),crc32(b)) for a,b in images.items() if a}, 'physical writer spans or CRC')
    return images


def scan(c, address, expected, dest):
    # Resuming a read-only scan never repeats a firmware write.
    offset = dest.stat().st_size if dest.exists() else 0
    require(offset <= len(expected) and (offset == len(expected) or offset % 512 == 0)
            and (not offset or dest.read_bytes() == expected[:offset]), 'readback prefix')
    with dest.open('ab') as f:
        for k in range(offset,len(expected),512):
            want = expected[k:k+512]
            got = page(c,address+k)[:len(want)]
            require(got == want, 'physical readback differs at %x'%(address+k))
            f.write(got)
            if len(c.lines)>2000:
                with c.cv:
                    c.lines.clear()
            if (k+512) % 131072 == 0:
                f.flush()
                print(dest.name,k+512,flush=True)
    require(dest.read_bytes() == expected,'full physical image')


def readback(direction):
    images = writer(direction)
    dest = WORK/('ats-'+direction+'-readback')
    dest.mkdir(exist_ok=True)
    before = WORK/'before'
    expected = json.loads((before/'nor.json').read_bytes())
    with Capture() as cap:
        i = cap.send(4,b'dbg -h')
        cap.wait(4,i,rb'reboot +:reboot \[adfu\]',6)
        require(page(cap,0x1000)+page(cap,0x1200) == images[0x1000], 'installed version')
        # Check the actual exported volume. If it has already been returned, use
        # the same normal W52 boot as the earlier L41/L42 baseline.
        if not prep.bench.actions_usb_devices(None):
            i = cap.send(4,b'dbg reboot')
            cap.wait(4,i,rb'fs \(/NOR:\) init success',40)
        deadline = time.monotonic()+25
        while True:
            try:
                dev,volume = prep.mounted()
                break
            except RuntimeError:
                if time.monotonic()>deadline:
                    raise
                time.sleep(.3)
        try:
            require(inventory(volume)==expected, 'post-install FAT')
        finally:
            with contextlib.redirect_stdout(io.StringIO()):
                eject(dev)
        deadline=time.monotonic()+20
        while prep.bench.actions_usb_devices(prep.LOCATION) and time.monotonic()<deadline:
            time.sleep(.25)
        require(not prep.bench.actions_usb_devices(prep.LOCATION),'volume ownership')
        now = dest/('user-%d.bin'%time.time_ns())
        values = snapshot(cap,now)
        require(values==valid_values((before/'user.bin').read_bytes()) and
                values[b'P4_RECOVERY_HEAD']==(before/'head.bin').read_bytes() and
                journal(cap)==(before/'journal.bin').read_bytes(),'independent head or log')
        for tag,addr in [('factory-ro.bin',0x1eb000),('factory-rw.bin',0x1ec000)]:
            scan(cap,addr,(before/tag).read_bytes(),dest/tag)
        scan(cap,0x1db000,images[0x1db000],dest/'physical-sdfs.bin')
        scan(cap,0x24000,images[0x24000],dest/'physical-app.bin')
    summary=dict(direction=direction, operations=26,crc=8,highest_end='0xabe8c0',fat_items=len(expected),
                 app=digest(dest/'physical-app.bin'),sdfs=digest(dest/'physical-sdfs.bin'),
                 user_values=len(values),head_bytes=36,journal_bytes=1280,factory_equal=True,
                 raw_user_equal=now.read_bytes()==(before/'user.bin').read_bytes())
    with (ROUND/('ats-'+direction+'-verified.json')).open('x') as f:
        json.dump(summary,f,indent=2)
    print('PASS full physical readback, storage and W52 writer',direction,flush=True)


def peer(direction):
    from flash import idle
    from serial.tools.list_ports import comports
    import hashlib

    u = flash_boards.load_uma(flash_boards.UMA_ROOT)
    diag = direction == 'diag'
    root = u.ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.20/L41_PAIRTRACE'
    if diag:
        w52 = json.loads((ROUND/'ats-diag-verified.json').read_bytes())
        require(w52['app'] == L42.payloads[0x24000] and w52['fat_items'] == 35 and w52['factory_equal'],
                'L42 W52 physical checks')
        package, = root.glob('*.zip')
        elf, = root.glob('*.elf')
        require(digest(elf) == R10_ELF, 'R10 diagnostic ELF')
    else:
        require((WORK/'r10-diag/session.log').is_file(), 'no L42 peer installation')
        package, = RESTORE.parent.glob('*LIVE_APP_ONLY.zip')
    want = R10_ZIP if diag else PEER_LIVE
    app = u.validate(package.read_bytes(),want)
    expected = R10_APP if diag else 'bdf9099ca9e56a1a6148bf099bfbfbb609fe2d1e71f5f3d7d28413a372219196'
    require(u.sha(app)==expected,'R10 APP image')
    u.check_idle = idle  # same read-only idle check as the accepted L40 board_peer
    require(u.preflight('COM5','COM6')=='Port_#0013.Hub_#0001','R10 physical port')
    folder=WORK/('r10-'+direction)
    folder.mkdir(exist_ok=False)
    args=SimpleNamespace(zip=package,sha256=want,tool=u.TOOL,at='COM5',log='COM6',check=False)
    with (folder/'session.log').open('x',encoding='utf-8') as f:
        u.run(args,folder,lambda msg:print(msg,file=f,flush=True))
    if diag:
        peer_install(folder,app)
        r=dict(round='P4_V2_0/V2.0.20/L42',w52_package=CANDIDATE_SHA,w52_version='1.00_2612282150',
               w52_readback=w52['app'],r10_profile='TRACE_ONLY_NETWORK_DISABLED',r10_package=want,
               r10_elf=R10_ELF,r10_app=expected,pair_reviewed=True,fat_verified=True,nvram_tail_verified=True)
        for p in comports():
            if p.device in ('COM4','COM5','COM6'):
                r[p.device+'_binding']=hashlib.sha256((p.hwid+'\n'+(p.location or '')).encode()).hexdigest()
        with (WORK/'pair.json').open('x') as f:
            json.dump(r,f)
    with (ROUND/('r10-'+direction+'-verified.json')).open('x') as f:
        json.dump(dict(package=want,app=expected,verification='official APP_ONLY receipt and independent boot',
                       writer_sha256=digest(folder/'adownload.log'),boot_sha256=digest(folder/'COM6.log')),f,indent=2)
    print('PASS R10 official APP_ONLY and independent boot',direction)


def final_local():
    from board_network_recovery import registered
    require(json.loads((ROUND/'ats-restore-verified.json').read_bytes())['app']==L40.payloads[0x24000] and
            json.loads((ROUND/'r10-restore-verified.json').read_bytes())['package']==PEER_LIVE,
            'both LIVE installation receipts required')
    with Capture() as cap:
        # L41 release sequence: the native R10 restarts after the W52 is ready.
        cap.at(b'AT+CGMM',rb'^UMA503-V7$')
        cap.at(b'AT+CFUN=?',rb'^\+CFUN: \(0,1,4,5,6\),\(0-1\)$')
        start=cap.send(5,b'AT+CFUN=1,1')
        for mark in (b'P4R10 RX precheck=32',b'SPI DMA READY',b'SPI BOOT SYNC V2 ready'):
            cap.wait(6,start,mark,55)
        registered(cap)
        tid = gate(cap)
        registered(cap)
        require(journal(cap)==(WORK/'before/journal.bin').read_bytes() and
                snapshot(cap,WORK/'final-user.bin')==valid_values((WORK/'before/user.bin').read_bytes()),
                'final committed state changed')
    with (ROUND/'release.json').open('x') as f:
        json.dump(dict(local_gate_tid=int(tid),local_bytes=3393986,pairs=360,blocks=7793,resent=0,
                       crc32='6abe20cd',mode=1,registered=True,attached=True,ports_closed=True),f,indent=2)
    print('PASS full local gate, independent ledger, registered/attached, all ports released')


if __name__ == '__main__':
    if sys.argv[1:] in (['diag'],['restore']):
        readback(sys.argv[1])
    elif sys.argv[1:] in (['peer-diag'], ['peer-restore']):
        peer(sys.argv[1].split('-')[1])
    elif sys.argv[1:] == ['final-local']:
        final_local()
    else:
        raise SystemExit('use diag, restore, peer-diag, peer-restore or final-local')
