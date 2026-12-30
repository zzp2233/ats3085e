"""Write each authorized protected package once, accepting each pair in order."""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import local_board as board
import startup_recovery as recovery
from model import digest
from uma_restore_round import PACKAGE, UMA, prepare, verify_reference, writer

audit = board.audit


def ats_write_evidence(raw, plan):
    from ats3085e_bench import ADFU_BANNER, DEVICE_CRC, WRITE_TERMINAL, verify_flash_uart
    audit.require(verify_flash_uart(raw, board.VERSION) == 8, 'ATS CRC count')
    writes, startup = raw[ADFU_BANNER.search(raw).end():].split(WRITE_TERMINAL, 1)
    audit.require({int(row[0], 16) for row in DEVICE_CRC.findall(writes)} == audit.CRC_OFFSETS, 'ATS CRC offsets')
    audit.require(b'fs (/NOR:) init success' in startup and b'spi2_rc=0' in startup and
                  not audit.ACTIVITY.search(startup), 'ATS post-write NOR/SPI readiness')
    audit.require(plan['flags'] == [True, True, False], 'ATS protection flags')
    spans = []
    for operation, address, length, *_ in (row for row in plan['commands'] if row[0] in ('serase', 'swrite')):
        address = int(address, 0)
        length = plan['write_sizes'][str(address)] if operation == 'swrite' else int(length, 0)
        if address == 0x400000 and not length:
            length = 6254912
        end = address + length
        audit.require(0 <= address < end <= 0xbe0000 and (end <= 0x1ec000 or address >= 0x1f0000), 'ATS protected region')
        chunk = min(length, 0x100000) if operation == 'swrite' else length
        for start in range(address, end, chunk):
            spans.append(['write' if operation == 'swrite' else 'erase', start, min(chunk, end - start)])
    observed = [[op.decode(), int(address, 16), int(length, 16)] for op, address, length in
                re.findall(rb'(erase|write) start ([0-9a-fA-F]+), size ([0-9a-fA-F]+)', writes)]
    audit.require(observed == spans and len(observed) == 26, 'ATS actual range differs from frozen plan')
    return observed


def run(source, out, *, resume_inventory=False):
    out = out.resolve(strict=True)
    audit.require(out.name == 'tmp' and (out.parent / 'BOARD_TEST.md').is_file(), 'registered operation sheet required')
    if resume_inventory:
        original = json.loads((out / 'dual-report.json').read_bytes())
        intents = {p.relative_to(out).as_posix() for p in out.rglob('*.once.json')}
        audit.require(original['stage'] == 'preflight' and original['reason'] == 'unique ATS MSC required'
                      and intents == {'round.once.json', 'inventory-ats.once.json'}, 'inventory-only continuation required')
        out = out / 'continuation'
        out.mkdir()
    else:
        audit.require(not any(out.rglob('*.once.json')), 'prior intent exists')
    evidence = audit.Evidence(source)
    expected = board.verify_source(source)
    verify_reference(source)
    stage = source.parent.parent / 'V2.0.20/L64'
    meta = json.loads((stage / 'build.json').read_bytes())
    package = stage / meta['package']
    audit.require(digest(package) == board.ATS_SHA, 'wrong ATS protected package')
    plan = evidence.obj('tmp/plan-R2.json')
    ats_write_evidence(evidence.read('tmp/ats-flash/COM4.log'), plan)
    adapters = board.adapters(UMA)
    uma = adapters[3]
    uma.validate(PACKAGE.read_bytes(), board.UMA_SHA)
    audit.persist_once(out / 'round.once.json', {'time_ns': time.time_ns(), 'archive': out.parent.name})
    start = tick = time.perf_counter()
    report = {'decision': 'freeze', 'stage': 'preflight', 'seconds': {}}

    def step(next_stage):
        nonlocal tick
        report['seconds'][report['stage']] = round(time.perf_counter() - tick, 6)
        report['stage'] = next_stage
        tick = time.perf_counter()
        print(next_stage, flush=True)

    try:
        prepare(source, out, expected, adapters, allow_inventory_boot=not resume_inventory)
        step('ats-write')
        flash = out / 'ats-flash'
        command = [sys.executable, '-B', str(board.ROOT / 'tools/ats3085e_bench.py'), 'flash',
                   '--firmware', str(package), '--sha256', board.ATS_SHA, '--version', board.VERSION,
                   '--port', 'COM4', '--usb-location', board.ATS_USB, '--eject-udisk', '--log-dir', str(flash)]
        audit.persist_once(out / 'ats-install.once.json', {'time_ns': time.time_ns(), 'argv': command})
        with (out / 'ats-flash.log').open('xb') as log:
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
        audit.require(code == 0, f'ATS writer exit {code}')
        observed = ats_write_evidence((flash / 'COM4.log').read_bytes(), plan)
        audit.persist_once(out / 'ats-write-ready.json', {'version': board.VERSION, 'nor': True, 'spi': True,
                                                          'crc_pairs': 8, 'actual_ranges': observed})
        step('after-ats')
        first = out / 'after-ats'
        first.mkdir()
        audit.require(recovery.run(source, first, ats_write_ready=True) == 0, 'after-ATS pair acceptance failed')
        step('uma-write-and-auto-start')
        writer(uma, out)
        step('after-uma')
        second = out / 'after-uma'
        second.mkdir()
        audit.require(recovery.run(source, second) == 0, 'after-UMA pair acceptance failed')
        a = json.loads((first / 'recovery-report.json').read_bytes())['local']['tid']
        b = json.loads((second / 'recovery-report.json').read_bytes())['local']['tid']
        audit.require(a != b, 'local transaction IDs repeated across boots')
        report['decision'] = 'accepted'
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AssertionError) as exc:
        report['reason'] = str(exc) or type(exc).__name__
    report['seconds'][report['stage']] = round(time.perf_counter() - tick, 6)
    report['total_seconds'] = round(time.perf_counter() - start, 6)
    audit.persist_once(out / 'dual-report.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report['decision'] == 'accepted' else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--authorize', action='store_true')
    parser.add_argument('--resume-inventory', action='store_true')
    args = parser.parse_args(argv)
    if not args.authorize:
        return 3
    try:
        return run(args.source, args.output, resume_inventory=args.resume_inventory)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    sys.exit(main())
