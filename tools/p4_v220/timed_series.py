"""Second registered V218 series on the W52/R10 bench with persistent recovery enabled."""
import argparse
import csv
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

from board_accept import eject, prep
from board_evidence import require, audit_journal, AUDIO_SHA, SIZE, ENTRY
from board_install import inventory, lock_once
from board_prepare import BASE, ROOT, digest, flash_boards
from board_state import Capture, snapshot, page
import bench
import live
import review

FIRST = 49
WORK = ROOT/'.local/p4_after47'
RELEASE = BASE/'V2.0.18'
REGISTRY = RELEASE/'registration-L49.csv'
BUILD = RELEASE/'L49/R2'
FW = ROOT/'.local/v219/final4k/base/w52/_firmware'
PREVIOUS = WORK/'before-journal.bin'
AUDIO = 'p4large35.m4a'


def registration():
    with REGISTRY.open(encoding='ascii', newline='') as f:
        rows = list(csv.DictReader(f))
    require(len(rows) == len(live.ORDER), 'series length')
    ids = set()
    for i, r in enumerate(rows):
        pen = FIRST+i
        name = f'p4218{pen}.jsn'
        path = WORK / name
        require((r['pen'], r['route'], r['file'], r['digest']) ==
                (str(pen), live.ORDER[i], name, digest(path)), 'registration does not match')
        m = json.loads(path.read_bytes())
        rid = m['localFileId']
        require(re.fullmatch(r'[0-9]{14}', rid) and rid not in ids and
                m['originalFileName'] == AUDIO and m['fileSize'] == SIZE and
                m['partSize'] == 4194304 and m['sha256'] == AUDIO_SHA, 'file identity')
        ids.add(rid)
        r['rid'] = rid
    return rows


def reserve():
    require(not REGISTRY.exists(), 'already reserved')
    source = WORK/'nor-before/p4220d.jsn'
    master = json.loads(source.read_bytes())
    require(digest(source) == digest(BASE/'V2.0.20/L46/p4220d.jsn') and
            digest(WORK/'nor-before'/AUDIO) == AUDIO_SHA, 'source')
    t = datetime.now(timezone.utc)-timedelta(seconds=len(live.ORDER))
    rows = []
    for i, route in enumerate(live.ORDER):
        stamp = (t+timedelta(seconds=i)).strftime('%Y%m%d%H%M%S')
        require(stamp.encode() not in PREVIOUS.read_bytes() and
                all(stamp.encode() not in p.read_bytes() for p in (WORK/'nor-before').glob('*.jsn')),
                'ID already used')
        path = WORK/f'p4218{FIRST+i}.jsn'
        with path.open('xb') as f:
            f.write(json.dumps(dict(master, localFileId=stamp), separators=(',', ':')).encode())
        rows.append([FIRST+i, route, path.name, digest(path)])
    with REGISTRY.open('x', newline='', encoding='ascii') as f:
        w = csv.writer(f)
        w.writerow(['pen', 'route', 'file', 'digest'])
        w.writerows(rows)
    print('reserved', len(registration()), 'unique identities')


def protected_boot():
    info = json.loads((BUILD/'build.json').read_bytes())
    require(digest(BUILD/info['package']) == info['sha256'] and
            digest(FW/'ota_firmware/app.bin') == info['payloads'][str(0x24000)], 'build identity')
    flash_boards.verify_ats_log((WORK/'ats-L49/COM4.log').read_bytes(), info['version'])
    require((WORK/'L49-peer-recovery/verified.pass').read_text().strip() == live.UMA_SHA, 'R10 timing')
    return info


