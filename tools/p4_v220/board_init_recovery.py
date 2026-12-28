"""L40 pre-body recovery evidence using the bound device and the normal INIT ledger."""
import json
import re
import struct
import time

from board_accept import Capture, archive_lines, gate, reboot_and_check_fat, verify_install
from board_evidence import AUDIO_SHA, ENTRY, HEAD, SIZE, require, sha
from board_install import lock_once
from board_stage import LOCAL, MANIFEST, MANIFEST_SHA, ROUND
from board_state import journal, snapshot
from board_prepare import digest

DIAG = LOCAL/'init-diagnosis'


def bound(log, head, rid):
    key = rid.encode('ascii')
    source = sha(sha(key+b'\0'+AUDIO_SHA.encode()) + struct.pack('<I', SIZE))
    require(len(log) == ENTRY.size and ENTRY.unpack(log) ==
            (b'P4R1', key+bytes(2), bytes(32), 0, 0, 0, source, bytes(32), bytes(32)) and
            HEAD.unpack(head) == (1, sha(log)), 'expected only the valid same-ID initial BOUND record')


def business_rows(data):
    return [m[1] for row in data.splitlines()
            for m in [re.search(rb'^\d+\t4\t.*?(P4 (?:FILE |V217 |STAGE ).*)$', row)] if m]


def failed_before_body(rid):
    raw = (LOCAL/'first/command.tsv').read_bytes()
    key = rid.encode()
    require(business_rows(raw) == [
        b'P4 FILE begin id='+key+b' bytes=3393986 part_size=4194304',
        b'P4 V217 PUT route=ATS_TLS', b'P4 STAGE SOURCE code=0 value=3393986',
        b'P4 STAGE INIT code=-1002 value=0', b'P4 FILE result id='+key+b' bytes=3393986 ret=-1002 FAIL'
    ] and b'SPI DMA task suspended ret=-216; reboot before retry' in raw, 'unexpected first outcome')
    bound((DIAG/'journal.bin').read_bytes(), (DIAG/'head.bin').read_bytes(), rid)


def server_empty(rid):
    failed_before_body(rid)
    receipt = ROUND/'ledger-after-first.json'
    require(digest(receipt) == '8656cedfed43572dae251ef2f9c2fd3ed9f2124e6cc674c4a07777db854a7c56',
            'changed authoritative L40 query receipt')
    result = json.loads(receipt.read_text(encoding='utf-8-sig'))
    required = dict(round='V220-L40', method='GET', attempts=1, http_status=200, business_status='00000',
                    sync_status='SYNCING', uploaded_B=0, contiguous_B=0, init=0, put=0, complete=0)
    require(all(result[k] == v for k, v in required.items()), 'server has not confirmed zero progress')
    ledger, = DIAG.glob('query-*/ledger.tsv')
    original = business_rows((LOCAL/'first/command.tsv').read_bytes())
    original[1] = b'P4 V217 reconcile only'
    require(business_rows(ledger.read_bytes()) == original, 'later client query had another outcome')


def reconcile():
    require(not (ROUND/'HANDOVER_L41.md').exists() and not (ROUND/'init-ledger-query.once.lock').exists(),
            'L40 query already used or bench released')
    verify_install()
    require(digest(MANIFEST) == MANIFEST_SHA, 'changed manifest')
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    failed_before_body(rid)
    folder = DIAG/('query-'+str(time.time_ns()))
    folder.mkdir()
    with Capture() as cap:
        try:
            cap.send(4, b'\x03')
            time.sleep(.6)
            vals = snapshot(cap, folder/'user.bin')
            bound(journal(cap), vals[b'P4_RECOVERY_HEAD'], rid)
            expected = json.loads((LOCAL/'nor.json').read_bytes())
            expected.update({MANIFEST.name: MANIFEST_SHA, 'p4recov.log': digest(DIAG/'journal.bin')})
            reboot_and_check_fat(cap, expected)
            # The actual R10 fault terminal requires a normal modem reboot to resume.
            start = cap.send(5, b'AT+CFUN=1,1')
            for marker in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
                cap.wait(6, start, marker, 55)
            gate(cap)
            lock_once(ROUND/'init-ledger-query.once.lock', MANIFEST_SHA)
            offset = cap.send(4, b'app p4reconcile /NOR:/p4large35.m4a /NOR:/p4220a.jsn')
            try:
                cap.wait(4, offset, rb'P4 FILE result id='+rid.encode()+rb' bytes=3393986 ret=-?\d+ (?:PASS|FAIL)', 240)
                time.sleep(11.1)
            finally:
                archive_lines(cap, offset, folder/'ledger.tsv')
            rows = business_rows((folder/'ledger.tsv').read_bytes())
            require(len(rows) == 7 and rows[:3] == [b'P4 FILE begin id='+rid.encode()+b' bytes=3393986 part_size=4194304',
                    b'P4 V217 reconcile only', b'P4 STAGE SOURCE code=0 value=3393986'] and
                    re.fullmatch(rb'P4 STAGE INIT code=200 value=[1-9][0-9]*', rows[3]) and
                    rows[4] == b'P4 FILE PROGRESS uploaded=0 contiguous=0 total=3393986 pending=1 done=0' and
                    rows[5] == b'P4 STAGE PUT_UNCONFIRMED code=-1009 value=200' and
                    rows[6] == b'P4 FILE result id='+rid.encode()+b' bytes=3393986 ret=-1009 FAIL', 'review ledger result')
            require(not cap.error, 'capture error')
            bound(journal(cap), snapshot(cap, folder/'after.bin')[b'P4_RECOVERY_HEAD'], rid)
            lock_once(ROUND/'init-ledger-empty.pass', digest(folder/'ledger.tsv'))
        finally:
            archive_lines(cap, 0, folder/'full.tsv')


if __name__ == '__main__':
    reconcile()
