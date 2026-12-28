"""Run the pre-registered transaction once, with durable locks and redacted UART evidence."""
import csv
from datetime import datetime
import hashlib
import json
import os
import re
import time

from audit_events import initial_failure_code
from bench import ARC, FW_VERSION, LIMIT_MS, ROOT, check, gate
from capture import Capture, MARK, STAGES, markers, clock_check
from flash import ATS_SHA, FLASH, UMA_SHA, lock
import review

BASE = ROOT/'.local/v218/round1'
SIZE = 3393986
ORDER = 'ABBABAAB'
EVIDENCE = re.compile(rb'(?:P4 STAGE [A-Z0-9_]+ code=-?\d+ value=\d+|'
    rb'P4 FILE PROGRESS uploaded=\d+ contiguous=\d+ total=\d+ pending=\d+ done=\d+|'
    rb'P4 V217 PUT route=(?:ATS_TLS|LEGACY)|P4 V217 reconcile only|'
    rb'P4 FILE (?:begin id=\d+ bytes=\d+ part_size=\d+|result id=\d+ bytes=\d+ ret=-?\d+ (?:PASS|FAIL))|'
    rb'P4 FILE (?:manifest|source open|source close) ret=-?\d+|'
    rb'SPI PAIR (?:HOST|SLAVE) pairs=\d+ blocks=\d+|SPI BOOT SYNC PASS tid=\d+|'
    rb'SPI RX RECOVERY [a-z]+|V218 [ABH] [A-Z0-9]+ t=\d+)')


def collect(cap, offset, id_bytes, alias, output, terminal, limit):
    # Persist observations continuously. Raw lines and real IDs never leave memory.
    deadline = time.monotonic()+limit
    seen = []
    n = offset
    terminal_seen = False
    counts = {4: 0, 5: 0, 6: 0}
    while time.monotonic() < deadline:
        with cap.cv:
            if cap.error:
                raise OSError(cap.error)
            batch = cap.lines[n:]
            if not batch:
                cap.cv.wait(.1)
                continue
            n += len(batch)
        for event in batch:
            counts[event.port] += 1
            safe = EVIDENCE.search(event.data)
            if not safe:
                continue
            data = safe[0]
            if b' id=' in data:
                match = re.search(rb' id=(\d+)', data)
                token = alias if match[1] == id_bytes else b'UNEXPECTED'
                data = data[:match.start(1)] + token + data[match.end(1):]
            print(event.ns, event.port, data.decode(), sep='\t', file=output, flush=True)
            seen.append((event.port, data))
            if event.port == 4 and terminal.search(data):
                terminal_seen = True
                deadline = min(deadline,time.monotonic()+11)
    print('HOST_CAPTURE', 'terminal_seen' if terminal_seen else 'observation_timeout',
          'limit_s', limit, 'lines_COM4_COM5_COM6', counts[4], counts[5], counts[6],
          file=output, flush=True)
    return seen


def verify(rows, route, alias):
    ats = [d for port,d in rows if port == 4]
    expected = [
        b'P4 FILE begin id='+alias+rb' bytes=3393986 part_size=\d+',
        b'P4 V217 PUT route='+(b'LEGACY' if route=='A' else b'ATS_TLS'),
        rb'P4 STAGE INIT code=2\d\d value=\d+',
        b'P4 FILE PROGRESS uploaded=0 contiguous=0 total=3393986 pending=1 done=0',
        b'P4 STAGE PART_RANGE code=0 value=3393986',
        rb'P4 STAGE PUT code=(2\d\d) value=0',
        rb'P4 STAGE INIT code=2\d\d value=\d+',
        b'P4 FILE PROGRESS uploaded=3393986 contiguous=3393986 total=3393986 pending=0 done=0',
        rb'P4 STAGE COMPLETE code=2\d\d value=\d+',
        b'P4 STAGE SYNC_SUCCESS code=0 value=3393986',
        b'P4 FILE result id='+alias+b' bytes=3393986 ret=0 PASS']
    relevant = [d for d in ats if re.match(rb'P4 (?:FILE (?:begin|result|PROGRESS)|V217 PUT route|'
        rb'STAGE (?:INIT|PUT|PART_RANGE|COMPLETE|SYNC_SUCCESS) )', d)]
    check(len(relevant)==len(expected) and all(re.fullmatch(p,d) for p,d in zip(expected,relevant)),
          'transaction evidence sequence')
    check(not any(b'RETRY_INIT' in d or b'PUT_RECONCILE' in d for d in ats), 'retry or reconciliation')
    status = re.fullmatch(expected[5],relevant[5])[1]
    if route=='B':
        check(ats.count(b'P4 STAGE PUT_HTTP code='+status+b' value=3393986') == 1, 'B submitted bytes')
    return status.decode()


