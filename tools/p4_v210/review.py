"""Read-only final L26 review. Never call a hardware or process API."""
import csv
import hashlib
import json
from pathlib import Path
import re
import tempfile
import zipfile

import analyze

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/'tools/p4_v210').is_dir())
OUT = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.10'
BASE = ROOT/'.local/t210/board_run_01'
LOG = OUT/'logs/L26_01'
# SHA-256 of each directory's sorted, nonrecursive "sha256  name\n" inventory.
PINS = {
    'prepare_01': '61a11701dbee5efcdec773f5e4af6ec8c208f35bde925c89e9750c6624c8cdb4',
    'fresh_02': '3890df4516892e0ff635c5b2334f1d3758ba64361b8a33d364870a195b4314a0',
    'fresh_03': '20e9e452cffccde2772630cdf53bcdb862fe2838c68da67001013d87cfb6c16c',
}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_pair():
    evidence = OUT/'evidence'
    inputs = (evidence/'pair-inputs.sha256').read_text('utf8').splitlines()
    check(len(inputs) == 36 and inputs[:2] == inputs[23:25], 'pair input order')
    m = json.loads((OUT/'manifest.json').read_bytes())
    check(m == analyze.M and len(m['cases']) == 42 and (m['proto'], m['plan']) == (210, 1),
          'manifest')
    for side, rows, key in [('A', inputs[:23], 'ats_source'), ('U', inputs[23:], 'uma_source')]:
        h = hashlib.sha256()
        for line in rows:
            expected, name = line.split('  ', 1)
            path = evidence/'source'/name
            data = path.read_bytes()
            check(sha(data) == expected, name)
            h.update(path.name.encode()+b'\0'+data)
        check(h.hexdigest() == m[key] and h.hexdigest()[:12] == m[side], side+' source digest')
    pair = sha((m['ats_source']+m['uma_source']+json.dumps(m['cases'])).encode())[:8]
    check(pair == m['pair'] == '0d4d638b', 'pair')
    header = evidence/'source/ATS/tools/p4_v210/pair210.h'
    check(header.read_bytes() == (ROOT/'.local/t210/u1/tmp/pair210.h').read_bytes()
          and f'#define PAIR_TEXT "{pair}"' in header.read_text('utf8'), 'pair headers')
    print('Paired source digests and headers PASS', pair, m['A'], m['U'])


def check_memory(rows):
    with (OUT/'memory.csv').open(encoding='utf-8-sig', newline='') as f:
        entries = {(r['profile'], r['region']): r for r in csv.DictReader(f)}
    def value(profile, region, col='free_B'):
        return int(entries[profile, region][col])
    for profile, region, key in [
            ('L26_a1', 'worker_stack', 'A_MEM_worker'), ('L26_a1', 'shell_stack', 'A_MEM_shell'),
            ('L26_a1', 'client_pool', 'A_MEM_cf'), ('L26_a1', 'peer_pool', 'A_MEM_pf'),
            ('L26_u1', 'ssp_stack', 'U_MEM_ss'), ('L26_u1', 'heap_case_low', 'U_MEM_low'),
            ('L26_u1', 'heap_after_each_case', 'U_MEM_heap')]:
        check(value(profile, region) == min(r[key] for r in rows), region+' water mark')
    for region, key in [('client_pool', 'A_MEM_cp'), ('peer_pool', 'A_MEM_pp')]:
        check(value('L26_a1', region, 'used_B') == max(r[key] for r in rows), region+' peak')
    check(value('L26_a1', 'sram') == 932864-920345 >= 8192 and
          value('L26_a1', 'share_ram') == 20991-20948 and
          value('L26_u1', 'static_ram') == 32768-25408, 'RAM margins')
    print('Memory table and run water marks PASS')


