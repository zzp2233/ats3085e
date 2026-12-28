"""Run one L40 production command per verified boot on the handed-over pair."""
import argparse
import json
import re
import struct
import sys
import time

from board_evidence import audit_journal, check_command, claim_command, require, sha
from board_install import inventory, lock_once
from board_ota import FW, audit
from board_prepare import OLD, UMA_SHA, digest, flash_boards
from board_stage import LOCAL, MANIFEST, MANIFEST_SHA, ROUND
from board_state import Capture, PRIVATE, journal, page, snapshot
from board_vendor import PACKAGE_SHA, installation, payloads

sys.path.insert(0, str(OLD/'L31_13'))
import prepare_live as prep


def archive_lines(cap, start, path):
    with path.open('xb') as fp:
        for line in cap.lines[start:]:
            fp.write(f'{line.ns}\t{line.port}\t'.encode()+line.data+b'\n')


def eject(device):
    for attempt in range(12):
        try:
            prep.bench.eject_mass_storage(device)
            return
        except RuntimeError as exc:
            if 'veto=6 ' not in str(exc) or attempt == 11:
                raise
            time.sleep(1)
            require(prep.mounted()[0] == device, 'USB changed during eject')


def config_values(blob):
    require(blob[:8] == b'CFG\0VER\0' and int.from_bytes(blob[12:14], 'little') == len(blob), 'SDK CFG header')
    count = int.from_bytes(blob[14:16], 'little')
    pos = 16+count*4
    fields = {}
    for i in range(count):
        desc, = struct.unpack_from('<I', blob, 16+4*i)
        key, start, size = desc & 255, (desc >> 8) & 4095, desc >> 20
        require(pos+size <= len(blob), 'CFG extent')
        for off, value in enumerate(blob[pos:pos+size], start):
            require((key, off) not in fields, 'duplicate CFG field')
            fields[key, off] = value
        pos += size
    require(pos == len(blob), 'CFG tail')
    return fields


def sdfs_files(blob):
    require(blob.startswith(b'sdfs.bin\0'), 'SDFS identity')
    count = int.from_bytes(blob[12:16], 'little')
    require(0 < count <= 64, 'SDFS count')
    result = {}
    for i in range(count):
        name, off, size = struct.unpack_from('<12sII', blob, 32*(i+1))
        name = name.rstrip(b'\0')
        require(name and name not in result and 32*(count+1) <= off <= off+size <= len(blob), 'SDFS extent')
        result[name] = blob[off:off+size]
    return result


