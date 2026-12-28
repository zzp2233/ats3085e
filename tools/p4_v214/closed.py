"""Read-only, single-capture L30_03 audit. No device discovery or execution."""
import csv
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/'tools/p4_v214').is_dir())
OUT = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.14'
LOGS = OUT/'logs'
RUN = LOGS/'L30_03'
INDEX = '9735a21ea0999d6494a25ace6b446430487919c5bbde3911168d05e0ee67190c'
JOB = 2528114589
NAMES = dict(A='P4_V2_0_V2.0.14_L30_COM4.log', U='P4_V2_0_V2.0.14_L30_COM6.log')


def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def inventory(folder, file):
    names = set()
    for line in file.read_text('utf-8-sig').splitlines():
        digest, name = line.split('  ', 1)
        path = folder/name
        assert name.casefold() not in {n.casefold() for n in names}
        assert path.resolve(strict=True) == path and folder in path.parents
        assert sha(path) == digest, name
        names.add(name)
    return names


def provenance():
    # Only file checks from the frozen capture tools. Never call the launcher.
    import recovery
    import bench
    index = OUT/'evidence/L30_closed.sha256'
    assert sha(index) == INDEX
    names = inventory(OUT, index)
    paths = {OUT/name for name in names}
    assert {p for p in LOGS.iterdir() if p.name.lower().startswith('l30')} == {
        p if p.parent == LOGS else p.parent for p in paths}
    for d in (LOGS/'L30_01', LOGS/'L30_02', RUN):
        assert set(d.iterdir()) == {p for p in paths if p.parent == d}
        main = inventory(d, d/'SHA256SUMS.txt')
        assert inventory(d, d/'segments.sha256') == {'pre_A.log', 'pre_U.log'}
        with zipfile.ZipFile(next(d.glob('*.zip'))) as archive:
            assert len(archive.namelist()) == len(main)+1
            assert set(archive.namelist()) == main | {'SHA256SUMS.txt'}
            for n in archive.namelist():
                assert archive.read(n) == (d/n).read_bytes()
        if d != RUN:
            recovery.prior_interruption(d)
    for both, name, digest in [(False, 'L30_01', recovery.INDEX), (True, 'L30_01_02', recovery.BOTH)]:
        src = OUT/('evidence/'+name+'.index')
        assert sha(src) == digest and recovery.original_index(ROOT, OUT, both) == src.read_bytes()
    trace = recovery.TRACE
    assert (LOGS/'L30.receipt').read_text() == trace
    for key, val in [('L30.recover', recovery.INDEX), ('L30_03.recover', recovery.BOTH)]:
        assert (LOGS/key).read_bytes() == (trace+' '+val+'\n').encode()
    bench.receipt(None, ROOT/'.local/bench-capture'/trace)
    bench.offline()
    inventory(ROOT, OUT/'source.sha256')
    # The pinned launcher manifest contains absolute paths in both repositories.
    bench.launchers()
    inventory(ROOT, OUT/'evidence/delivery-index.sha256')
    for name in ('closed.py', 'report.py', 'replay.py'):
        assert sha(OUT/name) == sha(ROOT/'tools/p4_v214'/name)
    for path in (OUT/'evidence/ATS_L30').rglob('*.orig'):
        assert sha(path) == sha(ROOT/path.relative_to(OUT/'evidence/ATS_L30').with_suffix(''))
    for ver, file in [(9,'SHA256SUMS.txt'), (10,'DELIVERY.sha256'), (11,'SHA256SUMS.txt'),
                      (12,'SHA256SUMS.txt'), (13,'SHA256SUMS.txt')]:
        d = OUT.parent/('V2.0.'+str(ver))
        inventory(d, d/file)
    inventory(ROOT, OUT.parent/'V2.0.11/recovery.sha256')
    for segment, digest in [
        ('V2.0.9/logs/L25_05','ac6f5d477d3a9b67ea5fae1d2164e3125fa9466878ddf8a6c9468c7eede82484'),
        ('V2.0.10/logs/L26_01/fresh_03','fb7282425270aa2f1f6778782020113c5c3eac1d6c216feda80ef37e6aaf4597'),
        ('V2.0.11/logs/L27_02','f8f01efb2d4cd8cfa8ab5b6b684db98446d2bc80f54e39e54f0dfb44f653272c')]:
        d = OUT.parent/segment
        inventory(d, d/'SHA256SUMS.txt')
        assert sha(next(d.glob('*.zip'))) == digest


