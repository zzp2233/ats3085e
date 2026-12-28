"""Offline review of local client receipts and P4R1 storage snapshots."""
import argparse
import hashlib
import json
import os
import re
import struct
from pathlib import Path

SIZE = 3393986
AUDIO_SHA = '60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631'
ENTRY = struct.Struct('<4s16s32sIII32s32s32s')
HEAD = struct.Struct('<I32s')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).digest()


def claim_command(locks, phase, manifest, round_tag, fw_sha, boot_receipt, gate_receipt, legacy=False):
    """Called by the future exclusive capture owner immediately before UART write.

    locks is the fixed private V220 registry shared by all rounds. The caller
    has verified the referenced boot, gate and preceding terminal evidence.
    """
    require(phase in ('first', 'first-recovery', 'done-reentry', 'done-ledger') and re.fullmatch(r'L[1-9][0-9]*(?:_[0-9]+)?', round_tag),
            'invalid phase or round')
    require(all(re.fullmatch(r'[0-9a-f]{64}', value) for value in (fw_sha, boot_receipt, gate_receipt)),
            'missing evidence digest')
    raw = manifest.read_bytes()
    record = json.loads(raw)
    rid = record['localFileId']
    require(re.fullmatch(r'[0-9]{14}', rid) and re.fullmatch(r'p4[a-z0-9]{1,6}\.jsn', manifest.name),
            'invalid ID or FAT manifest name')
    require((record['originalFileName'], record['sha256'], record['fileSize'], record['partSize']) ==
            ('p4large35.m4a', AUDIO_SHA, SIZE, 4194304), 'wrong controlled input')
    command = f'app p4uploadfile /NOR:/p4large35.m4a /NOR:/{manifest.name} --ats-tls'
    if legacy:
        require(phase in ('first-recovery', 'done-reentry'), 'legacy route outside verified recovery')
        command = command.rsplit(' ', 1)[0]
    if phase == 'done-ledger':
        require(not legacy, 'reconcile has its own command')
        command = f'app p4reconcile /NOR:/p4large35.m4a /NOR:/{manifest.name}'
    binding = dict(firmware=fw_sha, manifest=sha(raw).hex(), command=command)
    key = sha(rid.encode('ascii')).hex()
    if phase != 'first':
        previous = locks / (key + '.first.lock')
        recovery = locks / (key + '.first-recovery.lock')
        if phase == 'done-reentry' and recovery.is_file():
            previous = recovery
        if phase == 'done-ledger':
            previous = locks/(key+'.done-reentry.lock')
        first = json.loads(previous.read_bytes())
        expected_prior = dict(binding)
        if phase == 'done-ledger':
            expected_prior['command'] = command.replace('p4reconcile', 'p4uploadfile')
        if phase == 'first-recovery' and legacy:
            expected_prior['command'] = command + ' --ats-tls'
        require(first['binding'] == expected_prior and first['boot'] != boot_receipt and first['gate'] != gate_receipt,
                'different binding or reused boot/gate')
    with (locks / (key + '.' + phase + '.lock')).open('x', encoding='ascii') as stream:
        json.dump(dict(binding=binding, round=round_tag, boot=boot_receipt, gate=gate_receipt), stream)
        stream.flush()
        os.fsync(stream.fileno())
    return command


def receipts(path):
    """One command per timestamped COM4 file. Keep identifiers in memory only."""
    rows = []
    last = 0
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        stamp, sep, msg = line.partition('\t')
        require(sep and re.fullmatch(r'\d+(?:\.\d+)?', stamp), 'invalid capture timestamp')
        now = float(stamp)
        require(now >= last, 'out-of-order capture')
        last = now
        if msg.startswith(('P4 STAGE ', 'P4 FILE ', 'P4 V217 ')):
            rows.append(msg)
    return rows


