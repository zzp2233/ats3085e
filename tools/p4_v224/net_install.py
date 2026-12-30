"""Offline admission and receipt gates for a single protected P4 pair installation.

The bench runner owns dispatch, authenticated operator approval, and raw capture.
Use one dedicated workspace per attempt. Approval pins writes, initial_pair, and
pre_install_tid. timeline.json uses the same monotonic clock as local-uart.tsv.
event_ns is the intent or receipt time, and start_ns marks each write or boot.
"""
import argparse
import json
from pathlib import Path

import net_protection as guard
from model import canonical, is_sha, require


WRITE_ORDERS = (('ats',), ('uma',), ('ats', 'uma'))
POST_WRITE = ('ats-ready', 'uma-ready', 'local-intent', 'local-verified')


def stages_for(writes):
    return tuple(stage for end in writes for stage in
                 (end + '-intent', end + '-written', *(end + '-post-' + step for step in POST_WRITE)))


STAGES = stages_for(('ats', 'uma'))


def snapshot(folder):
    return ((folder / 'journal.bin').read_bytes(),
            guard.audit.effective_values((folder / 'user.bin').read_bytes()),
            json.loads((folder / 'fat.json').read_bytes()))


def storage_check(before, after):
    """A firmware installation must preserve the entire latest admitted snapshot."""
    return guard.verify_append(before, after, [])


def read_json(path):
    return json.loads(path.read_bytes())


def protection(directory, before):
    count = storage_check(before, snapshot(directory))
    proof = read_json(directory / 'readback.json')
    require(proof.get('app_samples') == 3 and proof.get('parameter_pages') == 2 and
            proof.get('nvram_reads') == 2 and proof.get('both_fats_verified') is True,
            'incomplete APP, parameter, NVRAM or dual FAT readback')
    return count