def check_image(cap, full=False):
    data = (FW/'ota_firmware/app.bin').read_bytes()
    offsets = range(0, len(data), 512) if full else (0, len(data)//1024*512, (len(data)-1)//512*512)
    for off in offsets:
        expected = data[off:off+512]
        require(page(cap, 0x24000+off)[:len(expected)] == expected, 'installed W52 APP differs')
    if not full:
        return
    # File OTA writes its own packed SDFS verbatim. ADFU has separate evidence.
    sdfs = (FW/'ota_firmware/sdfs.bin').read_bytes()
    for off in range(0, len(sdfs), 512):
        expected = sdfs[off:off+512]
        require(page(cap, 0x1db000+off)[:len(expected)] == expected, 'installed file-OTA SDFS differs')


def gate(cap):
    u = flash_boards.load_uma(flash_boards.UMA_ROOT)
    require(u.usb_state('Port_#0013.Hub_#0001') == 'normal', 'UMA native USB')
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    start = cap.send(4, b'app p4local')
    cap.wait(4, start, rb'W52 LOCAL ret=-?\d+ (?:PASS|FAIL)', 95)
    m, _, _ = cap.wait(4, start, rb'W52 LOCAL tid=(\d+) bytes=3393986\b.* resent=0 crc32=6abe20cd', 2)
    for port, side in ((4, b'HOST'), (6, b'SLAVE')):
        cap.wait(port, start, rb'SPI BOOT SYNC PASS tid='+m[1]+rb'\b', 3)
        cap.wait(port, start, b'SPI PAIR '+side+b' pairs=360 blocks=7793', 3)
    cap.wait(6, start, b'SPI STREAM DONE tid='+m[1]+b' bytes=3393986 crc32=6abe20cd', 3)
    cap.wait(4, start, b'W52 LOCAL ret=0 PASS', 2)
    require(not any(b'RX RECOVERY begin' in e.data for e in cap.lines[start:] if e.port == 6), 'RX recovery')
    cap.at(b'AT+CEREG?', rb'^\+CEREG:\s*\d+,[15]\b')
    cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*1$')
    return m[1]


def saved_state(cap, folder, rid):
    values = snapshot(cap, folder/'user.bin')
    log = journal(cap)
    head = values[b'P4_RECOVERY_HEAD']
    audit_journal(log, head, rid)
    (folder/'journal.bin').write_bytes(log)
    (folder/'head.bin').write_bytes(head)
    return log, head


def verify_install():
    """Independently verify the vendor installation against the local physical dumps."""
    audit()
    images = payloads()
    evidence = installation(images)
    raw = LOCAL/'vendor-final'
    for name, address in [('physical-app.bin', 0x24000), ('physical-sdfs.bin', 0x1db000)]:
        require((raw/name).read_bytes() == images[address], f'complete physical readback differs: {name}')
        evidence[name] = digest(raw/name)
    return evidence


def reboot_and_check_fat(cap, expected):
    cap.send(4, b'\x03')
    time.sleep(.6)
    prompt = cap.send(4, b'dbg -h')
    cap.wait(4, prompt, rb'reboot +:reboot \[adfu\]', 4)
    reboot = cap.send(4, b'dbg reboot')
    cap.wait(4, reboot, rb'fs \(/NOR:\) init success', 35)
    end = time.monotonic()+25
    while True:
        try:
            dev, volume = prep.mounted()
            break
        except RuntimeError:
            if time.monotonic() >= end:
                raise
            time.sleep(.3)
    require(inventory(volume) == expected, 'FAT pre-command inventory differs')
    eject(dev)
    end = time.monotonic()+15
    while prep.bench.actions_usb_devices(prep.LOCATION) and time.monotonic() < end:
        time.sleep(.25)
    require(not prep.bench.actions_usb_devices(prep.LOCATION), 'FAT not returned to board')
    return reboot


def accept(phase, restart_suspended_peer=False):
    require(not (ROUND/'HANDOVER_L41.md').exists(), 'L40 has released the bench')
    evidence = verify_install()
    require((ROUND/'peer-writer.pass').read_text().strip() == UMA_SHA, 'installed R10')
    require(digest(MANIFEST) == MANIFEST_SHA, 'manifest changed')
    record = json.loads(MANIFEST.read_bytes())
    rid = record['localFileId']
    only_ledger = phase == 'done-ledger'
    done = phase in ('done-reentry', 'done-ledger')
    recovery = phase == 'first-recovery'
    if recovery:
        from board_init_recovery import DIAG, server_empty
        server_empty(rid)
    first_phase = 'first-recovery' if (ROUND/'first-recovery.pass').is_file() else 'first'
    legacy = recovery or (phase == 'done-reentry' and first_phase == 'first-recovery')
    first = LOCAL/first_phase
    if done:
        require((ROUND/(first_phase+'.pass')).read_text().strip() == MANIFEST_SHA, 'first transfer not proven')
    folder = LOCAL/phase
    locks = PRIVATE/'commands'
    locks.mkdir(exist_ok=True)
    key = sha(rid.encode('ascii')).hex()
    require(not (locks/(key+'.'+phase+'.lock')).exists(), 'business command already claimed')
    if only_ledger:
        from board_init_recovery import business_rows
        prior = (LOCAL/'done-reentry/command.tsv').read_bytes()
        expected = business_rows((LOCAL/'first/command.tsv').read_bytes())
        expected[1] = b'P4 V217 PUT route=LEGACY'
        require(business_rows(prior) == expected and b'SPI DMA task suspended ret=-216; reboot before retry' in prior
                and (LOCAL/'done-reentry/pre-command/head.bin').read_bytes() == (first/'head.bin').read_bytes(),
                'DONE reentry was not a confirmed pre-body transport failure')
    if restart_suspended_peer:
        require(phase == 'done-reentry', 'peer repair only follows the failed ATS-only reentry gate')
        prior = (folder/'full.tsv').read_bytes()
        require(b'IDLE reject=ledger ret=-216' in prior and b'SPI DMA task suspended ret=-216; reboot before retry' in prior
                and b'no clocks sent' in prior and b'P4 FILE begin id=' not in prior and
                (folder/'pre-command/journal.bin').read_bytes() == (first/'journal.bin').read_bytes() and
                (folder/'pre-command/head.bin').read_bytes() == (first/'head.bin').read_bytes(),
                'missing ATS-only persistence and specific suspended-peer terminal')
    if folder.exists():
        folder.rename(LOCAL/(phase+'-precommand-'+str(time.time_ns())))
    folder.mkdir()
    (folder/'installed.json').write_text(json.dumps(evidence, sort_keys=True), encoding='ascii')
    with Capture() as cap:
        try:
            # Reentry uses ATS-only reboot. The first transfer starts with a clean R10.
            expected = json.loads((LOCAL/'nor.json').read_bytes())
            expected[MANIFEST.name] = MANIFEST_SHA
            if recovery:
                expected['p4recov.log'] = digest(DIAG/'journal.bin')
            if done:
                expected['p4recov.log'] = digest(first/'journal.bin')
            reboot = reboot_and_check_fat(cap, expected)
            check_image(cap)
            images = payloads()
            for addr in (0, 0x1db000):
                data = images[addr]
                for off in range(0, len(data), 512):
                    expected_page = data[off:off+512]
                    require(page(cap, addr+off)[:len(expected_page)] == expected_page,
                            f'boot image changed at {addr+off:#x}')
            if done:
                pre = folder/'pre-command'
                pre.mkdir()
                log, head = saved_state(cap, pre, rid)
                require(log == (first/'journal.bin').read_bytes() and head == (first/'head.bin').read_bytes(),
                        'persistent state changed across ATS-only reboot')
            if recovery:
                from board_init_recovery import bound
                head = snapshot(cap, folder/'user-before.bin')[b'P4_RECOVERY_HEAD']
                bound(journal(cap), head, rid)
            archive_lines(cap, reboot, folder/'boot.tsv')
            print('Boot, image and FAT verified; starting full offline gate', flush=True)
            gate_start = len(cap.lines)
            restart_peer = not done or restart_suspended_peer or only_ledger
            if restart_peer:
                peer_start = cap.send(5, b'AT+CFUN=1,1')
                for marker in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
                    cap.wait(6, peer_start, marker, 55)
            peer_ready = len(cap.lines) if restart_peer else 0
            tid = gate(cap)
            archive_lines(cap, gate_start, folder/'gate.tsv')
            require(not cap.error and not any(b'Starting AROM' in e.data for e in cap.lines[peer_ready:] if e.port == 6),
                    'peer rebooted or capture failed')
            cmd = claim_command(locks, phase, MANIFEST, 'L40', PACKAGE_SHA, digest(folder/'boot.tsv'), digest(folder/'gate.tsv'), legacy=legacy)
            print('Full offline gate passed; sending claimed '+phase+' command', flush=True)
            start = cap.send(4, cmd.encode('ascii'))
            try:
                _, terminal, _ = cap.wait(4, start, rb'P4 FILE result id='+rid.encode()+rb' bytes=\d+ ret=-?\d+ (?:PASS|FAIL)', 240)
                time.sleep(11.1)
            finally:
                archive_lines(cap, start, folder/'command.tsv')
            require(not cap.error and time.perf_counter_ns()-terminal.ns >= 11_000_000_000, 'post-terminal window')
            events = []
            for e in cap.lines[start:]:
                if e.port == 4:
                    m = re.search(rb'P4 (?:STAGE |FILE |V217 ).*', e.data)
                    if m:
                        events.append((e.ns, m[0].decode('ascii')))
            require(check_command([row for _, row in events], done, legacy=legacy, only_ledger=only_ledger) == rid, 'command ID mismatch')
            require(not any(b'Starting AROM' in e.data for e in cap.lines[peer_ready:] if e.port == 6), 'peer reboot')
            log, head = saved_state(cap, folder, rid)
            if done:
                require(log == (first/'journal.bin').read_bytes() and head == (first/'head.bin').read_bytes(),
                        'DONE changed on normal reentry')
            with (ROUND/(phase+'.tsv')).open('x', encoding='ascii') as fp:
                for stamp, row in events:
                    print(stamp, row.replace(rid, 'V220-L40'), sep='\t', file=fp)
                print('POST_TERMINAL_MS', (time.perf_counter_ns()-terminal.ns)//1000000,
                      'gate_tid', tid.decode(), 'command_bytes', len(cmd)+1, 'head_sha256', sha(head).hex(), file=fp)
            lock_once(ROUND/(phase+'.pass'), MANIFEST_SHA)
        finally:
            archive_lines(cap, 0, folder/'full.tsv')
    print('L40', phase, 'PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['verify-install', 'first', 'first-recovery', 'done-reentry', 'done-ledger'])
    parser.add_argument('--restart-suspended-peer', action='store_true')
    args = parser.parse_args()
    phase = args.phase
    if phase == 'verify-install':
        print(json.dumps(verify_install(), sort_keys=True, indent=2))
    else:
        accept(phase, args.restart_suspended_peer)