def segment(name):
    src = BASE if name == 'prepare_01' else BASE/name
    dst = LOG/name
    files = {p.name: p.read_bytes() for p in sorted(src.iterdir()) if p.is_file()}
    digest = sha(''.join(f'{sha(data)}  {key}\n' for key, data in files.items()).encode())
    check(digest == PINS[name], name+' original changed')
    check(set(files) == {p.name for p in dst.iterdir()}, name+' directory')
    for key, data in files.items():
        check((dst/key).read_bytes() == data, name+' archive '+key)
    for label in ['SHA256SUMS.txt', 'segments.sha256']:
        for line in files[label].decode().splitlines():
            h, key = line.split('  ', 1)
            check(h == sha(files[key]), name+' '+key)
    with zipfile.ZipFile(src/(analyze.LABEL+'_LOGS.zip')) as z:
        check(set(z.namelist()) == set(files)-{'pre_A.log','pre_U.log', analyze.LABEL+'_LOGS.zip'}
              and all(z.read(k) == files[k] for k in z.namelist()), name+' ZIP mismatch')
    raw = {s: files[n] for s, n in analyze.FILES.items()}
    timing = list(csv.DictReader(files['timing.csv'].decode().splitlines()))
    end = dict(A=0, U=0)
    now = 0
    for row in timing:
        s = row['side']
        check(int(row['time_ns']) >= now and int(row['offset']) == end[s] and int(row['size']) > 0,
              name+' timing')
        now = int(row['time_ns'])
        end[s] += int(row['size'])
    check(all(end[s] == len(raw[s]) for s in raw), name+' missing bytes')
    print(name, len(files), 'files, SHA + ZIP + timing coverage PASS, chunks', len(timing))
    ctrl = files['control.log'].decode().splitlines()
    check(all(b'P4V210 BEGIN' not in files['pre_'+s+'.log'] and b'p4spibench all' not in files['pre_'+s+'.log']
              for s in 'AU'), 'pre-reset job')
    if name != 'fresh_03':
        check('start.reserved' not in files and b'sent all' not in files['control.log']
              and all(b'P4V210 BEGIN' not in data and b'p4spibench all' not in data for data in raw.values()),
              name+' prior job')
        if name == 'prepare_01':
            check(b'FAULT U r=0 i=0 rc=-231' in raw['U'] and b'RING_START ret=-231 blocks=0' in raw['U'],
                  'preparation fault')
        else:
            check('STOP RuntimeError' in ctrl[-1] and b'P4V210 READY' not in raw['A'], 'preparation stop')
        return

    def stamp(s, marker):
        pos = raw[s].index(marker)+len(marker)
        return next(int(r['time_ns']) for r in timing
                    if r['side'] == s and int(r['offset'])+int(r['size']) >= pos)

    reservation = int(files['start.reserved'])
    sent, = [int(line.split()[0]) for line in ctrl if line.endswith('COM4 sent all')]
    check(sum(line.endswith('single all reserved') for line in ctrl) == 1 and
          raw['A'].count(b'p4spibench all') == 1 and b'p4spibench all' not in raw['U']
          and b'1.00_2612272204' in raw['A'], 'trigger or version')
    status = stamp('A', b'L26 active=0 run=0 case=0 pass=0 rc=0 fatal=0')
    latest = 0
    for s in 'AU':
        prefix = f'P4V210 READY {s} {analyze.identity(s)} !'.encode()
        ready = stamp(s, prefix)
        begin = stamp(s, f'P4V210 BEGIN {s} r=4178503545 i=0 count=42 generation=571 !'.encode())
        idle = stamp(s, f'P4V210 IDLE {s} r=4178503545 i=0 fatal=0 stop=0 !'.encode())
        check(ready <= status <= reservation <= sent <= begin < idle
              and begin-sent <= 25_000_000_000 and idle-sent <= 1_200_000_000_000, s+' event order')
        latest = max(latest, idle)
        print(s, 'READY BEGIN IDLE (ns)', ready, begin, idle, 'bytes', len(raw[s]), sha(raw[s]))
    print('status reserve sent last_chunk (ns)', status, reservation, sent, now)
    print('last data after both IDLE (s)', (now-latest)/1e9)
    with tempfile.TemporaryDirectory(dir=ROOT/'.local/t210') as tmp:
        verdict, rows = analyze.analyze(raw, Path(tmp))
        check(verdict == 'PASS' and len(rows) == 42, 'board verdict')
        for key in ['cases.csv','RESULT.md']:
            check((Path(tmp)/key).read_bytes() == files[key], key+' replay mismatch')
    # Three boot frames, CAP and END at four frames each, plus four CLOSE frames per case.
    frames = sum(r['A_BUS_bus']//512 for r in rows)
    check(frames+3+8+4*len(rows) == 50037 and
          b'SPI11 DMA close blocks=50037 stop=0/0 rx_starts=1' in raw['A'], 'DMA total')
    check([(r['id'], r['fault']) for r in rows if r['A_FLOW_hit']] ==
          list(zip([18,19,20,21,22,23,24,29,34], 'DUP CONFLICT STALE ORDER CRC DROP CANCEL CRC CRC'.split())),
          'injections')
    check([r['id'] for r in rows if r['A_RESULT_rc']] == [24] and
          rows[29]['proof_us'] > rows[34]['proof_us'] and all(r['mode'] == 19 for r in rows if not r['planned_mode']),
          'cancel or selection')
    print('42/42 replay byte-identical. DMA', frames, '+ 179 = 50037. Nine expected injections.')
    case_ms = sum(r['A_TIME_ms'] for r in rows)
    check(case_ms == 73858 and b'pass=42 rc=0 ms=77394 !' in raw['A'], 'suite duration')
    print('Suite ms, sum of TIME.ms, outside case timers (ms)', 77394, case_ms, 77394-case_ms)
    check_memory(rows)
    print('case proof_us bodyWait_us bodySpi_us other_us open_us close_inside_proof_us ms outside_open_and_proof_us Mbps')
    for r in rows:
        if r['up'] < 3000000:
            continue
        proof = r['proof_us']
        check(r['A_FLOW_take'] == r['U_FLOW_take'] == 3393986+829*29*r['tls'] and
              r['A_FLOW_crc'] == r['U_FLOW_crc'] and r['down'] == 0, 'full length')
        print(r['name'], proof, r['A_SPI_bodyWait'], r['A_SPI_bodySpi'], r['other_us'], r['A_TIME_open'],
              r['A_TIME_close'], r['A_TIME_ms'], 1000*r['A_TIME_ms']-proof-r['A_TIME_open'], '%.6f' % (27151888/proof))
    for prefix, bound in [('raw',7757682), ('tls',9050629)]:
        trials = [r for r in rows if r['name'] in (prefix+'1',prefix+'2')]
        check(len(trials) == 2 and all(r['mode'] == 19 for r in trials), prefix)
        slow = max(trials, key=lambda r:r['proof_us'])
        proof = slow['proof_us']
        check(proof <= bound, prefix+' target')
        print(prefix, slow['name'], 'target margin, 5 Mbps margin, max READY (us)',
              bound-proof, 5430377-proof, max(r['A_SPI_bodyWait'] for r in trials))
    for k in 'A_MEM_worker A_MEM_shell A_MEM_cp A_MEM_pp A_MEM_cf A_MEM_pf U_MEM_heap U_MEM_low U_MEM_ss U_MEM_live'.split():
        values = [row[k] for row in rows]
        print(k, 'min/max', min(values), max(values))
    print('PASS L26 only')


def review():
    check_pair()
    seen = set()
    for line in (LOG/'SHA256SUMS.txt').read_text('utf8').splitlines():
        h, name = line.split('  ', 1)
        check(name not in seen and sha((LOG/name).read_bytes()) == h, name)
        seen.add(name)
    check(seen == {x.relative_to(LOG).as_posix() for x in LOG.glob('*/*') if x.is_file()},
          'capture inventory coverage')
    for name in PINS:
        segment(name)


if __name__ == '__main__':
    review()