def timeline(raw):
    ctl = (RUN/'control.log').read_text('ascii').splitlines()
    events = [s.split(' ', 1)[1] for s in ctl]
    times = [int(s.split()[0]) for s in ctl]
    assert times == sorted(times) and len(events) == 25
    assert events[1] == 'L30_03 recovery L30_01+02 '+sha(OUT/'evidence/L30_01_02.index')
    assert events[-5:] == ['all offset=40703', 'fresh dual BOOT READY + idle confirmed',
                           'single all reserved', 'COM4 sent all', 'dual IDLE tail complete']
    assert int((RUN/'start.reserved').read_bytes()) == times[-3] <= times[-2]
    a = raw['A']
    echo = b'app p4echobench all\r\n'
    status = b'app p4echobench status\r\nL30 active=0 run=0 case=0 pass=0 rc=0 fatal=0\r\n'
    pre = (RUN/'pre_A.log').read_bytes()
    assert pre.count(b'p4echobench') == 1 and pre.index(status) == 743
    assert a.count(b'p4echobench') == 2 and a.index(status) == 38974 and a.index(echo) == 40703
    assert a.count(b'dbg reboot') == 1 and a.index(b'dbg reboot') < a.index(b'P4V214 BOOT')
    assert all(b'p4echobench' not in x for x in (raw['U'], (RUN/'pre_U.log').read_bytes()))
    offsets = dict(A=0, U=0)
    chunks = dict(A=[], U=[])
    last = times[7]
    end = None
    table = csv.reader((RUN/'timing.csv').read_text('ascii').splitlines())
    assert next(table) == ['time_ns', 'side', 'offset', 'size']
    for stamp, side, off, size in table:
        stamp, off, size = map(int, (stamp, off, size))
        assert end is None and last <= stamp
        last = stamp
        if side == 'END':
            assert off == size == 0
            end = stamp
        else:
            assert off == offsets[side] and size > 0
            offsets[side] += size
            chunks[side].append((off+size, stamp))

    def seen(side, pos):
        return next(t for limit, t in chunks[side] if limit >= pos)

    assert offsets == {s:len(raw[s]) for s in 'AU'} and end == times[-1]
    milestones = {}
    for side, data in raw.items():
        for tag in (b'BOOT', b'READY', b'BEGIN', b'END', b'IDLE'):
            token = b'P4V214 '+tag+b' '+side.encode()+b' '
            assert data.count(token) == 1
            pos = data.index(b'!', data.index(token))+1
            milestones[side+'_'+tag.decode()] = seen(side, pos)
        assert milestones[side+'_READY'] <= times[-5]
        assert seen('A', 40722) <= milestones[side+'_BEGIN'] <= times[-2]+25*10**9
    assert times[-2] <= seen('A', 40704) <= seen('A', 40722)
    assert times[17] <= seen('A', 38975) <= seen('A', 39045) <= times[19]
    idle = max(milestones[s+'_IDLE'] for s in 'AU')
    assert end-idle >= 10**10
    return dict(bytes=offsets, chunks={s:len(chunks[s]) for s in 'AU'}, complete_ns=milestones,
                all_echo_ns=[seen('A', 40704), seen('A', 40722)], sent_ns=times[-2],
                control_ms=(end-times[0])//10**6, fresh_ms=(end-times[7])//10**6,
                sent_to_idle_ms=(idle-times[-2])//10**6, tail_ms=(end-idle)//10**6)


def parse(data, side):
    # The frozen run has no split protocol lines. Parse raw bytes without ANSI removal.
    records = re.findall(rb'P4V214 ([A-Z]+) ([AU]) ([^!\r\n]+) !', data)
    assert len(records) == data.count(b'P4V')
    it = iter(records)

    def get(tag, i=None):
        name, sender, buf = next(it)
        assert (name.decode(), sender.decode()) == (tag, side)
        if tag in ('BOOT', 'READY'):
            build = '6e69fe619fb4' if side == 'A' else 'c32dc7046614'
            assert buf.decode() == 'pair=923fa0b9 build='+build+' v=214 plan=1'
            return
        pairs = [word.split('=') for word in buf.decode().split()]
        d = {k:int(v) for k,v in pairs}
        assert len(d) == len(pairs)
        if i is not None:
            assert d.pop('r') == JOB and d.pop('i') == i
            if i and tag != 'TICK':
                assert d.pop('g') == ((JOB ^ (0x9e3779b9*i)) & 0xffffffff) | 0x80000000
        return d

    get('BOOT')
    if side == 'U':
        assert get('RESOURCE') == dict(heap=876720, low=876720, rx=30, tx=29, tasks=1)
    get('READY')
    begin = get('BEGIN', 0)
    assert begin == (dict(count=32, generation=571, prep=581) if side == 'A' else dict(count=32, generation=571))
    cases = []
    ticks = []
    for i in range(1, 33):
        row = {}
        tags = 'CASE FLOW BUS TIME LEASE MEM PUT RESULT' if side == 'A' else 'CASE FLOW BUS MEM RESULT'
        for tag in tags.split():
            if side == 'A' and i == 31 and tag == 'FLOW':
                for _ in range(11):
                    x = get('TICK', i)
                    assert x['ms'] >= (ticks[-1]['ms'] if ticks else 0)+7000
                    assert x['bytes'] > (ticks[-1]['bytes'] if ticks else 0)
                    ticks.append(x)
            for k, v in get(tag, i).items():
                row[side+'_'+tag+'_'+k] = v
        cases.append(row)
    end = get('END', 0)
    assert end.pop('pass') == 32 and end.pop('rc') == 0
    assert get('IDLE', 0) == dict(fatal=0, stop=0) and next(it, None) is None
    return cases, ticks, end


def recompute(raw):
    timeline_info = timeline(raw)
    ats, ticks, end = parse(raw['A'], 'A')
    uma, _, ue = parse(raw['U'], 'U')
    assert not ue and end == {'ms':107562}
    assert raw['U'].count(b'SPI BOOT SYNC PASS tid=2528114589; paired session ready') == 1
    plan = [1,359,360,361,479,480,481,4095,4096,4097,8193,9119,9120,9121,9601,16385]*2
    plan[16], plan[30] = 8193, 3393986
    opened = closed = held = 0
    result = []
    for i, (x, y, n) in enumerate(zip(ats, uma, plan), 1):
        r = dict(id=i, run=JOB, generation=571, **x, **y)
        new = i in (1,10,18,24,31,32)
        opened += new
        closed += i in (9,17,24,30,31,32)
        rc = {9:-1002, 17:-1003}.get(i, 0)
        sub = 4096 if i == 17 else n
        assert x['A_CASE_n'] == n and x['A_CASE_idle'] == (10301 if i == 24 else 0)
        assert y['U_CASE_mode'] == 10 and y['U_RESULT_rc'] == 0 and y['U_RESULT_ticks'] < 42000
        assert [x['A_RESULT_'+k] for k in 'rc open close abort live'.split()] == [
            rc, opened, closed, int(rc != 0), opened-closed]
        assert [x['A_PUT_'+k] for k in 'path sub verify http drop fail'.split()] == [
            1 if new else 3, sub, sub, 0 if rc else 201, int(i == 9), int(i == 17)]
        assert x['A_FLOW_c'] > sub and (x['A_FLOW_s'] == 0 if rc else x['A_FLOW_s'] > 3)
        assert x['A_FLOW_c']+x['A_FLOW_s'] == x['A_FLOW_take'] == y['U_FLOW_take'] == y['U_FLOW_down']
        assert x['A_FLOW_crc'] == y['U_FLOW_crc'] == y['U_FLOW_dc']
        arms, pages = x['A_BUS_arms'], x['A_BUS_pages']
        assert arms == y['U_BUS_arms'] and pages == y['U_BUS_pages']
        assert x['A_FLOW_take'] <= min(4200*arms, 360*pages)
        assert x['A_BUS_pairs'] == y['U_BUS_pairs']+2 == 4+2*pages
        assert x['A_BUS_bus'] == (10*arms+2*x['A_BUS_pairs'])*512
        assert x['A_LEASE_park'] == x['A_LEASE_restore'] == arms+1
        assert x['A_LEASE_grant'] == x['A_LEASE_free'] > 0
        assert (x['A_LEASE_rx'], x['A_LEASE_tx'], x['A_LEASE_mask']) == (16, 8, 9)
        if new:
            held = x['A_MEM_held']
        assert x['A_MEM_held'] == held*(opened-closed) and bool(x['A_MEM_held']) == bool(opened-closed)
        assert y['U_MEM_live'] == 0 and y['U_MEM_alloc'] == 18340 and y['U_MEM_heap'] >= y['U_MEM_low'] >= 8192
        assert y['U_MEM_ss'] >= 1024 and y['U_BUS_wake'] >= y['U_BUS_fallback']
        assert min(x['A_MEM_stack'], x['A_MEM_worker'], 2*x['A_MEM_shell']) >= 1024
        assert sum(x['A_TIME_'+k] for k in ('head','body','reply')) <= x['A_TIME_call'] <= x['A_RESULT_ms'] < 190000
        result.append(r)

    def total(key):
        return sum(x[key] for x in result)

    frames = total('A_BUS_bus')//512+3+4+4
    assert raw['A'].count(('SPI11 DMA close blocks=%d stop=0/0 rx_starts=1'%frames).encode()) == 1
    bound = max(x['A_MEM_peak']+32*(1+x['A_MEM_headers']) for x in result)
    assert bound <= 81920
    full = result[30]
    assert ticks[-1]['ms'] < full['A_RESULT_ms'] and ticks[-1]['bytes'] < full['A_FLOW_take']
    fields = ('A_FLOW_take A_FLOW_c A_FLOW_s A_PUT_sub A_PUT_verify A_BUS_arms A_BUS_pages A_BUS_pairs '
              'U_BUS_pairs A_BUS_bus U_FLOW_down A_LEASE_park A_LEASE_restore A_LEASE_grant A_LEASE_free '
              'U_BUS_wake U_BUS_fallback A_CASE_idle A_RESULT_ms A_TIME_call A_TIME_dma A_TIME_ready')
    keys = 'A_MEM_peak A_MEM_stack A_MEM_worker A_MEM_shell U_MEM_heap U_MEM_low U_MEM_ss'
    metrics = dict(run=JOB, timeline=timeline_info, frames=frames, ticks=ticks, pool_bound=bound,
                   sums={k:total(k) for k in fields.split()}, suite_ms=end['ms'],
                   ranges={k:[min(x[k] for x in result), max(x[k] for x in result)] for k in keys.split()},
                   accepted=sum(x['A_PUT_verify'] for x in result if x['A_PUT_http']==201),
                   full_Mbps={k:round(8*full['A_PUT_verify']/full[k]/1000, 6)
                              for k in ('A_TIME_call','A_TIME_body','A_RESULT_ms')})
    return result, metrics


def outputs():
    raw = {s:(RUN/n).read_bytes() for s,n in NAMES.items()}
    rows, stats = recompute(raw)
    # Only now compare the independent reconstruction with the original CSV and parser.
    import analyze
    with (RUN/'cases.csv').open(encoding='utf-8-sig', newline='') as f:
        saved = [{k:int(v) for k,v in r.items()} for r in csv.DictReader(f)]
    verdict, replayed = analyze.analyze(raw, controlled=True, source=RUN)
    assert verdict == 'PASS' and replayed == saved == rows and len(rows) == 32
    stream = io.StringIO()
    table = csv.DictWriter(stream, fieldnames=list(rows[0])+['call_Mbps','body_Mbps','case_Mbps'], lineterminator='\n')
    table.writeheader()
    for row in rows:
        rates = {name+'_Mbps':format(8*row['A_PUT_verify']/row[k]/1000,'.6f') if row['A_PUT_http']==201 else ''
                 for name,k in [('call','A_TIME_call'),('body','A_TIME_body'),('case','A_RESULT_ms')]}
        table.writerow(dict(row, **rates))
    return {'physical.csv':stream.getvalue(), 'physical.json':json.dumps(stats, sort_keys=True, indent=2)+'\n'}


def main():
    if not __debug__:
        raise SystemExit('assertions required')
    provenance()
    for name, data in outputs().items():
        assert data.encode() == (OUT/'evidence'/name).read_bytes(), name
    print('PASS L30_03 closed, 32/32, one all, no repeat. Power NOT_RUN. Release NO-GO.')


if __name__ == '__main__':
    main()