def stage():
    info = protected_boot()
    entries = registration()
    device, vol = prep.mounted()
    before = inventory(vol)
    require(before == inventory(WORK/'nor-before') == json.loads((WORK/'nor.json').read_bytes()),
            'initial backup')
    require(shutil.disk_usage(vol).free > 65536, 'FAT full')
    for row in entries:
        name = row['file']
        require(prep.mounted() == (device, vol), 'board changed')
        data = (WORK/name).read_bytes()
        with (vol/name).open('xb') as f:
            require(f.write(data) == len(data), 'short write')
            f.flush()
            os.fsync(f.fileno())
        before[name] = row['digest']
    require(inventory(vol) == before, 'delivery differs')
    eject(device)
    time.sleep(1)
    with Capture() as c:
        data = (FW/'ota_firmware/app.bin').read_bytes()
        for off in [0, len(data)//1024*512, (len(data)-1)//512*512]:
            ex = data[off:off+512]
            require(page(c, 0x24000+off)[:len(ex)] == ex, 'APP differs')
        require(page(c, 0x1000)+page(c, 0x1200) == (FW/'bin/param.bin').read_bytes(), 'version')
        values = snapshot(c, WORK/'L49-user.bin')
        require(values[b'P4_RECOVERY_HEAD'] == (WORK/'before-head.bin').read_bytes(), 'recovery head')
    lock_once(WORK/'L49-ready.pass', info['sha256']+' '+digest(REGISTRY))
    print('PASS staged', len(entries), 'inputs, FAT verified, APP and NVRAM checked')


def media_check(c, entries, prior):
    dev, vol = prep.mounted()
    expected = inventory(WORK/'nor-before')
    expected.update({r['file']: r['digest'] for r in entries})
    log = (vol/'P4RECOV.LOG').read_bytes()
    require(log.startswith(PREVIOUS.read_bytes()), 'changed durable history')
    pos = len(PREVIOUS.read_bytes())
    for r in entries[:prior]:
        with (RELEASE/f"L{r['pen']}"/'sample.csv').open() as f:
            sample, = csv.DictReader(f)
        phases = [0, 1, 2, 3] if sample['result'] == 'OK' else [0]
        for phase in phases:
            record = ENTRY.unpack_from(log, pos)
            require(record[1].rstrip(b'\0') == r['rid'].encode() and record[3] == phase and
                    record[2] == hashlib.sha256(log[pos-ENTRY.size:pos]).digest(), 'unexpected phase')
            pos += ENTRY.size
    require(len(log) == pos, 'unexpected durable history')
    expected['p4recov.log'] = hashlib.sha256(log).hexdigest()
    require(inventory(vol) == expected, 'media or inputs changed')
    eject(dev)
    end = time.monotonic()+15
    while prep.bench.actions_usb_devices(prep.LOCATION) and time.monotonic() < end:
        time.sleep(.25)
    require(not prep.bench.actions_usb_devices(prep.LOCATION), 'ejection failed')
    return log


def run_one(i, entries, info, prior):
    entry = entries[i]
    route, pen = entry['route'], FIRST+i
    path = RELEASE/f'L{pen}'
    path.mkdir(exist_ok=True)
    require(not (path/'once.lock').exists(), 'already used')
    alias = f'V218-L{pen}'
    signal = None
    with Capture() as cap, (path/f'gate_{time.time_ns()}.log').open('x') as gate_log:
        def release(c):
            nonlocal journal
            journal = media_check(c, entries, i)
        journal = None
        tid, signal = bench.gate(cap, info['version'], gate_log, True, media_check=release)
        require(journal and entry['rid'].encode() not in journal, 'recording already in journal')
        if i == 0 or i == len(entries)-1:
            head = snapshot(cap, WORK/f'headcheck-{pen}-{time.time_ns()}.bin')[b'P4_RECOVERY_HEAD']
            audit_journal(journal, head, '20261229033719')
        sim = cap.at(b'AT+CIMI', rb'^(\d{14,16})$')[1]
        network = cap.at(b'AT+COPS?', rb'^\+COPS:\s*(\d+,\d+,"[^"\r\n]+",\d+)$')[1]
        sig = hashlib.sha256(sim+b'/'+network).hexdigest()
        require(sig == (ROOT/'.local/v218/round1/fixture-network.sha256').read_text().strip(), 'network changed')
        signals = [signal]+prior
        require(min(signals) >= -89 and max(signals) <= -79 and max(signals)-min(signals) <= 6,
                'RSRP outside registered limits')
        boundary = max(k for k,e in enumerate(cap.lines) if e.port==6 and b'SPI BOOT SYNC PASS tid='+tid in e.data)
        require(not any(any(tag in e.data for tag in (b'Starting AROM', b'SW_RESET', b'Version Name:',
                b'SPI DMA READY')) for e in cap.lines[boundary+1:]), 'reset after gate')
        cmd = f'app p4uploadfile /NOR:/{AUDIO} /NOR:/{entry["file"]}'
        if route == 'B':
            cmd += ' --ats-tls'
        row = dict.fromkeys(review.FIELDS,'NA')
        row.update(seq=str(i+1), route=route, version='R2-'+info['version']+'-R10TIMING', test_id=alias,
            approval='YES', source='LIVE', env='protected-2', sha256=AUDIO_SHA, input_B=str(SIZE),
            clock='MONO_MS', rsrp_dbm=str(signal), result='FAIL', reason='EVIDENCE', account='UNKNOWN')
        with (path/'events.tsv').open('x', encoding='ascii') as out:
            lock_once(path/'once.lock', ' '.join([alias, route, entry['digest'], info['sha256'], tid.decode()]))
            print('issuing once', alias, route, flush=True)
            offset = cap.send(4,cmd.encode())
            seen = live.collect(cap, offset, entry['rid'].encode(), alias.encode(), out,
                                re.compile(rb'V218 H END t=\d+'), 240)
            lines = cap.lines[offset:]
            with (path/'diagnostic.tsv').open('x', encoding='ascii') as diagnostics:
                for e in lines:
                    m = re.search(rb'P4 STACK \w+ unused=\d+|SPI QUIET REARM ret=-?\d+ count=\d+ slot=\d+|'
                                  rb'P4R7 IDLE reject=\w+ ret=-?\d+ rx_rem=\d+ tx_rem=\d+|'
                                  rb'SPI DMA task suspended ret=-?\d+|SPI RX RECOVERY \w+|'
                                  rb'SPI (?:PROBE FIRST|RESYNC) \w+|SPI HTTPS QUIET begin tid=\d+', e.data)
                    if m:
                        print(e.ns, e.port, m[0].decode(), sep='\t', file=diagnostics)
            try:
                stamps, err = live.clock_check(live.markers(lines,route))
                print('MAX_INTERVAL_DISCREPANCY_MS',round(err,2),file=out,flush=True)
                require(err <= bench.LIMIT_MS, 'clock mismatch')
                status = live.verify(seen,route,alias.encode())
            except ValueError as exc:
                print('EVIDENCE_FAILURE', str(exc), file=out, flush=True)
                if live.before_put_failure(path/'events.tsv',row):
                    row.update(reason='INITIAL_INIT_FAILED',body_B='0')
                row['_timing'] = [(e.port,e.ns,e.data) for e in lines if b'V218 ' in e.data]
                live.write_sample(path/'sample.csv',live.failed_sample(row,seen,route))
                raise
        row.update(result='OK',reason='NONE',body_B=str(SIZE),http=status,account='CONFIRMED',
                   uploaded_B=str(SIZE),contiguous_B=str(SIZE),pending='0',**dict(zip(review.TIMES,map(str,stamps))))
        result = review.measure(row)
        live.write_sample(path/'sample.csv', row)
        print(alias, route, 'PASS', result, flush=True)
    return signal


def run(summary_only=False):
    info = protected_boot()
    require((WORK/'L49-ready.pass').read_text().strip() == info['sha256']+' '+digest(REGISTRY),
            'stage not verified')
    entries = registration()
    prev = []
    for i, entry in enumerate(entries):
        path = RELEASE/f'L{FIRST+i}'
        if (path/'sample.csv').is_file():
            with (path/'sample.csv').open() as f:
                row, = csv.DictReader(f)
            failed_before = row['reason']=='INITIAL_INIT_FAILED' and row['body_B']=='0' and live.before_put_failure(
                path/'events.tsv', row) and confirmed_empty(FIRST+i)
            require((row['result']=='OK' or failed_before) and row['test_id']==f'V218-L{FIRST+i}' and
                    row['route']==entry['route'] and entry['digest'] in (path/'once.lock').read_text(),
                    'previous attempt failed or wrong binding')
            prev.append(int(row['rsrp_dbm']))
        else:
            require(not summary_only, 'missing sample, refusing to send')
            prev.append(run_one(i, entries, info, prev))
    dest = RELEASE/'live-L49.csv'
    with dest.open('x', newline='', encoding='ascii') as f:
        writer = csv.DictWriter(f,review.FIELDS)
        writer.writeheader()
        for i in range(len(entries)):
            with (RELEASE/f'L{FIRST+i}'/'sample.csv').open() as src:
                writer.writerows(csv.DictReader(src))
    with dest.open(encoding='ascii') as source:
        return review.report(review.review(source, FIRST))


def confirmed_empty(pen):
    receipt = json.loads((BASE/f'V2.0.20/previous_ledger/L{pen}.json').read_bytes())
    return (receipt['method']=='GET' and receipt['round']==f'L{pen}' and
            ((receipt['sync_status']=='SYNCING' and receipt['uploaded']==receipt['contiguous']==0) or
             (receipt['status']=='B0001' and receipt.get('missing_session') is True and
              receipt['sync_status'] is None and receipt['uploaded'] is receipt['contiguous'] is None)))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action',choices=['reserve','stage','run','summary'])
    if not __debug__:
        cli.error('requires assertions')
    raise SystemExit({'reserve':reserve,'stage':stage,'run':run,'summary':lambda: run(True)}[cli.parse_args().action]())
