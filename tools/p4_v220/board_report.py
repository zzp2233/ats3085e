"""Reverify L40 client, server, command locks and physical journal from local receipts."""
import argparse
import json
import time

from board_accept import Capture, archive_lines, gate, reboot_and_check_fat, saved_state, verify_install
from board_evidence import HEAD, audit_journal, check_command, require, sha
from board_init_recovery import DIAG, business_rows, server_empty
from board_prepare import digest
from board_stage import LOCAL, MANIFEST, MANIFEST_SHA, ROUND
from board_state import PRIVATE, valid_values
from board_vendor import PACKAGE_SHA


def close():
    require(not (ROUND/'HANDOVER_L41.md').exists(), 'bench already handed over')
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    rows = business_rows((LOCAL/'done-ledger/command.tsv').read_bytes())
    require(rows[-1].startswith(b'P4 FILE result id='+rid.encode()+b' bytes=3393986 ret='), 'no query terminal')
    original = LOCAL/'first-recovery'
    folder = LOCAL/('close-'+str(time.time_ns()))
    folder.mkdir()
    with Capture() as cap:
        try:
            cap.send(4, b'\x03')
            time.sleep(.6)
            log, head = saved_state(cap, folder, rid)
            require(log == (original/'journal.bin').read_bytes() and head == (original/'head.bin').read_bytes(),
                    'post-reentry persistent state differs')
            expected = json.loads((LOCAL/'nor.json').read_bytes())
            expected.update({MANIFEST.name: MANIFEST_SHA, 'p4recov.log': sha(log).hex()})
            reboot_and_check_fat(cap, expected)
            start = cap.send(5, b'AT+CFUN=1,1')
            for marker in (b'P4R10 RX precheck=32', b'SPI DMA READY', b'SPI BOOT SYNC V2 ready'):
                cap.wait(6, start, marker, 55)
            tid = gate(cap)
            require(not cap.error, 'final capture interrupted')
        finally:
            archive_lines(cap, 0, folder/'full.tsv')
    (folder/'closed.json').write_text(json.dumps(dict(tid=tid.decode(), fat_entries=len(expected),
        capture=digest(folder/'full.tsv'), head=sha(head).hex(), journal=sha(log).hex())), encoding='ascii')
    print('Final full offline gate passed, DONE and original FAT verified; capture closed.')