def registration():
    with (ARC/'registration.csv').open(encoding='ascii',newline='') as f:
        entries = list(csv.DictReader(f))
    check(len(entries)==8 and ''.join(r['route'] for r in entries)==ORDER, 'registration order')
    ids = set()
    for i,r in enumerate(entries,32):
        name = 'L%d'%i
        check((r['round'],r['seq'],r['test_id'],r['manifest'],r['status']) ==
              (name,str(i-31),'V218-'+name,'p4218%d.jsn'%i,'RESERVED'), 'registration identity')
        folder = BASE/name
        data = (folder/r['manifest']).read_bytes()
        check(hashlib.sha256(data).hexdigest()==r['manifest_sha256'],'registered input hash')
        meta = json.loads(data)
        ident = str(meta['localFileId'])
        check(re.fullmatch(r'\d{14}',ident) and ident not in ids and
              (folder/'reserved.lock').read_text().split()==[ident,r['route'],'reserved','only']
              and meta['sha256']==review.LIVE_SHA and int(meta['fileSize'])==SIZE, 'reserved input')
        ids.add(ident)
        r['id_bytes']=ident.encode()
    return entries


def write_sample(path,row):
    with path.open('x',encoding='ascii',newline='') as f:
        writer=csv.DictWriter(f,review.FIELDS)
        writer.writeheader()
        writer.writerow(row)
        f.flush()
        os.fsync(f.fileno())


