"""Read-only L149 archive and exact L101 restore-pair verification."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import runpy
from statistics import median
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
STAGE = Path('artifacts/board_test/V2/P4_V2_0')
ARC = ROOT / STAGE
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
OLD = ROOT / '.local/p4_after47'
BUILD = ROOT / '.local/resync01/w52'
L148 = ARC / 'V2.0.23/L148'
L136 = ARC / 'V2.0.24/L136'
LOG_SHA = '3e00be263e0e778cfdc982d60fc9371789cadceafb8e43f61b17daa946062b62'

sys.path[:0] = [str(ROOT / 'tools' / name) for name in ('p4_v220', 'p4_v217', 'p4_v212')]
from board_evidence import AUDIO_SHA, ENTRY, HEAD, SIZE, require, sha
from board_state import valid_values
from vendor_package import Snapshot, build, input_hash, members, verify_package
from peer import deny_network

sys.addaudithook(deny_network)


def obj(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open('rb') as stream:
        result = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def check_list(folder, name='SHA256SUMS.txt', base=None):
    base = base or folder
    count = 0
    for line in (folder / name).read_text(encoding='utf-8-sig').splitlines():
        expected, rel = line.split('  ', 1)
        target = (base / rel).resolve(strict=True)
        require(base in target.parents and digest(target) == expected, 'manifest: ' + rel)
        count += 1
    return count


def write_spans(plan, font_size):
    require(plan['flags'] == [True, True, False], 'ATS storage flags')
    spans = []
    for op, *args in plan['commands']:
        if op not in ('serase', 'swrite'):
            continue
        address = int(args[0], 0)
        length = int(args[1], 0) if op == 'serase' else plan['write_sizes'][str(address)]
        if address == 0x400000 and not length:
            length = font_size
        end = address + length
        require(0 <= address < end <= 0xbe0000 and (end <= 0x1ec000 or address >= 0x1f0000),
                'ATS operation touches FAT, parameter or user NVRAM')
        spans.append([op, address, end])
    require(Counter(row[0] for row in spans) == {'serase': 10, 'swrite': 9}, 'maker operation count')
    return spans


def packages(repack):
    l64 = ARC / 'V2.0.20/L64'
    check_list(l64)
    info = obj(l64 / 'build.json')
    ats = l64 / info['package']
    uma_folder = UMA / STAGE / 'V2.0.17/live'
    uma, = uma_folder.glob('*_LIVE_APP_ONLY.zip')
    elf = BUILD / 'zephyr/zephyr.elf'
    marker = (ARC / 'V2.0.20/L101/verified.pass').read_text().split()
    require(marker[:2] == [info['sha256'], digest(uma)] and digest(elf) == info['elf'], 'L101 pair or ATS ELF')
    require(digest(ats) == info['sha256'] and marker[2:4] == ['journal=22560', 'FAT=74'], 'L101 ATS identity')

    fw = BUILD / '_firmware'
    mother, = fw.glob('*.fw')
    snap = Snapshot(fw, info['mother'], info['inputs'], ats.name,
                    {int(key): value for key, value in info['payloads'].items()})
    require(input_hash(fw / 'bin_orig') == snap.input_sha, 'archived ATS maker inputs')
    with tempfile.TemporaryDirectory() as tmp:
        plan = verify_package(mother, ats, Path(tmp), snap)
    prior_plan = obj(ARC / 'V2.0.23/L110/tmp/plan-L101.json')
    require(plan == prior_plan, 'L101 native plan differs from archived replay')
    spans = write_spans(plan, len(members(ats)[b'fonts.bin']))
    rebuilt = None
    repack_delta = None
    if repack:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / 'work'
            work.mkdir()
            output = root / snap.name
            build(output, work, snap)
            rebuilt = digest(output)
            old_members, new_members = members(ats), members(output)
            require(list(old_members) == list(new_members), 'L64 repack changed ATF member list')
            repack_delta = [name.decode('ascii') for name in old_members if old_members[name] != new_members[name]]
            require(set(repack_delta) <= {'upgrade.fw'}, 'L64 repack changed unrelated ATF members')
            evaluation = root / 'evaluation'
            evaluation.mkdir()
            require(verify_package(mother, output, evaluation, snap) == plan, 'L64 repack changed writer plan')

    flash = runpy.run_path(str(UMA / 'tools/flash503.py'))
    app = flash['validate'](uma.read_bytes(), marker[1])
    peer = OLD / 'L101-peer'
    receipt = (peer / 'adownload.log').read_bytes()
    flash['check_receipt'](receipt, 'COM7')
    size, = re.findall(rb"programming partition 'app'.*?size = 0x([0-9a-fA-F]+)", receipt)
    require(len(app) == 264128 and int(size, 16) == 0x41044 <= 0x80000, 'historical app programming length')
    session = (peer / 'session.log').read_bytes()
    boot = (peer / 'COM6.log').read_bytes()
    app_sha = sha(app).hex()
    require(all(marker in session for marker in (b'adownload rc=0', b'Boot verified via Aboot automatic reboot',
                                                  app_sha.encode())), 'historical UMA auto-start receipt')
    require(all(marker in boot for marker in flash['boot_markers'](app)), 'historical UMA startup markers')
    ats_boot = (OLD / 'ats-L101/COM4.log').read_bytes()
    require(info['version'].encode() in ats_boot and b'fs (/NOR:) init success' in ats_boot, 'historical ATS boot')
    require(info['sha256'] in (OLD / 'ats-L101/firmware.sha256').read_text(), 'historical ATS package receipt')
    require(b'ONENET BOOT' in boot, 'expected OneNET boot evidence missing')
    require(b'p4uploadfile' + bytes(1) in (BUILD / 'zephyr/zephyr.bin').read_bytes(), 'L64 upload entry')
    return elf, {'ats_sha256': info['sha256'], 'ats_version': info['version'], 'ats_elf_sha256': info['elf'],
                 'ats_repack_sha256': rebuilt, 'ats_repack_changed_members': repack_delta,
                 'ats_live_upload_entry': True,
                 'ats_proposed_spans_end_exclusive': spans, 'ats_l101_actions_console_bytes':
                 (OLD / 'ats-L101/actions-console.log').stat().st_size,
                 'uma_sha256': marker[1], 'uma_app_sha256': app_sha, 'uma_app_bytes': len(app),
                 'uma_logged_programming_bytes': int(size, 16), 'uma_app_only_and_auto_restart_historical': True,
                 'uma_onenet_boot_historical': True, 'uma_app_partition': [0x37a000, 0x80000]}


def ledger(path, state):
    value = obj(path)
    expected = {'complete': ('00000', 'SYNC_SUCCESS', SIZE, SIZE, False),
                'zero': ('00000', 'SYNCING', 0, 0, False),
                'absent': ('B0001', None, None, None, True)}[state]
    require(value['method'] == 'GET' and tuple(value[k] for k in
            ('status', 'state', 'uploaded', 'continuous', 'absent')) == expected, 'GET receipt: ' + str(path))


def protection():
    hashes = [check_list(folder) for folder in (L148, UMA / STAGE / 'V2.0.23/L148', L136)]
    historical_locks = obj(L148 / 'tmp/historical-locks.json')
    current_locks = {str(path.relative_to(ARC)): digest(path) for path in ARC.glob('V*/L*/*.lock')
                     if path.parent != L148 and path.parent.name != 'L149'}
    require(current_locks == historical_locks, 'archived lock set changed after L148 baseline')
    last_locks = {path.name: digest(path) for path in L148.glob('*.lock')}
    require(set(last_locks) == {'ats-install.once.lock', 'uma-install.once.lock', 'open-fixture.once.lock'},
            'L148 lock set')
    latest = L148 / 'protection/after-shot'
    log = (latest / 'journal.bin').read_bytes()
    values = valid_values((latest / 'user.bin').read_bytes())
    anchor = values[b'P4_RECOVERY_HEAD']
    count, head_hash = HEAD.unpack(anchor)
    require(count == 169 and len(log) == count * ENTRY.size and sha(log).hex() == LOG_SHA, 'latest P4R1 geometry')
    for phase in ('before', 'after-ats', 'after-uma', 'after-shot'):
        folder = L148 / 'protection' / phase
        require((folder / 'journal.bin').read_bytes() == log
                and valid_values((folder / 'user.bin').read_bytes()) == values, 'L148 storage: ' + phase)
    require((L136 / 'tmp/after-local-journal.bin').read_bytes() == log and
            valid_values((L136 / 'tmp/after-local-user.bin').read_bytes()) == values, 'L136 protection baseline')
    old_log = (OLD / 'L98.log').read_bytes()
    require(len(old_log) == 22560 and log.startswith(old_log), 'L101 history prefix')
    require(valid_values((OLD / 'L101-user.bin').read_bytes())[b'P4_RECOVERY_HEAD'] ==
            HEAD.pack(141, sha(old_log[-ENTRY.size:])), 'L101 archived head')

    phases = defaultdict(list)
    previous = bytes(32)
    for offset in range(0, len(log), ENTRY.size):
        entry = log[offset:offset + ENTRY.size]
        magic, key, link, phase, start, end, source, _, _ = ENTRY.unpack(entry)
        require(magic == b'P4R1' and link == previous and phase <= 3 and
                re.fullmatch(rb'[0-9]{14}\0\0', key), 'P4R1 entry/link')
        previous = sha(entry)
        phases[key].append((phase, start, end, source))
    require(previous == head_hash, 'P4R1 independent latest NVRAM head')
    fat = obj(L136 / 'tmp/fat-after-ats.json')
    require(len(fat) == 84 and fat['p4recov.log'] == LOG_SHA and fat['p4large35.m4a'] == AUDIO_SHA
            and 'FAT inventory=True' in (latest / 'verified.pass').read_text(), 'latest FAT evidence')
    counts = Counter(str(rows[-1][0]) for rows in phases.values())
    require(counts == {'0': 11, '1': 1, '3': 39}, 'latest checkpoint states')

    manifests = {'L59': OLD / 'loss/p422059.jsn',
                 'L133': ARC / 'V2.0.24/L133/tmp/p4224133.jsn',
                 'L135': ARC / 'V2.0.24/L135/tmp/p4224135.jsn'}
    records = {k: obj(v) for k, v in manifests.items()}
    for name, phase in [('L59', 1), ('L133', 3), ('L135', 0)]:
        record = records[name]
        key = record['localFileId'].encode() + bytes(2)
        state = phases[key][-1]
        source = sha(sha(key[:15] + AUDIO_SHA.encode()) + SIZE.to_bytes(4, 'little'))
        require(state[0] == phase and state[3] == source, 'record phase or input binding: ' + name)
    ledger(ARC / 'V2.0.20/L59/ledger.json', 'zero')
    ledger(ARC / 'V2.0.20/L59/reentry.json', 'zero')
    ledger(ARC / 'V2.0.23/L130/original-id-ledger.json', 'absent')
    ledger(L136 / 'original-id-ledger.json', 'absent')
    return log, anchor, records, {'manifest_files_verified': hashes, 'historical_locks': len(historical_locks),
           'l148_locks': last_locks, 'journal_sha256': LOG_SHA, 'records': count, 'bytes': len(log),
           'fat_entries': len(fat), 'valid_nvram_keys': len(values), 'terminal_phases': counts,
           'open_put_intent': 'L59', 'l59_last_known_receipt': 'SYNCING, zero bytes'}


def current_pair():
    ats = L148.with_name('L146')
    uma = UMA / STAGE / 'V2.0.23/L146'
    installed = obj(L148 / 'installed.json')
    flash = runpy.run_path(str(UMA / 'tools/flash503.py'))
    results = {}
    for side, root, folder in [('ats', ROOT, ats), ('uma', UMA, uma)]:
        count = check_list(folder, 'source.sha256', root)
        info = obj(folder / 'build.json')
        package = folder / info['package']
        require(digest(package) == info['sha256'] == installed[side + '_sha256'], 'L148 installed package: ' + side)
        results[side] = {'sha256': info['sha256'], 'source_files_checked': count}
    flash['validate'](package.read_bytes(), info['sha256'])
    ats_info = obj(ats / 'build.json')
    ats_package = ats / ats_info['package']
    plan = obj(ats / 'write-plan.json')
    require(plan == obj(L148 / 'tmp/plan-R2.json'), 'L148 staged ATS plan')
    spans = write_spans(plan, len(members(ats_package)[b'fonts.bin']))
    expected_actual = []
    for op, address, end in spans:
        chunk = 0x100000 if op == 'swrite' else end - address
        for start in range(address, end, chunk):
            expected_actual.append(['write' if op == 'swrite' else 'erase', start, min(chunk, end - start)])
    require(expected_actual == obj(L148 / 'tmp/ats-write-actual.json'), 'L148 actual ATS write split')
    results['ats']['actual_operations'] = len(expected_actual)
    flash['check_receipt']((L148 / 'tmp/uma-flash/adownload.log').read_bytes(), 'COM7')
    require(installed['application_isolation_verified'] and installed['pair_ready'] and
            installed['storage_checked'] and installed['chain_records'] == 169, 'L148 installed gate')
    return results


def replay(elf, log, anchor, records):
    """Run the actual L64 checkpoint symbol with read-only mock FAT and NVRAM."""
    from offline import Device, BASE, RECORD, R, pack, UC_HOOK_CODE, UC_ARM_REG_PC, UC_ARM_REG_LR

    class Checkpoint(Device):
        def __init__(self, data, head, record):
            super().__init__(elf, SimpleNamespace(stdout=io.BytesIO(bytes(8))))
            self.data, self.head, self.offset = data, head, None
            self.work = BASE + 0x4000
            ident, audio = BASE + 0x2000, BASE + 0x2200
            self.u.mem_write(ident, record['localFileId'].encode() + bytes(2))
            self.u.mem_write(audio, record['sha256'].encode() + b'\0')
            self.u.mem_write(RECORD, pack(0, 0, record['fileSize'], 0, ident, 0, 0, 0, audio, 0))
            for name in ('fs_open', 'fs_close', 'fs_seek', 'fs_read', 'fs_tell',
                         'nvram_config_get', 'fs_write', 'fs_sync', 'nvram_config_set'):
                addr = self.s.get(name)
                if addr:
                    self.u.hook_add(UC_HOOK_CODE, self.storage, name, begin=addr, end=addr)

        def storage(self, u, pc, size, op):
            a, b, n = [u.reg_read(reg) for reg in R[:3]]
            ret = 0
            if op == 'nvram_config_get':
                require(bytes(u.mem_read(a, 17)) == b'P4_RECOVERY_HEAD\0' and n >= len(self.head), 'NVRAM query')
                u.mem_write(b, self.head)
                ret = len(self.head)
            elif op == 'fs_open':
                require(bytes(u.mem_read(b, 18)) == b'/NOR:/P4RECOV.LOG\0' and n == 1, 'file open is not read-only')
                self.offset = 0
            elif op == 'fs_seek':
                require(self.offset is not None and n in (0, 2), 'seek mode')
                self.offset = (len(self.data) if n == 2 else 0) + b
            elif op == 'fs_tell':
                ret = self.offset
            elif op == 'fs_read':
                block = self.data[self.offset:self.offset + n]
                u.mem_write(b, block)
                self.offset += len(block)
                ret = len(block)
            elif op == 'fs_close':
                self.offset = None
            else:
                raise ValueError('checkpoint attempted storage write: ' + op)
            u.reg_write(R[0], ret)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def check(data, head, record, expected_ok):
        model = Checkpoint(data, head, record)
        rc = model.call('p4_checkpoint_open', model.work, RECORD)
        require((rc == 0) == expected_ok and model.offset is None, 'unexpected actual L64 checkpoint return')
        return rc

    results = {key: check(log, anchor, record, True) for key, record in records.items()}
    changed = bytearray(log)
    changed[ENTRY.size + 20] ^= 1
    results.update(truncated=check(log[:-1], anchor, records['L133'], False),
                   bad_link=check(bytes(changed), anchor, records['L133'], False),
                   old_log_latest_head=check(log[:141 * ENTRY.size], anchor, records['L133'], False),
                   latest_log_old_head=check(log, HEAD.pack(141, sha(log[140 * ENTRY.size:141 * ENTRY.size])),
                                             records['L133'], False),
                   wrong_binding=check(log, anchor, dict(records['L133'], sha256='0' * 64), False))
    return results


def performance():
    stage = ARC / 'V2.0.18'
    rows = {}
    with (stage / 'live-L91.csv').open(newline='', encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            tag = 'L' + row['test_id'].split('-L')[1]
            folder = stage / tag
            ledger(folder / 'ledger.json', 'complete')
            events = [(int(t), value) for t, _, value in
                      (line.split('	', 2) for line in (folder / 'events.tsv').read_text().splitlines()
                       if line.strip() and not line.startswith('HOST_CAPTURE '))]
            require(sum(value.startswith('P4 STAGE PUT code=200 ') for _, value in events) == 1 and
                    sum(value.startswith('P4 STAGE COMPLETE code=200 ') for _, value in events) == 1,
                    'PUT/COMPLETE count ' + tag)
            source, = (t for t, value in events if value.startswith('P4 STAGE SOURCE code=0 '))
            init = next(t for t, value in events if value.startswith('P4 STAGE INIT code=200 '))
            rows[tag] = result(row['route'], (init - source) / 1e9,
                               (int(row['body1_ms']) - int(row['body0_ms'])) / 1000,
                               (int(row['end_ms']) - int(row['start_ms'])) / 1000)
    for step, tag in [('23', 'L127'), ('23', 'L128'), ('24', 'L133')]:
        folder = ARC / ('V2.0.' + step) / tag
        ledger(folder / 'ledger.json', 'complete')
        windows = obj(folder / 'windows.json')
        board = windows['board_ms']
        rows[tag] = result('migration' if tag != 'L128' else 'original control',
                           *(board[k] / 1000 for k in ('first_init', 'body', 'total')))
        rows[tag]['host_total_s'] = windows['host_ms']['total'] / 1000
    require(len(rows) == 11, 'performance row count')
    return {'rows': rows, 'medians': {route: {column: median(row[column] for row in rows.values()
            if row['route'] == route) for column in ('init_s', 'body_s', 'total_s', 'body_mbps')}
            for route in ('A', 'B')}}


def result(route, init, body, total):
    rate = SIZE * 8 / 1e6 / body
    return {'route': route, 'init_s': init, 'body_s': body, 'total_s': total, 'body_mbps': rate,
            'total_mbps': SIZE * 8 / 1e6 / total, 'receiver_full': True,
            'meets': {'original_3_to_5_body': 3 <= rate <= 5, '5_and_12': rate >= 5 and total <= 12,
                      '6_and_10': rate >= 6 and total <= 10, '8_and_7': rate >= 8 and total <= 7}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repack', action='store_true', help='rebuild the L64 wrapper in temporary storage')
    args = parser.parse_args()
    require(__debug__, 'run without optimization')
    elf, package_result = packages(args.repack)
    log, anchor, records, storage_result = protection()
    report = {'restore_authorized': False, 'package': package_result, 'storage': storage_result,
              'historical_l148_install': current_pair(),
              'l64_arm_read_only_replay': replay(elf, log, anchor, records), 'performance': performance()}
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