def advance(workspace, refs, approval, stage, evidence, before):
    """Persist one stage, returning a receipt only for the winning caller.

    Approval, snapshot and metadata come from the runner's audited bindings.
    Never reuse a workspace after a lost or failed action. Reconcile its receipt.
    """
    require(stage in STAGES, 'unknown stage')
    workspace = Path(workspace).resolve(strict=True)
    evidence = Path(evidence).resolve(strict=True)
    require(workspace.is_dir() and evidence.is_dir() and workspace != evidence,
            'dedicated workspace and evidence directory required')
    pair = approval.get('pair')
    require(pair in refs and approval.get('approved') is True and
            isinstance(approval.get('attempt'), str) and approval['attempt'].strip() and
            is_sha(approval.get('operator_release_sha256')), 'missing explicit pair approval')
    ref = refs[pair]
    require(tuple(approval.get('packages', ())) == ref['pair'] and
            tuple(guard.digest(ref[key]) for key in ('package', 'zip')) == ref['pair'],
            'wrong pair or changed package')
    writes = approval.get('writes')
    require(isinstance(writes, list) and tuple(writes) in WRITE_ORDERS,
            'approve ATS only, UMA only, or ATS then UMA writes')
    stages = stages_for(writes)
    initial_pair = approval.get('initial_pair')
    baseline_tid = approval.get('pre_install_tid')
    require(initial_pair in refs and type(baseline_tid) is int and baseline_tid > 0,
            'verified initial pair and pre-install BOOT/PAIR tid required')
    require(stage in stages, 'stage is outside the approved writes')
    end = stage.split('-', 1)[0]
    target = workspace / (stage + '.json')
    require(not target.exists(), 'existing stage or intent: reconcile original evidence')
    index = stages.index(stage)
    expected = {name + '.json' for name in stages[:index]}
    require({path.name for path in workspace.iterdir()} == expected, 'missing or out-of-order stage evidence')
    receipt = dict(approval_sha256=guard.sha(canonical(approval).encode('ascii')),
                   baseline_sha256=guard.sha(canonical([guard.sha(before[0]),
                       sorted((key.hex(), value.hex()) for key, value in before[1].items()), before[2]]).encode('ascii')),
                   stage=stage, write_end=end, installation_complete=index == len(stages)-1)
    prior = None
    history = {}
    for previous in stages[:index]:
        path = workspace / (previous + '.json')
        row = read_json(path)
        require(row.get('stage') == previous and row.get('previous_sha256') == prior and
                all(row.get(key) == receipt[key] for key in ('approval_sha256', 'baseline_sha256')),
                'stage chain or baseline mismatch')
        prior = guard.digest(path)
        history[previous] = row
    receipt['previous_sha256'] = prior
    previous_ns = history[stages[index-1]]['event_ns'] if index else 0
    action = read_json(evidence / 'timeline.json')
    event_ns = timestamp(action, 'event_ns')
    require(event_ns > previous_ns, 'stage time reuses or precedes the previous stage')
    receipt['event_ns'] = event_ns
    if index == 0:
        admission_raw = (evidence / 'admission.json').read_bytes()
        admission = json.loads(admission_raw)
        receipt['admission_sha256'] = guard.sha(admission_raw)
        require(admission.get('bench_exclusive') is True and admission.get('no_pending_action') is True and
                admission.get('identity_verified') is True, 'exclusive admission evidence missing')
        admission_count = storage_check(before, snapshot(evidence))
        samples = approval.get('remaining_samples')
        budget = admission.get('network_capacity_bytes')
        require(type(samples) is int and 0 <= samples <= 9 and
                budget == len(before[0]) + samples * 4 * guard.audit.ENTRY.size and
                budget <= guard.NETWORK_JOURNAL_LIMIT and admission.get('fat_capacity_verified') is True,
                'network journal capacity not verified')
        receipt['records'] = admission_count
    if stage.endswith(('-written', '-ready')):
        start_ns = timestamp(action, 'start_ns')
        require(previous_ns < start_ns < event_ns,
                'new startup must follow the write or preceding readiness' if stage.endswith('-ready') else
                'writer capture must start after its intent')
        receipt['start_ns'] = start_ns
    if stage == 'ats-written':
        raw = (evidence / 'COM4.log').read_bytes()
        log = (evidence / 'writer.log').read_bytes()
        spans = guard.actual_spans(raw)
        require(spans == ref['spans'] and b'EXIT=0' in log and
                (evidence / 'firmware.sha256').read_bytes().split()[0].decode('ascii') == ref['pair'][0],
                'ATS writer evidence mismatch')
        receipt['serial_sha256'] = guard.sha(raw)
        receipt['writer_sha256'] = guard.sha(log)
        guard.ats_receipt(ref['plan'], raw, spans, ref['pair'][0], ref['version'],
                          (evidence / 'firmware.sha256').read_bytes(), log)
    if stage == 'uma-written':
        from flash_boards import load_uma
        raw = (evidence / 'adownload.log').read_bytes()
        load_uma(guard.UMA).check_receipt(raw, 'COM7')
        session = (evidence / 'writer.log').read_bytes()
        require(any(line.strip().endswith((b'adownload rc=0', b'aboot SDK rc=0')) for line in session.splitlines()) and
                any(line.endswith(b'APP_ONLY.zip SHA256=' + ref['pair'][1].encode())
                for line in session.splitlines()), 'UMA downloader session receipt missing')
        require((evidence / 'package.sha256').read_text().strip() == ref['pair'][1], 'UMA receipt package mismatch')
        receipt['writer_sha256'] = guard.sha(raw)
    if stage.endswith('-ready'):
        status = read_json(evidence / 'startup.json')
        ats = stage.endswith('-ats-ready')
        written_end = 'ats' if ats else 'uma'
        active_ref = ref if written_end + '-written' in history else refs[initial_pair]
        boot = (evidence / ('ats-boot.log' if ats else 'COM6.log')).read_bytes()
        if ats:
            markers = (active_ref['version'].encode(), b'fs (/NOR:) init success', b'spi2_rc=0')
            require(all(status.get(key) is True for key in ('msc_ejected', 'nor_remounted', 'bluetooth_ready')),
                    'ATS disk ejection, remount or Bluetooth evidence missing')
        else:
            markers = active_ref['markers']
            require(status.get('independent_restart') is True and
                    status.get('usb') == 'normal' and status.get('model') == 'UMA503-V7',
                    'UMA independent start did not reach normal USB and model')
        require(all(marker in boot for marker in markers) and not guard.audit.ACTIVITY.search(boot) and
                (ats or not guard.audit.SPI_FAULT.search(boot)), 'startup markers or SPI readiness missing')
        receipt['boot_sha256'] = guard.sha(boot)
        require(all(receipt['boot_sha256'] != row.get('boot_sha256') for row in history.values()),
                'startup capture already used')
        receipt['records'] = protection(evidence, before)
    if stage.endswith('-local-verified'):
        raw = (evidence / 'local-uart.tsv').read_bytes()
        local = guard.audit.local_uart(raw)
        ticks = [int(row.split(b'	', 1)[0]) for row in raw.splitlines()]
        used_tids = {row['local']['tid'] for row in history.values() if 'local' in row}
        require(previous_ns < ticks[0] <= ticks[-1] <= event_ns and local['tid'] != baseline_tid and
                local['tid'] not in used_tids,
                'local capture or BOOT/PAIR transaction is stale')
        receipt['local'] = local
        receipt['serial_sha256'] = guard.sha(raw)
        receipt['records'] = protection(evidence, before)
    guard.audit.persist_once(target, receipt)
    return receipt


def timestamp(data, key):
    value = data.get(key)
    require(type(value) is int and value > 0, 'missing monotonic timestamp: ' + key)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=STAGES)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--approval', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('--latest', type=Path, required=True)
    args = parser.parse_args()
    result = advance(args.workspace, guard.package_refs(), read_json(args.approval), args.stage,
                     args.evidence, snapshot(args.latest))
    print(canonical(result), end='')


if __name__ == '__main__':
    main()