def failed_sample(row, seen, route):
    # Save only unambiguous observed boundaries. No estimated end or receipt.
    ats=[d for port,d in seen if port==4]
    ticks={}
    invalid=set()
    for port,ns,data in row.pop('_timing'):
        m=MARK.search(data)
        if not m:
            continue
        stage=m[2].decode()
        side='H' if stage in ('START','CONFIRM','END') else route
        if stage in ticks or m[1].decode()!=side or port!=(6 if side=='A' else 4):
            invalid.add(stage)
        else:
            ticks[stage]=ns
    for stage in invalid:
        ticks.pop(stage,None)
    for key,stage in zip(review.TIMES,STAGES):
        if 'START' in ticks and stage in ticks and ticks[stage]>=ticks['START']:
            row[key]=str((ticks[stage]-ticks['START'])//1000000)
    response=[m[1].decode() for data in ats for m in [re.fullmatch(rb'P4 STAGE PUT code=([2-5]\d\d) value=0',data)] if m]
    if 'REPLY' in ticks and len(response)==1:
        row['http']=response[0]
    if 'BODY1' in ticks and ats.count(b'P4 STAGE PART_RANGE code=0 value=3393986')==1:
        row['body_B']=str(SIZE)
    progress=[re.fullmatch(rb'P4 FILE PROGRESS uploaded=(\d+) contiguous=(\d+) total=3393986 pending=(\d+) done=\d+',d) for d in ats]
    progress=[m for m in progress if m]
    if progress:
        for key,value in zip(('uploaded_B','contiguous_B','pending'),progress[-1].groups()):
            row[key]=value.decode()
        if int(row['pending'])>0:
            row['account']='PENDING'
        elif 'CONFIRM' in ticks and row['uploaded_B']==row['contiguous_B']==str(SIZE):
            row['account']='CONFIRMED'
    if 'BODY1' in ticks and 'REPLY' not in ticks and not response:
        row.update(result='LOST',reason='PUT_REPLY_UNOBSERVED')
    return row


def before_put_failure(path, row):
    return initial_failure_code(path.read_text(encoding='ascii'), row['test_id'], row['route']) is not None


def run_one(r, prior):
    folder = BASE/r['round']
    tag = r['round']+'_'+datetime.now().strftime('%H%M%S_%f')
    outdir = ARC/r['round']
    outdir.mkdir(exist_ok=True)
    check(not (folder/'once.lock').exists(), 'ID already locked')
    with Capture() as cap, (outdir/(tag+'_gate.log')).open('x') as g:
        tid, signal = gate(cap, FW_VERSION, g, True)
        sim = cap.at(b'AT+CIMI',rb'^(\d{14,16})$')[1]
        network = cap.at(b'AT+COPS?',rb'^\+COPS:\s*(\d+,\d+,"[^"\r\n]+",\d+)$')[1]
        signature = hashlib.sha256(sim+b'/'+network).hexdigest()
        pin = BASE/'fixture-network.sha256'
        if not pin.exists():
            lock(pin,signature)
        check(pin.read_text().strip()==signature,'SIM or serving network changed')
        current = list(cap.lines)
        gate_end = max(i for i,e in enumerate(current) if e.port==6 and b'SPI BOOT SYNC PASS tid='+tid in e.data)
        check(not any(any(tag in e.data for tag in (b'Starting AROM',b'SW_RESET',b'Version Name:',
                  b'SPI DMA READY')) for e in current[gate_end+1:]),'board reset after offline gate')
        signals = prior+[signal]
        check(min(signals)>=-89 and max(signals)<=-79 and max(signals)-min(signals)<=6, 'RSRP gate')
        cmd = 'app p4uploadfile /NOR:/p4large35.m4a /NOR:A/'+r['manifest']
        if r['route']=='B':
            cmd += ' --ats-tls'
        alias = r['test_id'].encode()
        row=dict.fromkeys(review.FIELDS,'NA')
        row.update(seq=r['seq'],route=r['route'],version='W52UART-R10TIMING',test_id=r['test_id'],
            approval='YES',source='LIVE',env='original-r1',sha256=review.LIVE_SHA,input_B=str(SIZE),
            clock='MONO_MS',rsrp_dbm=str(signal),result='FAIL',reason='EVIDENCE',account='UNKNOWN')
        with (outdir/'events.tsv').open('x',encoding='ascii') as log:
            lock(folder/'once.lock', r['test_id']+' '+r['route']+' '+r['manifest_sha256'])
            offset = cap.send(4,cmd.encode())
            seen = collect(cap,offset,r['id_bytes'],alias,log,re.compile(rb'V218 H END t=\d+'),240)
            lines = cap.lines[offset:]
            try:
                found = markers(lines,r['route'])
                stamps, discrepancy = clock_check(found)
                print('MAX_INTERVAL_DISCREPANCY_MS',round(discrepancy,2),file=log,flush=True)
                check(discrepancy<=LIMIT_MS,'live clock discrepancy')
                status = verify(seen,r['route'],alias)
            except ValueError as exc:
                print('EVIDENCE_FAILURE',str(exc),file=log,flush=True)
                pre_put=before_put_failure(outdir/'events.tsv',row)
                if pre_put:
                    row.update(reason='INITIAL_INIT_FAILED',body_B='0')
                row['_timing']=[(e.port,e.ns,e.data) for e in lines if b'V218 ' in e.data]
                write_sample(outdir/'sample.csv',failed_sample(row,seen,r['route']))
                if pre_put:
                    print(r['round'],'initial INIT failed before PUT; original attempt retained',flush=True)
                    return signal
                raise
        row.update(result='OK',reason='NONE',body_B=str(SIZE),http=status,
            account='CONFIRMED',uploaded_B=str(SIZE),contiguous_B=str(SIZE),pending='0',
            **dict(zip(review.TIMES,map(str,stamps))))
        review.measure(row)
        write_sample(outdir/'sample.csv',row)
        print(r['round'],r['route'],'PASS host ms',stamps,'RSRP',signal,flush=True)
        return signal


def run():
    check(__debug__, 'assertions required')
    for board,digest in [('ATS3085E',ATS_SHA),('UMA503',UMA_SHA)]:
        check((FLASH/(board+'.pass')).read_text().strip()==digest,'paired flash receipt')
    signals=[]
    entries = registration()
    verified = []
    for r in entries:
        f=ARC/r['round']/'sample.csv'
        if not f.exists():
            run_one(r,signals)
        with f.open(newline='') as stream:
            reader = csv.DictReader(stream)
            check(reader.fieldnames == review.FIELDS, 'sample columns')
            row, = reader
        check(all(row[k] == r[k] for k in ('test_id','seq','route')), 'registered sample')
        check((BASE/r['round']/'once.lock').read_text().split() ==
              [r['test_id'],r['route'],r['manifest_sha256']], 'once lock mismatch')
        if row['result'] != 'OK':
            if before_put_failure(f.parent/'events.tsv',row):
                row.update(body_B='0',reason='INITIAL_INIT_FAILED')
            else:
                check(r['round'] == 'L35' and row['reason']=='EVIDENCE' and
                      row['end_ms']=='NA' and row['account']=='UNKNOWN', 'unresolved attempt')
                # Desktop accepted this particular local release for the remaining independent IDs.
                for name,digest in (
                    ('MAIN_PLAN_L36.md','124a52d6acb0ca5a1ebd6f9909f454742df07a73c30761c22a0d0a4c18cacadc'),
                    ('L35/events.tsv','88dac3796477c5a3a4763c50fa74bc23191a0f0c3cefccf137d123a761c457e6'),
                    ('L35/ats-local-idle.log','81d9b1f986c8eb711472242bd9ba80a234f18083d1b28c2597bce33fa1276960'),
                    ('L35/recovery-release-gate.log','a474ac69a7804506aa0fe9765d1a08a60568cf47acd9e84785046cfe15c50eba')):
                    check(hashlib.sha256((ARC/name).read_bytes()).hexdigest()==digest,'local release evidence')
                row['reason']='OBSERVATION_TIMEOUT'
        review.measure(row)
        signals.append(int(row['rsrp_dbm']))
        verified.append(row)
    with (ARC/'live.csv').open('x',encoding='ascii',newline='') as f:
        writer=csv.DictWriter(f,review.FIELDS)
        writer.writeheader()
        writer.writerows(verified)
    with (ARC/'live.csv').open() as stream:
        return review.report(review.review(stream))


if __name__=='__main__':
    raise SystemExit(run())