def check():
    evidence = verify_install()
    rid = json.loads(MANIFEST.read_bytes())['localFileId']
    server_empty(rid)
    key = sha(rid.encode()).hex()
    locks = PRIVATE/'commands'
    base = LOCAL/'first-recovery'
    journal = (base/'journal.bin').read_bytes()
    head = (base/'head.bin').read_bytes()
    count = audit_journal(journal, head, rid)
    require(count == 4 and HEAD.unpack(head)[0] == 4, 'unexpected record count')
    phases = {}
    final, = LOCAL.glob('close-*/closed.json')
    closed = json.loads(final.read_bytes())
    require(closed['capture'] == digest(final.parent/'full.tsv') and closed['head'] == sha(head).hex() and
            closed['journal'] == sha(journal).hex(), 'final capture or state changed')
    for phase in ('first', 'first-recovery', 'done-reentry', 'done-ledger'):
        d = LOCAL/phase
        lock = locks/(key+'.'+phase+'.lock')
        receipt = json.loads(lock.read_bytes())
        cmd = 'app p4uploadfile /NOR:/p4large35.m4a /NOR:/p4220a.jsn' + (' --ats-tls' if phase == 'first' else '')
        if phase == 'done-ledger':
            cmd = cmd.replace('p4uploadfile', 'p4reconcile')
        require(receipt['binding'] == dict(command=cmd, manifest=MANIFEST_SHA, firmware=PACKAGE_SHA)
                and receipt['boot'] == digest(d/'boot.tsv') and receipt['gate'] == digest(d/'gate.tsv'),
                'lock does not match boot, gate or binding')
        raw = (d/'command.tsv').read_bytes()
        rows = [r.decode('ascii') for r in business_rows(raw)]
        require(raw.count(cmd.encode()+b'\r\n') + raw.count(cmd.encode()+b'\n') == 1, 'expected one command echo')
        if rows[-1].endswith(' PASS'):
            require(check_command(rows, phase != 'first-recovery', legacy=phase != 'done-ledger',
                                  only_ledger=phase == 'done-ledger') == rid, 'success receipt mismatch')
            require((d/'journal.bin').read_bytes() == journal and (d/'head.bin').read_bytes() == head,
                    'terminal persistent snapshot differs')
        else:
            expected = business_rows((LOCAL/'first/command.tsv').read_bytes())
            if phase == 'done-reentry':
                expected[1] = b'P4 V217 PUT route=LEGACY'
            if phase == 'done-ledger':
                expected[1] = b'P4 V217 reconcile only'
            require(business_rows(raw) == expected, 'unclassified terminal')
        phases[phase] = dict(lock_sha256=digest(lock), command_sha256=digest(d/'command.tsv'),
                             boot_sha256=receipt['boot'], gate_sha256=receipt['gate'],
                             entry=cmd, put=sum('P4 STAGE PUT code=' in row for row in rows),
                             complete=sum('P4 STAGE COMPLETE code=' in row for row in rows),
                             result=rows[-1].replace(rid, 'V220-L40'))
    query, = DIAG.glob('query-*/ledger.tsv')
    query_lock = ROUND/'init-ledger-query.once.lock'
    require(query_lock.read_text().strip() == MANIFEST_SHA, 'query lock mismatch')
    phases['init-ledger'] = dict(entry='app p4reconcile /NOR:/p4large35.m4a /NOR:/p4220a.jsn',
        command_sha256=digest(query), lock_sha256=digest(query_lock), put=0, complete=0,
        result=business_rows(query.read_bytes())[-1].decode().replace(rid, 'V220-L40'))
    old_vals = valid_values((LOCAL/'user-before.bin').read_bytes())
    for d in (base, final.parent, LOCAL/'done-reentry/pre-command', LOCAL/'done-ledger/pre-command'):
        vals = valid_values((d/'user.bin').read_bytes())
        require(vals.pop(b'P4_RECOVERY_HEAD') == head and vals == old_vals, 'original user values changed')
    pure, = [p for p in LOCAL.glob('done-reentry-precommand-*') if (p/'pre-command/head.bin').is_file()]
    require((pure/'pre-command/head.bin').read_bytes() == head and
            (pure/'pre-command/journal.bin').read_bytes() == journal and
            (LOCAL/'done-reentry/pre-command/journal.bin').read_bytes() == journal, 'cold-start history differs')
    final_ledger = ROUND/'ledger-after-complete.json'
    server = json.loads(final_ledger.read_text(encoding='utf-8-sig'))
    expected = dict(round='V220-L40', source='host', method='GET', attempts=1, init=0, put=0, complete=0,
                    http_status=200, business_status='00000', sync_status='SYNC_SUCCESS',
                    uploaded_B=3393986, contiguous_B=3393986)
    require(all(server[k] == v for k, v in expected.items()), 'completed server ledger differs')
    for tag in ('first-recovery', 'done-reentry', 'done-ledger'):
        reference = server['board_evidence'][tag]
        for field in ('command_sha256', 'put', 'complete'):
            require(reference[field] == phases[tag][field], 'host receipt references different board evidence')
    return dict(round='V220-L40', installed=evidence, manifest_sha256=MANIFEST_SHA,
                prebody_get=digest(ROUND/'ledger-after-first.json'), bound_sha256=digest(DIAG/'journal.bin'),
                final_host_get=digest(final_ledger), server_sync=server['sync_status'],
                same_id=True, final_health=closed, phases=phases, committed_entries=count, journal_sha256=sha(journal).hex(),
                head_sha256=sha(head).hex(), ats_only_persistence=True, peer_restart_for_business_reentry=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--close', action='store_true')
    if parser.parse_args().close:
        close()
    else:
        print(json.dumps(check(), indent=2, sort_keys=True))