def check_command(rows, done, legacy=False, only_ledger=False):
    require(rows, 'missing command')
    begin = re.fullmatch(r'P4 FILE begin id=([0-9]{14}) bytes=3393986 part_size=4194304', rows[0])
    require(begin, 'missing single recording begin')
    rid = begin[1]
    full = f'P4 FILE PROGRESS uploaded={SIZE} contiguous={SIZE} total={SIZE} pending=0 done='
    init = r'P4 STAGE INIT code=200 value=[1-9][0-9]*'
    route = 'LEGACY' if legacy else 'ATS_TLS'
    require(not only_ledger or (done and not legacy), 'reconcile is only accepted for DONE')
    marker = 'P4 V217 reconcile only' if only_ledger else 'P4 V217 PUT route='+route
    sequence = [re.escape(rows[0]), marker, f'P4 STAGE SOURCE code=0 value={SIZE}', init]
    if done:
        sequence.append(full + '1')
    else:
        sequence.extend([
            f'P4 FILE PROGRESS uploaded=0 contiguous=0 total={SIZE} pending=1 done=0',
            f'P4 STAGE PART_RANGE code=0 value={SIZE}'])
        if not legacy:
            sequence.extend([
                r'P4 STAGE PUT_REPLY code=2[0-9]{2} value=[0-9]+',
                'P4 STAGE PUT_CLOSE_NOTIFY code=0 value=0', 'P4 STAGE PUT_RELEASE code=0 value=1',
                f'P4 STAGE PUT_HTTP code=2[0-9]{{2}} value={SIZE}',
            ])
        sequence.extend([r'P4 STAGE PUT code=2[0-9]{2} value=0', init, full + '0',
                         r'P4 STAGE COMPLETE code=2[0-9]{2} value=[1-9][0-9]*'])
    sequence.extend([f'P4 STAGE SYNC_SUCCESS code=0 value={SIZE}',
                     f'P4 FILE result id={rid} bytes={SIZE} ret=0 PASS'])
    require(len(rows) == len(sequence) and all(re.fullmatch(p, r) for p, r in zip(sequence, rows)),
            'incomplete, unexpected or repeated business event')
    return rid


def audit_journal(log, anchor, rid):
    require(len(anchor) == HEAD.size, 'invalid NVRAM head size')
    count, expected = HEAD.unpack(anchor)
    require(count > 0 and len(log) == count * ENTRY.size, 'journal length disagrees with head')
    previous = bytes(32)
    target = rid.encode('ascii') + bytes(2)
    source = sha(sha(target[:15] + AUDIO_SHA.encode('ascii')) + struct.pack('<I', SIZE))
    states = []
    authorities = set()
    for offset in range(0, len(log), ENTRY.size):
        entry = log[offset:offset + ENTRY.size]
        version, key, link, phase, start, end, recording, session, upload = ENTRY.unpack(entry)
        require(version == b'P4R1' and re.fullmatch(rb'[0-9]{14}\x00\x00', key)
                and link == previous and phase <= 3, 'invalid P4R1 record or link')
        previous = sha(entry)
        if key == target:
            require(recording == source, 'recording binding mismatch')
            states.append((phase, start, end))
            if phase:
                authorities.add((session, upload))
    require(previous == expected, 'independent NVRAM head mismatch')
    require(states == [(0, 0, 0), (1, 0, SIZE), (2, 0, SIZE), (3, 0, SIZE)]
            and len(authorities) == 1, 'expected normal single-part history for this recording')
    return count


def completed_pair(first, second, manifest, before_log, before_head, after_log, after_head):
    rid = check_command(receipts(first), False)
    require(check_command(receipts(second), True) == rid, 'different recording after restart')
    record = json.loads(manifest.read_bytes())
    require((record['localFileId'], record['sha256'], record['fileSize'], record['partSize']) ==
            (rid, AUDIO_SHA, SIZE, 4194304), 'manifest mismatch')
    log, head = before_log.read_bytes(), before_head.read_bytes()
    count = audit_journal(log, head, rid)
    require(after_log.read_bytes() == log and after_head.read_bytes() == head, 'DONE snapshot changed')
    print(f'RECEIPTS MATCH first_body={SIZE} reentry_body=0 reentry_complete=0 journal_entries={count}')
    print('Verify separate boot, locks, capture continuity and board identity in the run record.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('first', 'second', 'manifest', 'before_log', 'before_head', 'after_log', 'after_head'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    completed_pair(**vars(args))
