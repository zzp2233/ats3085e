"""L226 staged receipt validation and separately released R3 writer."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


from net_l226_refs import ARCHIVE, PAIR, r3_ref, guard, load_uma
import net_install as install
import net_l226_readback as readback
import net_l226_ordered as ordered
from model import canonical, require

persist = guard.audit.persist_once


def refs():
    return dict(guard.package_refs(), r3=r3_ref())


def check_writers_idle(uma):
    uma.check_idle()
    from ats3085e_bench import DEFAULT_FLASH_CLI
    tasks = subprocess.check_output(['tasklist.exe', '/FO', 'CSV', '/NH'])
    require(not any(row.lower().startswith(b'"' + DEFAULT_FLASH_CLI.name.lower().encode() + b'"')
                    for row in tasks.splitlines()), 'Actions writer process already present')


def stage(workspace, approval, evidence, latest, name, references):
    require(approval.get('pair') == 'r3', 'only L225/R3 may be written in L226')
    samples = approval.get('remaining_samples')
    require(type(samples) is int and 0 <= samples <= 9, 'invalid remaining samples')
    if name.endswith(('-ready', '-local-verified')):
        ats_written = (workspace / 'ats-written.json').exists()
        active = references['r3' if ats_written else approval['initial_pair']]
        readback.verify(evidence, active['fw'], samples)
    if name.endswith('-ats-ready'):
        raw = (evidence / 'ats-boot.log').read_bytes()
        require(b'bt init ok!' in raw and b'Ble start adv' in raw, 'ATS remount/Bluetooth UART evidence missing')
    if name.endswith('-uma-ready'):
        raw = (evidence / 'COM6.log').read_bytes()
        require(b'Starting AROM' not in raw.split(b'SPI BOOT SYNC V2 ready')[-1], 'UMA returned to ROM')
    if name == 'uma-written':
        session = (evidence / 'writer.log').read_bytes().splitlines()
        require(all(session.count(line) == 1 for line in (b'aboot SDK rc=0',
                    b'Boot verified via Aboot automatic reboot', b'PASS: APP_ONLY download and reboot', b'EXIT=0')),
                'missing clean SDK auto-start evidence')
        boot = (evidence / 'COM6.log').read_bytes()
        current = boot[max(0, boot.rfind(b'Starting AROM'), boot.rfind(b'SW_RESET')):]
        require(all(marker in current for marker in references['r3']['markers']) and
                not guard.audit.ACTIVITY.search(current) and not guard.audit.SPI_FAULT.search(current),
                'SDK auto-start UART evidence incomplete')
    if name.endswith('-intent') and not list(workspace.iterdir()):
        fw = references[approval['initial_pair']]['fw']
        readback.verify(evidence, fw, samples)
        admission = install.read_json(evidence / 'admission.json')
        require(admission.get('snapshot_sha256') == readback.evidence_hashes(evidence, fw),
                'A admission snapshot digest mismatch')
    return install.advance(workspace, references, approval, name, evidence, install.snapshot(latest))


def authorize(release_path, release_sha, approval, end, evidence, workspace):
    raw = release_path.read_bytes()
    require(guard.sha(raw) == release_sha == approval.get('operator_release_sha256'), 'A release digest mismatch')
    release = json.loads(raw)
    if list(workspace.iterdir()):
        require(end == 'uma' and approval.get('writes') == ['ats', 'uma'] and
                (workspace / 'ats-post-local-verified.json').is_file(), 'previous write is not accepted')
        admission_sha = install.read_json(workspace / 'ats-intent.json')['admission_sha256']
    else:
        writes = approval.get('writes')
        require(isinstance(writes, list) and tuple(writes) in install.WRITE_ORDERS and writes[0] == end,
                'first writer does not match the approved order')
        admission_sha = guard.digest(evidence / 'admission.json')
    require(release == dict(task='L226', owner='SolC2', action='write-r3',
                            writes=approval.get('writes'), initial_pair=approval.get('initial_pair'),
                            pre_install_tid=approval.get('pre_install_tid'), remaining_samples=approval.get('remaining_samples'),
                            packages=list(PAIR), attempt=approval.get('attempt'),
                            workspace=str(workspace), admission_sha256=admission_sha), 'A release binding mismatch')


def write_ats(ref, out, stream):
    import local_board as board
    command = [sys.executable, '-B', str(guard.ROOT / 'tools/ats3085e_bench.py'), 'flash',
               '--firmware', str(ref['package']), '--sha256', PAIR[0], '--version', ref['version'],
               '--port', 'COM4', '--usb-location', board.ATS_USB, '--eject-udisk', '--log-dir', str(out)]
    code = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT).returncode
    stream.write(f'\nEXIT={code}\n'.encode('ascii'))
    require(code == 0, 'ATS writer failed or outstanding. Reconcile original process and logs')


def sdk_worker(mode):
    from uma_sdk import sdk
    ref = r3_ref()
    if mode == 'live':
        out = ARCHIVE / 'tmp/uma-writer'
        require(Path.cwd() == out and guard.digest(out / 'verified.zip') == PAIR[1], 'L226 SDK path or package')
        ticket = json.load(sys.stdin)
        workspace = Path(ticket['workspace']).resolve(strict=True)
        intent = workspace / 'uma-intent.json'
        require(workspace.parent == out.parent and ticket['intent_sha256'] == guard.digest(intent) and
                (out.parent / 'uma-pre-auto/ats-ready.pass.json').is_file(), 'missing original UMA intent or ATS readiness')
        persist(out / 'sdk-enable.once.json', dict(package=PAIR[1], time_ns=time.time_ns()))
    sdk(load_uma(guard.UMA), ref['zip'].read_bytes(), live=mode == 'live', package_sha=PAIR[1])


def write_uma(ref, out, stream, workspace):
    import local_board as board
    uma = load_uma(guard.UMA)
    require(uma.usb_state(board.UMA_USB) == 'normal' and uma.preflight('COM5', 'COM6') == board.UMA_USB,
            'UMA runtime USB or commissioned location mismatch')
    data = ref['zip'].read_bytes()
    app = uma.validate(data, PAIR[1])
    out.mkdir()
    (out / 'package.sha256').write_text(PAIR[1], encoding='ascii')
    with (out / 'verified.zip').open('xb') as saved:
        saved.write(data)

    def note(message):
        stream.write((message + '\n').encode('utf-8'))
        stream.flush()

    python = [sys.executable, '-B', '-u', str(Path(__file__).resolve())]
    # Probe the vendor's package interpretation before entering ROM.
    with (out / 'sdk-inspect.log').open('xb') as log:
        subprocess.run(python + ['sdk-inspect'], stdout=log, stderr=subprocess.STDOUT, check=True, timeout=20)
    note(f'{ref["zip"]} SHA256={PAIR[1]}')
    try:
        with uma.uart('COM6') as trace, uma.uart('COM5') as at, \
                (out / 'adownload.log').open('xb') as vendor_log, (out / 'COM6.log').open('xb') as uart_log:
            require(uma.query(at, b'AT+CGMM', b'UMA503-V7') and
                    uma.query(at, b'AT$MYDOWNLOAD=?', b'$MYDOWNLOAD: (0,1)'), 'UMA identity or download support')
            trace.reset_input_buffer()
            request = b'AT$MYDOWNLOAD=1\r\n'
            note('Requesting download mode once, Aboot SDK delayed stop')
            require(at.write(request) == len(request), 'short UMA download entry')
            at.flush()
            require(uma.wait_rom(board.UMA_USB) == 'COM7', 'expected commissioned ROM COM7')
            process = subprocess.Popen(python + ['sdk-live'], cwd=out, stdin=subprocess.PIPE,
                                       stdout=vendor_log, stderr=subprocess.STDOUT)
            note(f'SDK pid={process.pid}')
            with process.stdin as ticket:
                ticket.write(canonical(dict(workspace=str(workspace),
                                            intent_sha256=guard.digest(workspace / 'uma-intent.json'))).encode('ascii'))
            capture = bytearray()
            deadline = time.monotonic() + 90
            while process.poll() is None:
                uma.capture_uart(trace, uart_log, capture)
                if deadline is not None and time.monotonic() >= deadline:
                    note(f'SDK pid={process.pid} still running after 90 s. Retain bench lease and await terminal.')
                    deadline = None
            note(f'aboot SDK rc={process.returncode}')
            require(process.returncode == 0, 'APP_ONLY writer exit requires reconciliation')
            uma.check_receipt((out / 'adownload.log').read_bytes(), 'COM7')
            # Keep the vendor's boot verification. Its optional recovery reset
            # belongs to the separately logged ordered acceptance instead.
            query = uma.query
            uma.query = lambda port, cmd, *a, **kw: False if cmd == b'AT+CFUN=?' else query(port, cmd, *a, **kw)
            uma.confirm_boot(trace, at, uart_log, capture, board.UMA_USB, uma.boot_markers(app), note)
        note('PASS: APP_ONLY download and reboot')
    except BaseException:
        note('EXIT=1')
        raise
    note('EXIT=0')


def dispatch(args, references):
    from uma_oneclick import bench_lease
    approval = install.read_json(args.approval)
    workspace = args.workspace.resolve(strict=True)
    root = (ARCHIVE / 'tmp').resolve(strict=True)
    evidence = args.evidence.resolve(strict=True)
    latest = args.latest.resolve(strict=True)
    require(workspace.parent == root and evidence.parent == root and latest.parent == root and
            workspace != latest and workspace != evidence and (ARCHIVE / 'BOARD_TEST.md').is_file(),
            'L226 dedicated evidence paths and operation sheet required')
    require(latest == evidence or list(workspace.iterdir()), 'first write must use the signed admission snapshot')
    out = root / (args.end + '-writer')
    log = root / (args.end + '-writer.log')
    pre_auto = root / 'uma-pre-auto'
    clock = ordered.bench_clock()
    with bench_lease():
        authorize(args.release, args.release_sha256, approval, args.end, evidence, workspace)
        require(not out.exists() and not log.exists(), 'original writer evidence exists. Reconcile before continuing')
        require(not any((root / (end + '-writer.log')).exists() and not (workspace / (end + '-written.json')).exists()
                        for end in ('ats', 'uma')), 'previous writer result unresolved')
        check_writers_idle(load_uma(guard.UMA))
        require(not any(root.glob(args.end + '-post-*')), 'original ordered evidence exists')
        if args.end == 'uma':
            require(not pre_auto.exists(), 'original UMA pre-start evidence exists')
        persist(evidence / 'timeline.json', dict(event_ns=clock()))
        stage(workspace, approval, evidence, latest, args.end + '-intent', references)
        adapters = ordered.board.adapters(guard.UMA)
        ats_ref = references['r3' if (workspace / 'ats-written.json').exists() else approval['initial_pair']]
        expected = install.snapshot(latest)
        samples = approval['remaining_samples']
        if args.end == 'uma':
            pre_auto.mkdir()
            with adapters[0]() as cap:
                cap.fault_start = sys.maxsize
                try:
                    ordered.confirm_ats(cap, adapters, ats_ref, pre_auto, samples, expected, clock)
                    ordered.runtime(cap, adapters[3])
                    cap.guard()
                    persist(pre_auto / 'ats-ready.pass.json', dict(event_ns=clock(), version=ats_ref['version']))
                finally:
                    ordered.save_uart(pre_auto / 'uart.tsv', cap.lines[:], clock)
        start = clock()
        with log.open('xb') as stream:
            if args.end == 'ats':
                write_ats(references['r3'], out, stream)
            else:
                write_uma(references['r3'], out, stream, workspace)
            stream.flush()
        (out / 'writer.log').write_bytes(log.read_bytes())
        persist(out / 'timeline.json', dict(start_ns=start, event_ns=clock()))
        stage(workspace, approval, out, latest, args.end + '-written', references)
        ats_ref = references['r3' if (workspace / 'ats-written.json').exists() else approval['initial_pair']]
        uma_ref = references['r3' if args.end == 'uma' else approval['initial_pair']]

        def receipt(folder, name):
            return stage(workspace, approval, folder, latest, name, references)

        return ordered.ordered(adapters, ats_ref, uma_ref, root, args.end, samples, expected, receipt, clock)


def collect_protection(args):
    import local_board as board
    from uma_oneclick import bench_lease
    release_raw = args.release.read_bytes()
    policy = json.loads(release_raw)
    out = args.evidence.resolve(strict=True)
    root = (ARCHIVE / 'tmp').resolve(strict=True)
    require(out.parent == root and not any(out.iterdir()) and (ARCHIVE / 'BOARD_TEST.md').is_file(),
            'new L226 evidence directory required')
    require(guard.sha(release_raw) == args.release_sha256 and policy == dict(
            task='L226', owner='SolC2', action='read-protection', ats_ref=args.ats_ref,
            remaining_samples=args.samples, evidence=str(out)), 'A read-only release binding mismatch')
    Capture, storage, inventory, uma, usb, _ = board.adapters(guard.UMA)
    fw = refs()[args.ats_ref]['fw']
    with bench_lease():
        check_writers_idle(uma)
        require(not any(out.iterdir()), 'original capture exists')
        require(not any(p.name.endswith(('.once.json', '.lock')) or '-writer' in p.name
                        for p in root.rglob('*')), 'reconcile original hardware actions before admission')
        devices = usb(board.ATS_USB)
        require(devices == usb(None) and len(devices) <= 1 and all('PID_B00B' in dev for dev in devices),
                'unexpected ATS USB enumeration')
        with Capture() as cap:
            try:
                board.observe_initial_uart(cap)
                ordered.runtime(cap, uma)
                result = dict(ats_usb=sorted(devices), uma_usb='normal', model='UMA503-V7', cfun=1,
                              ats_ref=args.ats_ref, decision='stop-no-ats-msc')
                if devices:
                    fat = inventory(board.volume_path())
                    result.update(decision='protection-captured', network_capacity_bytes=
                                  readback.capture(cap, storage, fw, out, fat, args.samples))
                persist(out / 'read-result.json', result)
                return result
            finally:
                with (out / 'protection-uart.tsv').open('xb') as stream:
                    stream.write(board.uart_bytes(sorted(cap.lines[:], key=lambda row: row.ns)))


def main():
    if sys.argv[1:] in (['sdk-inspect'], ['sdk-live']):
        sdk_worker(sys.argv[1].split('-')[1])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    modes.add_parser('verify-r3')
    collect = modes.add_parser('read-protection')
    collect.add_argument('--ats-ref', choices=('formal', 'restore', 'r3'), required=True)
    collect.add_argument('--samples', choices=range(10), type=int, required=True)
    collect.add_argument('--evidence', type=Path, required=True)
    collect.add_argument('--release', required=True, type=Path)
    collect.add_argument('--release-sha256', required=True)
    receipt = modes.add_parser('receipt')
    receipt.add_argument('stage', choices=[name for name in install.STAGES if '-post-' in name])
    writer = modes.add_parser('write')
    writer.add_argument('end', choices=('ats', 'uma'))
    writer.add_argument('--release', required=True, type=Path)
    writer.add_argument('--release-sha256', required=True)
    for mode in (receipt, writer):
        for path in ('workspace', 'approval', 'evidence', 'latest'):
            mode.add_argument('--' + path, required=True, type=Path)
    args = parser.parse_args()
    if args.mode == 'verify-r3':
        ref = r3_ref()
        result = dict(pair=PAIR, version=ref['version'], spans=ref['spans'])
    elif args.mode == 'read-protection':
        result = collect_protection(args)
    elif args.mode == 'receipt':
        result = stage(args.workspace, install.read_json(args.approval), args.evidence, args.latest, args.stage, refs())
    else:
        result = dispatch(args, refs())
    print(canonical(result), end='')


if __name__ == '__main__':
    main()
