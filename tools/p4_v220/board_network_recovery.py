"""L41 single-modem outage and same-ID recovery. Only stage/run/restore use the board."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import os
import re
import struct
import subprocess
import time

from board_accept import (Capture, archive_lines, check_image, eject, gate, journal, prep,
                          reboot_and_check_fat, snapshot, verify_install)
from board_evidence import AUDIO_SHA, ENTRY, HEAD, SIZE, audit_journal, check_command, require, sha
from board_init_recovery import business_rows, server_empty
from board_install import inventory, lock_once
from board_prepare import ARC, ROOT, UMA_SHA, digest, flash_boards
from board_stage import LOCAL as L40_PRIVATE, MANIFEST as L40_MANIFEST, MANIFEST_SHA
from board_state import PRIVATE, valid_values

ROUND = ARC/'L41'
LOCAL = PRIVATE/'L41'
MANIFEST = LOCAL/'p4220b.jsn'


def l40_completion(prior):
    rid = json.loads(L40_MANIFEST.read_bytes())['localFileId']
    normal = (prior/'first.pass').is_file()
    recovered = (prior/'first-recovery.pass').is_file()
    require(normal != recovered, 'missing or ambiguous L40 first completion')
    phase = 'first-recovery' if recovered else 'first'
    require((prior/(phase+'.pass')).read_text().strip() == MANIFEST_SHA, 'L40 manifest receipt')
    if recovered:
        server_empty(rid)  # original failed INIT, BOUND-only head, official zero-byte ledger
    directory = L40_PRIVATE/phase
    private = [b.decode('ascii') for b in business_rows((directory/'command.tsv').read_bytes())]
    require(check_command(private, False, legacy=recovered) == rid, 'wrong L40 completed transaction')
    log, head = (directory/'journal.bin').read_bytes(), (directory/'head.bin').read_bytes()
    audit_journal(log, head, rid)
    public = (prior/(phase+'.tsv')).read_text(encoding='ascii').splitlines()
    expected = [r.replace('id='+rid+' ', 'id=V220-L40 ') for r in private]
    require(len(public) == len(expected)+1 and
            all(re.fullmatch(r'[0-9]+\t'+re.escape(r), p) for r,p in zip(expected, public)),
            'L40 public/private receipt mismatch')
    tail = re.fullmatch(r'POST_TERMINAL_MS ([0-9]+) gate_tid [0-9]+ command_bytes [1-9][0-9]* head_sha256 '+
                        sha(head).hex(), public[-1])
    require(tail and int(tail[1]) >= 11000, 'L40 incomplete capture or wrong journal head')
    return directory, rid


def l40_released_after_failures(prior, completed, rid):
    log, head = (completed/'journal.bin').read_bytes(), (completed/'head.bin').read_bytes()
    boots, gates = set(), set()
    args = f' /NOR:/p4large35.m4a /NOR:/{L40_MANIFEST.name}'
    for phase, route, verb in [('done-reentry', 'PUT route=LEGACY', 'p4uploadfile'),
                               ('done-ledger', 'reconcile only', 'p4reconcile')]:
        folder = L40_PRIVATE/phase
        expected = [f'P4 FILE begin id={rid} bytes={SIZE} part_size=4194304', 'P4 V217 '+route,
                    f'P4 STAGE SOURCE code=0 value={SIZE}', 'P4 STAGE INIT code=-1002 value=0',
                    f'P4 FILE result id={rid} bytes={SIZE} ret=-1002 FAIL']
        require([r.decode('ascii') for r in business_rows((folder/'command.tsv').read_bytes())] == expected,
                'L40 has an incomplete or potentially delivered reentry')
        claim = json.loads((PRIVATE/'commands'/(sha(rid.encode()).hex()+'.'+phase+'.lock')).read_bytes())
        require(claim['round'] == 'L40' and claim['binding'] == {
            'firmware': (prior/'vendor-write.pass').read_text().strip(), 'manifest': MANIFEST_SHA,
            'command': 'app '+verb+args} and claim['boot'] == digest(folder/'boot.tsv') and
            claim['gate'] == digest(folder/'gate.tsv'), 'L40 reentry binding differs')
        boots.add(claim['boot'])
        gates.add(claim['gate'])
        require((folder/'pre-command/journal.bin').read_bytes() == log and
                (folder/'pre-command/head.bin').read_bytes() == head, 'DONE differed after reboot')
    require(len(boots) == len(gates) == 2, 'L40 reentries reused boot or gate')
    closed, = L40_PRIVATE.glob('close-*/journal.bin')
    require(closed.read_bytes() == log and (closed.parent/'head.bin').read_bytes() == head and
            valid_values((closed.parent/'user.bin').read_bytes())[b'P4_RECOVERY_HEAD'] == head,
            'final physical DONE snapshot differs')


def prerequisite():
    prior = ARC/'L40'
    require((prior/'HANDOVER_L41.md').is_file() and (ROUND/'HANDOVER_FROM_L40.md').is_file(),
            'L40 release or L41 authorization missing')
    # L40 checks the original ELF, the actual vendor overlay, eight writer CRCs
    # and the complete physical APP/SDFS readback. Reuse its verified receipt.
    installed = verify_install()
    require(digest(prior/'P4_V2_0_V2.0.20_L40_UMA503_R10_LIVE_APP_ONLY.zip') == UMA_SHA,
            'wrong installed peer package')
    for name, expected in (('vendor-write.pass', installed['package']), ('peer-writer.pass', UMA_SHA)):
        require((prior/name).read_text().strip() == expected, 'L40 approval evidence differs')
    completed, rid = l40_completion(prior)
    if (prior/'done-reentry.pass').exists():
        require((prior/'done-reentry.pass').read_text().strip() == MANIFEST_SHA, 'wrong DONE receipt')
    else:
        l40_released_after_failures(prior, completed, rid)


def mounted_after_reboot(cap):
    cap.send(4, b'\x03')
    time.sleep(.6)
    prompt = cap.send(4, b'dbg --help')
    cap.wait(4, prompt, rb'dbg(?: | -)', 5)
    idx = cap.send(4, b'dbg reboot')
    cap.wait(4, idx, rb'fs \(/NOR:\) init success', 35)
    end = time.monotonic()+25
    while True:
        try:
            return prep.mounted()
        except RuntimeError:
            if time.monotonic() >= end:
                raise
            time.sleep(.25)


def baseline():
    current = json.loads((L40_PRIVATE/'nor.json').read_bytes())
    current[L40_MANIFEST.name] = MANIFEST_SHA
    completed, _ = l40_completion(ARC/'L40')
    current['p4recov.log'] = digest(completed/'journal.bin')
    return current


def stage():
    prerequisite()
    LOCAL.mkdir(parents=True, exist_ok=True)
    require(digest(L40_MANIFEST) == MANIFEST_SHA, 'invalid L40 input')
    record = json.loads(L40_MANIFEST.read_bytes())
    rid = datetime.now().strftime('%Y%m%d%H%M%S')
    require(rid != record['localFileId'], 'clock matches previous ID')
    with Capture() as cap:
        check_image(cap)
        device, volume = mounted_after_reboot(cap)
        try:
            expected = baseline()
            require(inventory(volume) == expected, 'original files or L40 journal differ')
            for root in (ROOT, flash_boards.UMA_ROOT, volume):
                result = subprocess.run(['rg', '--files-with-matches', '--hidden', '--no-ignore',
                                         '--text', '--fixed-strings', '-g', '!.git', '-g', '!System Volume Information',
                                         '-g', '*.jsn', '-g', '*.json', '-g', '*.lock', rid, '.'],
                                        cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                require(result.returncode == 1, 'ID exists or search incomplete')
            require(MANIFEST.name not in expected, 'manifest name in use')
            record['localFileId'] = rid
            data = (json.dumps(record, separators=(',', ':'))+'\n').encode('ascii')
            fingerprint = sha(data).hex()
            lock_once(LOCAL/'reserved.lock', rid)
            lock_once(ROUND/'file-delivery.once.lock', fingerprint)
            for path in (MANIFEST, volume/MANIFEST.name):
                require(prep.mounted() == (device, volume), 'volume changed')
                with path.open('xb') as f:
                    require(f.write(data) == len(data), 'short write')
                    f.flush()
                    os.fsync(f.fileno())
                require(path.read_bytes() == data, 'manifest reread failed')
            expected[MANIFEST.name] = fingerprint
            require(inventory(volume) == expected, 'post-delivery files differ')
            lock_once(ROUND/'file-delivery.pass', fingerprint)
        finally:
            require(prep.mounted() == (device, volume), 'volume changed before eject')
            eject(device)


def set_function(cap, value):
    idx = cap.send(5, ('AT+CFUN=%d,0' % value).encode())
    m, _, _ = cap.wait(5, idx, rb'^(OK|ERROR|\+CME ERROR:.*)$', 25)
    require(m[1] == b'OK', 'modem rejected function change')


def rf_off_supported(modes):
    for token in modes.decode('ascii').replace(' ', '').split(','):
        ends = token.split('-')
        require(len(ends) in (1, 2) and all(i.isdigit() for i in ends), 'invalid CFUN capability')
        if int(ends[0]) <= 4 <= int(ends[-1]):
            return True
    return False


def registered(cap):
    deadline = time.monotonic()+100
    while True:
        mode = cap.at(b'AT+CFUN?', rb'^\+CFUN:\s*(\d+)')[1]
        attach = cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*([01])$')[1]
        reg = cap.at(b'AT+CEREG?', rb'^\+CEREG:\s*\d+,([0-9]+)\b')[1]
        if mode == b'1' and attach == b'1' and reg in (b'1', b'5'):
            return
        require(time.monotonic() < deadline, 'LTE registration did not recover')
        time.sleep(2)


def restore(cap):
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    if cap.at(b'AT+CFUN?', rb'^\+CFUN:\s*(\d+)')[1] != b'1':
        set_function(cap, 1)
    registered(cap)
    print('Radio in full functionality, LTE registered and packet attached', flush=True)


@contextmanager
def disconnected(cap):
    try:
        set_function(cap, 4)
        cap.at(b'AT+CFUN?', rb'^\+CFUN:\s*4$')
        cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*0$')
        yield
    finally:
        restore(cap)
        lock_once(ROUND/'network-restored.pass', 'CFUN=1 CEREG=1_or_5 CGATT=1')


def event_rows(lines, rid, output):
    rows = []
    with output.open('x', encoding='ascii') as f:
        for e in lines:
            if e.port != 4:
                continue
            m = re.search(rb'P4 (?:STAGE |FILE |V217 ).*', e.data)
            if m:
                msg = m[0].decode('ascii', 'replace')
                rows.append(msg)
                # Whitelist the public representation even on failure.
                clean = msg.replace('id='+rid+' ', 'id=V220-L41 ')
                if re.fullmatch(r'P4 (?:STAGE [A-Z0-9_]+ code=-?[0-9]+ value=[0-9]+|'
                                r'FILE (?:begin|result) id=V220-L41 bytes=[0-9]+ '
                                r'(?:part_size=[0-9]+|ret=-?[0-9]+ (?:PASS|FAIL))|'
                                r'FILE PROGRESS uploaded=[0-9]+ contiguous=[0-9]+ total=[0-9]+ '
                                r'pending=[0-9]+ done=[01]|V217 PUT route=(?:ATS_TLS|LEGACY))', clean):
                    print(e.ns, clean, sep='\t', file=f)
                else:
                    print(e.ns, 'UNCLASSIFIED', sep='\t', file=f)
    return rows


def command(cap, rid, phase):
    require(digest(MANIFEST) == (ROUND/'file-delivery.pass').read_text().strip(), 'source changed')
    lock_once(ROUND/(phase+'.once.lock'), digest(MANIFEST))
    start = cap.send(4, f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{MANIFEST.name}'.encode())
    try:
        cap.wait(4, start, b'P4 FILE result id='+rid.encode()+rb' bytes=3393986 ret=-?\d+ (?:PASS|FAIL)', 300)
        time.sleep(11.1)
    finally:
        rows = event_rows(cap.lines[start:], rid, ROUND/(phase+'.tsv'))
    require(not cap.error and not any(b'Starting AROM' in e.data for e in cap.lines[start:] if e.port == 6),
            'capture interrupted or peer rebooted')
    return rows


def offline_events(rows, rid):
    require(rows[:3] == [f'P4 FILE begin id={rid} bytes={SIZE} part_size=4194304', 'P4 V217 PUT route=LEGACY',
                         f'P4 STAGE SOURCE code=0 value={SIZE}'], 'unexpected preflight')
    allowed = (r'P4 STAGE INIT code=-1001 value=0|'
               r'P4 STAGE (?:NETWORK_WAIT|RETRY_INIT) code=\d+ value=\d+|'
               r'P4 STAGE NETWORK_LIMIT code=-1006 value=0')
    require(len(rows) >= 5 and all(re.fullmatch(allowed, r) for r in rows[3:-1]) and
            'P4 STAGE INIT code=-1001 value=0' in rows[3:-1] and
            rows[-1] in [f'P4 FILE result id={rid} bytes={SIZE} ret={code} FAIL' for code in (-1001, -1006)],
            'missing network failure or unexpected upload stage')


def only_bound(old, current, head, rid):
    require(current.startswith(old) and len(current) == len(old)+ENTRY.size, 'unexpected journal change')
    entry = current[-ENTRY.size:]
    ver, ident, previous, phase, start, end, source, session, upload = ENTRY.unpack(entry)
    expected = sha(sha(rid.encode()+b'\0'+AUDIO_SHA.encode())+struct.pack('<I', SIZE))
    require(ver == b'P4R1' and ident == rid.encode()+bytes(2) and phase == start == end == 0 and
            previous == sha(old[-ENTRY.size:]) and source == expected and session == upload == bytes(32) and
            HEAD.unpack(head) == (len(current)//ENTRY.size, sha(entry)), 'missing durable BOUND-only evidence')


def close():
    prerequisite()
    require((ROUND/'accepted.pass').is_file(), 'missing same-ID completion')
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    require((ROUND/'file-delivery.pass').read_text().strip() == digest(MANIFEST), 'input changed')
    completed, prior_id = l40_completion(ARC/'L40')
    old = (completed/'journal.bin').read_bytes()
    before = valid_values((LOCAL/'user-offline.bin').read_bytes())
    expected_head = valid_values((LOCAL/'user-done.bin').read_bytes())[b'P4_RECOVERY_HEAD']
    with Capture() as cap:
        log = journal(cap)
        require(len(log) == len(old) + 4*ENTRY.size, 'unexpected journal size')
        bound = log[:len(old)+ENTRY.size]
        only_bound(old, bound, before[b'P4_RECOVERY_HEAD'], rid)
        require(sha(bound).hex() == (ROUND/'no-put.pass').read_text().strip(), 'BOUND receipt differs')
        audit_journal(log, expected_head, prior_id)
        audit_journal(log, expected_head, rid)
        expected = baseline()
        expected.update({MANIFEST.name: digest(MANIFEST), 'p4recov.log': sha(log).hex()})
        reboot_and_check_fat(cap, expected)
        check_image(cap)
        folder = LOCAL/('close-'+str(time.time_ns()))
        folder.mkdir()
        current = snapshot(cap, folder/'user.bin')
        expected_values = before.copy()
        expected_values[b'P4_RECOVERY_HEAD'] = expected_head
        require(current == expected_values, 'NVRAM differs')
        require(journal(cap) == log, 'journal changed after reboot')
        (folder/'journal.bin').write_bytes(log)
        (folder/'head.bin').write_bytes(expected_head)
        registered(cap)
        require(not cap.error, 'capture error')
    lock_once(ROUND/'closed.pass', f'FAT={len(expected)} journal={len(log)} entries={len(log)//ENTRY.size} '
              f'journal_sha256={sha(log).hex()} head_sha256={sha(expected_head).hex()} '
              'reboot=1 CFUN=1 CEREG=1_or_5 CGATT=1')


def reboot_pair(cap, expected):
    reboot_and_check_fat(cap, expected)
    cap.at(b'AT+CGMM', rb'^UMA503-V7$')
    boot = cap.send(5, b'AT+CFUN=1,1')
    for mark in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
        cap.wait(6, boot, mark, 55)
    check_image(cap)


def complete(cap, rid, bound, phase):
    require(check_command(command(cap, rid, phase), False, legacy=True) == rid, 'same-ID recovery receipt')
    end = journal(cap)
    head = snapshot(cap, LOCAL/'user-done.bin')[b'P4_RECOVERY_HEAD']
    require(end.startswith(bound) and len(end) == len(bound)+3*ENTRY.size, 'unexpected recovery writes')
    audit_journal(end, head, rid)
    registered(cap)
    lock_once(ROUND/'accepted.pass', 'same ID; outage PUT=0 COMPLETE=0; recovery PUT=1 COMPLETE=1')


def recover(cap, rid, bound):
    gate(cap)
    complete(cap, rid, bound, 'recovered')


def link_evidence():
    prerequisite()
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    fingerprint = digest(MANIFEST)
    for name in ('file-delivery.pass', 'disconnected.once.lock', 'recovered.once.lock'):
        require((ROUND/name).read_text().strip() == fingerprint, 'changed original claim')
    offline_events([r.split('\t', 1)[1].replace('id=V220-L41 ', 'id='+rid+' ')
                    for r in (ROUND/'disconnected.tsv').read_text().splitlines()], rid)
    traces = []
    for path in LOCAL.glob('resume-*.tsv'):
        raw = path.read_bytes()
        if b'P4 FILE begin id=' in raw:
            traces.append(raw)
    trace, = traces
    events = [s.decode('ascii') for s in business_rows(trace)]
    require(events == [f'P4 FILE begin id={rid} bytes={SIZE} part_size=4194304', 'P4 V217 PUT route=LEGACY',
                       f'P4 STAGE SOURCE code=0 value={SIZE}', 'P4 STAGE INIT code=-1002 value=0',
                       f'P4 FILE result id={rid} bytes={SIZE} ret=-1002 FAIL'], 'prior transaction is ambiguous')
    start = trace.index(b'P4 FILE begin id=')
    require(b'SPI DMA READY' in trace[:start] and b'W52 LOCAL ret=0 PASS' in trace[:start] and
            b'SPI DMA task suspended' not in trace[start:] and b'Starting AROM' not in trace[start:],
            'missing prior gate, reboot or terminal SPI suspension')
    transaction = trace[start:]
    resync = re.search(rb'SPI RESYNC begin tid=(\d+) request=(\d+) slot=\d+', transaction)
    require(resync and re.search(rb'SPI RESYNC end tid='+resync[1]+rb' ret=0 count=1', transaction) and
            b'SPI RESYNC PASS tid='+resync[1]+b'; retry same file ID' in transaction and
            b'SPI RX RECOVERY begin reason=-217' in transaction and b'SPI RX RECOVERY end ret=0' in transaction,
            'missing matching two-ended RESYNC proof')
    return rid


def link_bound(cap, rid):
    registered(cap)
    check_image(cap)
    log = journal(cap)
    values = snapshot(cap, LOCAL/('user-link-'+str(time.time_ns())+'.bin'))
    before = valid_values((LOCAL/'user-offline.bin').read_bytes())
    require(values == before, 'user NVRAM changed since BOUND')
    completed, _ = l40_completion(ARC/'L40')
    only_bound((completed/'journal.bin').read_bytes(), log, values[b'P4_RECOVERY_HEAD'], rid)
    require(sha(log).hex() == (ROUND/'no-put.pass').read_text().strip(), 'link failure advanced checkpoint')
    return log


def diagnose_link():
    rid = link_evidence()
    with Capture() as cap:
        log = link_bound(cap, rid)
    lock_once(ROUND/'link-bound.pass', sha(log).hex())


def after_resync():
    rid = link_evidence()
    receipt = json.loads((ROUND/'ledger-after-link-failure.json').read_text(encoding='utf-8-sig'))
    expected = dict(round='V220-L41', method='GET', manifest_sha256=digest(MANIFEST), attempts=1,
                    init=0, put=0, complete=0, http_status=200, result='SERVICE_RETURNED_ERROR',
                    service_indicates_absent=True, service_message='同步会话不存在',
                    uploaded_B=None, contiguous_B=None, pending=None)
    require(all(receipt[k] == v for k, v in expected.items()), 'no authoritative absent-session receipt')
    require(not (ROUND/'after-resync.once.lock').exists(), 'same-generation RESYNC recovery already consumed')
    with Capture() as cap:
        try:
            log = link_bound(cap, rid)
            require(sha(log).hex() == (ROUND/'link-bound.pass').read_text().strip(), 'BOUND receipt differs')
            complete(cap, rid, log, 'after-resync')
        finally:
            archive_lines(cap, 0, LOCAL/('after-resync-'+str(time.time_ns())+'.tsv'))


def done_reentry():
    prerequisite()
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    require((ROUND/'accepted.pass').is_file() and (ROUND/'closed.pass').is_file() and
            not (ROUND/'done-reentry.once.lock').exists(), 'missing completion, ATS reboot, or prior claim')
    receipt = json.loads((ROUND/'ledger-after-complete.json').read_text(encoding='utf-8-sig'))
    expected = dict(round='V220-L41', method='GET', attempts=1, init=0, put=0, complete=0, http_status=200,
                    business_status='00000', sync_status='SYNC_SUCCESS', uploaded_B=SIZE, contiguous_B=SIZE)
    require(all(receipt[k] == v for k, v in expected.items()), 'missing server DONE')
    logpath, = LOCAL.glob('close-*/journal.bin')
    log, head = logpath.read_bytes(), (logpath.parent/'head.bin').read_bytes()
    audit_journal(log, head, rid)
    with Capture() as cap:
        try:
            registered(cap)
            require(journal(cap) == log and snapshot(cap, LOCAL/('user-before-done-'+str(time.time_ns())+'.bin'))
                    [b'P4_RECOVERY_HEAD'] == head, 'cold ATS lost DONE')
            start = len(cap.lines)
            try:
                gate(cap)
            except (TimeoutError, ValueError):
                # ATS reboot drops pair state. A warm R10 may have no fresh BOOT beacon.
                require(any(b'no clocks sent' in row.data for row in cap.lines[start:] if row.port == 4),
                        'unexpected ATS-only gate fault')
                boot = cap.send(5, b'AT+CFUN=1,1')
                for mark in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
                    cap.wait(6, boot, mark, 55)
                gate(cap)
            actual = command(cap, rid, 'done-reentry')
            require(check_command(actual, True, legacy=True) == rid, 'DONE reentry not confirmed')
            require(journal(cap) == log and snapshot(cap, LOCAL/'user-after-done.bin')
                    [b'P4_RECOVERY_HEAD'] == head, 'DONE changed after reentry')
            registered(cap)
            lock_once(ROUND/'done-reentry.pass', 'same ID done=1 PUT=0 COMPLETE=0 unchanged journal and head')
        finally:
            archive_lines(cap, 0, LOCAL/('done-reentry-'+str(time.time_ns())+'.tsv'))


def release():
    prerequisite()
    require(not (ROUND/'released.pass').exists(), 'already released')
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    require((ROUND/'done-reentry.once.lock').read_text().strip() == digest(MANIFEST), 'missing DONE command claim')
    trace, = [p.read_bytes() for p in LOCAL.glob('done-reentry-*.tsv') if b'P4 FILE begin id=' in p.read_bytes()]
    events = [row.decode('ascii') for row in business_rows(trace)]
    if not (ROUND/'done-reentry.pass').exists():
        require(events == [f'P4 FILE begin id={rid} bytes={SIZE} part_size=4194304',
                           'P4 V217 PUT route=LEGACY', f'P4 STAGE SOURCE code=0 value={SIZE}',
                           'P4 STAGE INIT code=-1002 value=0', f'P4 FILE result id={rid} bytes={SIZE} ret=-1002 FAIL']
                and b'SPI DMA task suspended ret=-216; reboot before retry' in trace,
                'unclassified DONE reentry')
    else:
        require(check_command(events, True, legacy=True) == rid, 'invalid DONE success receipt')
    logpath, = LOCAL.glob('close-*/journal.bin')
    log = logpath.read_bytes()
    expected_values = valid_values((logpath.parent/'user.bin').read_bytes())
    audit_journal(log, expected_values[b'P4_RECOVERY_HEAD'], rid)
    folder = LOCAL/('release-'+str(time.time_ns()))
    folder.mkdir()
    with Capture() as cap:
        try:
            require(journal(cap) == log and snapshot(cap, folder/'before.bin') == expected_values,
                    'reentry changed committed log or NVRAM')
            expected = baseline()
            expected.update({MANIFEST.name: digest(MANIFEST), 'p4recov.log': sha(log).hex()})
            reboot_pair(cap, expected)
            require(journal(cap) == log and snapshot(cap, folder/'after.bin') == expected_values,
                    'final restart changed storage')
            registered(cap)
            tid = gate(cap)
            registered(cap)
            require(not cap.error, 'capture failed')
        finally:
            archive_lines(cap, 0, folder/'full.tsv')
    lock_once(ROUND/'released.pass', 'FAT=35 entries=8 CFUN=1 CEREG=1_or_5 CGATT=1 '
              f'local_gate_tid={tid.decode()} bytes={SIZE} CRC32=6abe20cd resent=0 '
              'reentry_PUT=0 reentry_COMPLETE=0 COM4/5/6=closed')


def resume():
    prerequisite()
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    fingerprint = digest(MANIFEST)
    for name in ('file-delivery.pass', 'radio-change.once.lock', 'disconnected.once.lock'):
        require((ROUND/name).read_text().strip() == fingerprint, 'input or original claim differs')
    require((LOCAL/'reserved.lock').read_text().strip() == rid and (ROUND/'network-restored.pass').is_file()
            and (ROUND/'offline-gate.pass').is_file() and not (ROUND/'recovered.once.lock').exists(),
            'prior recovery lock, wrong recording or missing radio receipts')
    rows = [r.split('\t', 1)[1].replace('id=V220-L41 ', 'id='+rid+' ')
            for r in (ROUND/'disconnected.tsv').read_text().splitlines()]
    offline_events(rows, rid)
    completed, _ = l40_completion(ARC/'L40')
    old = (completed/'journal.bin').read_bytes()
    with Capture() as cap:
        try:
            bound = journal(cap)
            head = snapshot(cap, LOCAL/('user-resume-'+str(time.time_ns())+'.bin'))[b'P4_RECOVERY_HEAD']
            only_bound(old, bound, head, rid)
            require(sha(bound).hex() == (ROUND/'no-put.pass').read_text().strip(), 'original BOUND differs')
            expected = baseline()
            expected.update({MANIFEST.name: fingerprint, 'p4recov.log': sha(bound).hex()})
            reboot_pair(cap, expected)
            registered(cap)
            recover(cap, rid, bound)
        finally:
            archive_lines(cap, 0, LOCAL/('resume-'+str(time.time_ns())+'.tsv'))


def run():
    prerequisite()
    require((ROUND/'file-delivery.pass').read_text().strip() == digest(MANIFEST), 'delivery hash')
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    require((LOCAL/'reserved.lock').read_text().strip() == rid, 'recording identity')
    require(not (ROUND/'radio-change.once.lock').exists(), 'prior radio change, inspect phase receipts')
    with Capture() as cap:
        expected = baseline()
        expected[MANIFEST.name] = digest(MANIFEST)
        reboot_pair(cap, expected)
        old = journal(cap)
        oldhead = snapshot(cap, LOCAL/('user-start-'+str(time.time_ns())+'.bin'))[b'P4_RECOVERY_HEAD']
        oldrid = json.loads(L40_MANIFEST.read_bytes())['localFileId']
        audit_journal(old, oldhead, oldrid)
        completed, _ = l40_completion(ARC/'L40')
        require(old == (completed/'journal.bin').read_bytes(), 'baseline changed')
        tid = gate(cap)
        supported = cap.at(b'AT+CFUN=?', rb'^\+CFUN:\s*\(([0-9, -]+)\)')[1]
        require(rf_off_supported(supported), 'RF-off not explicitly supported')
        registered(cap)
        lock_once(ROUND/'radio-change.once.lock', digest(MANIFEST))
        with disconnected(cap):
            lock_once(ROUND/'offline-gate.pass', 'same paired tid='+tid.decode()+' CFUN=4 CGATT=0')
            rows = command(cap, rid, 'disconnected')
            cap.at(b'AT+CFUN?', rb'^\+CFUN:\s*4$')
            cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*0$')
            offline_events(rows, rid)
            bound = journal(cap)
            only_bound(old, bound, snapshot(cap, LOCAL/'user-offline.bin')[b'P4_RECOVERY_HEAD'], rid)
            lock_once(ROUND/'no-put.pass', sha(bound).hex())
        recover(cap, rid, bound)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['stage', 'run', 'restore-network', 'resume', 'diagnose-link',
                                           'after-resync', 'done-reentry', 'close', 'release'])
    args = parser.parse_args()
    require(__debug__, 'assertions required')
    if args.action == 'stage':
        stage()
    elif args.action == 'run':
        run()
    elif args.action == 'close':
        close()
    elif args.action == 'resume':
        resume()
    elif args.action == 'diagnose-link':
        diagnose_link()
    elif args.action == 'after-resync':
        after_resync()
    elif args.action == 'done-reentry':
        done_reentry()
    elif args.action == 'release':
        release()
    else:
        prerequisite()
        require((ROUND/'radio-change.once.lock').is_file(), 'no L41 radio change to recover')
        with Capture() as cap:
            restore(cap)
