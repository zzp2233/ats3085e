"""Offline L26 audit. Only the two byte streams and the frozen plan are inputs."""
import argparse
import csv
import json
import re
import zlib
from functools import lru_cache
from pathlib import Path

LABEL = 'P4_V2_0_V2.0.10_L26'
FILES = dict(A=LABEL+'_COM4.log', U=LABEL+'_COM6.log')
M = json.loads(Path(__file__).with_name('manifest.json').read_text(encoding='utf-8-sig'))
PLAN = M['cases']
PLAIN = 3393986
BITS = PLAIN * 8
LIMIT = {0: 7757682, 1: 9050629}
ANSI = re.compile(rb'\x1b\[[0-9;?]*[a-zA-Z]')
OLD = re.compile(rb'P4V(?!210\b)\d{3}\b')
FATAL = re.compile(rb'SPI11 FAIL|FATAL ERROR|HardFault|Kernel panic|P4V210\s+FAULT\b', re.I)
SCHEMA = {
    'A': dict(CASE='name mode hz', FLOW='take crc down dc hit tail',
              TIME='proof open close ms lo hi', BUS='bus batch seal pairs rate retry again',
              SPI='dma ready bodySpi bodyWait ctrl credit', WAIT='ctrl arm data seal fetch',
              DIST='n p50 p95 max pre post', WORK='fill pack check gap lease write',
              LEASE='park restore rx tx mask grant free err',
              TLS='plain wire records tail aes bulk reject', MEM='cp pp cf pf worker shell',
              RESULT='rc'),
    'U': dict(CASE='name mode', FLOW='take crc down dc hits',
              BUS='arms batch seal retry pairs', RING='hz arm resume wait',
              WORK='unpack check copy consume', CTRL='ctrl pub wake fallback',
              MEM='heap low ss alloc live', RESULT='rc ticks')
}


def identity(s):
    return 'pair=%s build=%s v=210 plan=1' % (M['pair'], M[s])


class Incomplete(ValueError):
    """Missing or ambiguous evidence."""


class Failed(ValueError):
    """Positive evidence of a failed check."""


def require(ok, why, error=Failed):
    if not ok:
        raise error(why)


def clean_record(buf):
    return re.sub(rb'[\r\n]+(?:\[[\d :./-]+\][ \t]*)?', b'', ANSI.sub(b'', buf)).decode('ascii', 'replace').strip()


def records(buf, side):
    buf = ANSI.sub(b'', buf)
    require(not OLD.search(buf), side+' 旧版或混包', Incomplete)
    require(not FATAL.search(buf), side+' 固件异常或 FAULT')
    for stop, starts in re.findall(rb'SPI11 DMA close blocks=\d+ stop=(\S+) rx_starts=(\d+)', buf):
        require(stop == b'0/0' and starts == b'1', side+' SPI DMA 关闭异常')
    for match in re.finditer(rb'P4V210\b', buf):
        pos = match.start()
        end = buf.find(b'!', pos, pos+512)
        where = f'{side} 字节 {pos}'
        require(end > 0 and b'P4V210' not in buf[pos+6:end], where+' 截断或交错', Incomplete)
        fields = clean_record(buf[pos:end]).split()
        require(len(fields) >= 3 and fields[0] == 'P4V210' and fields[2] == side,
                where+' 来源或格式错误', Incomplete)
        yield fields[1], fields[3:], where


def parse(buf, side):
    it = iter(records(buf, side))
    current = next(it, None)

    def read(tag, schema):
        nonlocal current
        require(current is not None, f'{side} 缺少 {tag}', Incomplete)
        actual, fields, where = current
        require(actual == tag, where+f' 缺少、重复或错序，期望 {tag}', Incomplete)
        values = {}
        if tag in ('BOOT', 'READY'):
            require(' '.join(fields) == identity(side), where+' 配对身份不符', Incomplete)
        else:
            keys = schema.split()
            require(len(keys) == len(fields), where+f' {tag} 字段数错误', Incomplete)
            for key, item in zip(keys, fields):
                prefix = key+'='
                msg = where+f' {tag}.{key} 格式错误'
                require(item.startswith(prefix), msg, Incomplete)
                value = item[len(prefix):]
                if key == 'name':
                    values[key] = value
                    continue
                signed = key in ('rc', 'err', 'stop', 'fatal')
                wide = side == 'U' and tag in ('WORK', 'CTRL', 'RING') and key not in ('hz', 'wake', 'fallback')
                require(re.fullmatch(r'-?[0-9]{1,20}' if signed else r'[0-9]{1,20}', value), msg, Incomplete)
                n = int(value)
                require(-(1 << 31) <= n < 1 << (31 if signed else 64 if wide else 32), msg, Incomplete)
                values[key] = n
        current = next(it, None)
        return values

    read('BOOT', '')
    resource = {}
    if side == 'U':
        resource = read('RESOURCE', 'heap low rx tx tasks')
        require(0 < resource['low'] <= resource['heap'] and
                (resource['rx'], resource['tx'], resource['tasks']) == (30, 29, 1), 'UMA 启动资源异常')
    read('READY', '')
    begin = read('BEGIN', 'r i count generation')
    run = begin['r']
    require(run & 1 and begin['generation'] & 1 and not begin['i'] and begin['count'] == len(PLAN),
            side+' BEGIN 身份或总数错误', Incomplete)

    def event(tag, schema, i=0):
        d = read(tag, 'r i '+schema)
        require((d.pop('r'), d.pop('i')) == (run, i), f'{side} {i} {tag} 混会话或错号', Incomplete)
        return d

    cases = []
    for c in PLAN:
        i = c['id']
        gen = ((run ^ (0x9e3779b9*i)) & 0xffffffff) | 0x80000000
        case = {}
        ticks = []
        for tag, schema in SCHEMA[side].items():
            if side == 'A' and tag == 'FLOW':
                while current and current[0] == 'TICK':
                    t = event('TICK', 'ms tx rx', i)
                    prev = ticks[-1] if ticks else dict(ms=0, tx=0, rx=0)
                    require(prev['ms']+7000 <= t['ms'] < c['seconds']*1000 and
                            prev['tx'] <= t['tx'] <= c['up'] and prev['rx'] <= t['rx'] <= c['down'],
                            f'A {i} TICK 进度异常')
                    ticks.append(t)
            d = event(tag, 'g '+schema, i)
            require(d.pop('g') == gen, f'{side} {i} {tag} 代号不符', Incomplete)
            case[tag] = d
        require(case['CASE']['name'] == c['name'], f'{side} {i} 清单名称不符', Incomplete)
        if ticks:
            t = ticks[-1]
            require(t['ms'] <= case['TIME']['ms'] and t['tx'] <= case['FLOW']['take'], f'A {i} TICK 越界')
        cases.append(case)
    end = event('END', 'pass rc ms' if side == 'A' else 'pass rc')
    idle = event('IDLE', 'fatal stop')
    require(current is None, side+' 终态后重复作业或重启', Incomplete)
    require(end['pass'] == len(PLAN) and not end['rc'] and not any(idle.values()), side+' END/IDLE 异常')
    return begin, cases, resource, end, idle


def ceildiv(n, d):
    return (n+d-1)//d


@lru_cache(maxsize=128)
def pattern_crc(n, seed):
    pattern = bytes(range(256))*189
    start = seed % 256
    block = pattern[start:start+48000]
    crc = 0
    for _ in range(n//48000):
        crc = zlib.crc32(block, crc)
    return zlib.crc32(block[:n % 48000], crc)


def check_case(c, a, u, mode):
    name, i, fault = c['name'], c['id'], c['fault']
    cancel = fault == 'CANCEL'
    take = 9600 if cancel else c['up']
    down = c['down']
    af, uf = a['FLOW'], u['FLOW']
    ab, ub = a['BUS'], u['BUS']
    time, spi, dist = a['TIME'], a['SPI'], a['DIST']
    lease, tls, am, um = a['LEASE'], a['TLS'], a['MEM'], u['MEM']
    proof = time['proof']

    def check(ok, msg):
        require(ok, f'{i} {name} {msg}')

    check(a['CASE']['mode'] == u['CASE']['mode'] == mode and mode in (9, 19, 20), '档位不符')
    check(a['RESULT']['rc'] == u['RESULT']['rc'] == (-21 if cancel else 0), '返回码异常')
    check(af['take'] == uf['take'] == take and af['down'] == uf['down'] == down and
          af['tail'] == ((take-1) % 480+1 if take else 0), '字节或尾长错误')
    check(af['crc'] == uf['crc'] and af['dc'] == uf['dc'] == pattern_crc(down, 93+29*i), '双端 CRC 不符')
    if not c['tls']:
        check(af['crc'] == pattern_crc(take, 0 if c['up'] == PLAIN else 17*i), '上行 pattern CRC 不符')
    check(af['hit'] == int(fault != 'NONE') and uf['hits'] == int(fault not in ('NONE', 'DROP')), '故障命中异常')
    retry = int(fault in ('DUP', 'CONFLICT', 'ORDER', 'CRC'))
    again = int(fault == 'DROP')
    check(ab['retry'] == retry and ab['again'] == again and ub['retry'] == int(fault in ('ORDER', 'CRC')),
          '补传计数不符')
    turns = ceildiv(take, 480*mode)
    if mode == 20:
        arms, seal, batch = turns+retry, 0, ceildiv(take, 4800)+2*retry
    else:
        arms, seal = 1, turns+retry
        batch = seal*(1 if mode == 9 else 2)
    # OPEN, POLL and each successful ARM can return one page. The last page
    # needs a subsequent ACK. CANCEL takes the place of the final POLL.
    polls = max(1, ceildiv(down, 360)+1-2-(turns if mode == 20 else 1))
    pairs = 2*(2+arms+polls+int(fault == 'STALE'))+again
    slots = batch*10
    check(ab['pairs'] == ub['pairs'] == pairs and ab['batch'] == ub['batch'] == batch and
          ab['seal'] == ub['seal'] == seal and ub['arms'] == arms and ab['rate'] == 2*arms and
          ab['bus'] == (slots+2*pairs)*512, 'PAIR、批次、物理槽或切频不符')
    check(dist['n'] == pairs+batch+seal and dist['p50'] <= dist['p95'] <= dist['max'] <= spi['ready']
          and sum(a['WAIT'].values()) == spi['ready'] and not spi['credit'], 'READY 分布或阶段计数异常')
    body = spi['bodySpi']+spi['bodyWait']
    check((proof == 0) == cancel and spi['bodyWait'] <= spi['ready'] and spi['bodySpi'] <= spi['dma']
          and (body == 0 if cancel else 0 < spi['bodySpi'] and body <= proof+1)
          and proof < c['seconds']*1000000 and proof+time['open'] <= (time['ms']+10)*1000,
          '正文计时异常')
    check(186000000 <= time['lo'] <= a['CASE']['hz'] <= time['hi'] <= 187000000 and u['RING']['hz'] > 0,
          '时钟异常')
    check(0 < am['worker'] <= 8192 and 0 < am['shell'] <= 2048 and 0 < um['ss'] <= 8192
          and 0 < um['low'] <= um['heap'] and not um['live'] and um['alloc'] == (9600 if mode == 20 else 0),
          '栈、堆或释放异常')
    check(max(am[k] for k in ('cp', 'pp', 'cf', 'pf')) <= 49152, '内存池越界')
    if c['tls']:
        check(tls == dict(plain=PLAIN, wire=3418027, records=829, tail=2498, aes=4144, bulk=3314, reject=1)
              and time['open'] and a['WORK']['write'] and am['cp'] and am['pp'], 'TLS、握手或硬件批量证据不符')
        check(lease['park'] == lease['restore'] == turns+1 and not lease['err'] and
              lease['grant'] == lease['free'] >= 2*tls['aes'] and lease['grant'] % 2 == 0 and
              lease['rx'] and lease['tx'] and lease['mask'] and
              not (lease['rx'] & (lease['tx'] | lease['mask'])), 'DMA 所有权或回收异常')
    else:
        check(not any(tls.values()) and not any(lease.values()) and not time['open'] and not time['close']
              and not am['cp'] and not am['pp'] and am['cf'] == am['pf'] == 49144, '非 TLS 资源异常')
    full = c['up'] in (PLAIN, 3418027)
    return dict(mode=mode, window_B=480*mode, physical_slots=slots, data_slots=slots-seal,
                padding_B=(slots-seal)*480-take-retry*mode*480, proof_us=proof,
                other_us=proof-body, Mbps=round(BITS/proof, 6) if full else '',
                target_us=LIMIT[c['tls']] if full else '',
                margin_us=LIMIT[c['tls']]-proof if full else '',
                margin5_us=BITS//5-proof if full else '')


def flatten(row, prefix, d):
    row.update((prefix+'_'+k, v) for k, v in d.items())


def audit(raw, rows, notes):
    require((M['proto'], M['plan']) == (210, 1) and [c['id'] for c in PLAN] == list(range(1, 43)),
            '清单版本或编号不符', Incomplete)
    begin, ats, _, ae, ai = parse(raw.get('A', b''), 'A')
    remote, uma, resource, ue, ui = parse(raw.get('U', b''), 'U')
    require(begin == remote, '双端 run 或启动代号不同', Incomplete)
    notes.append("配对 {pair}，ATS {A}，UMA {U}。".format(**M)+
                 "run={r}，generation={generation}。".format(**begin))
    best = None
    require(ae['ms'] >= sum(a['TIME']['ms'] for a in ats), 'ATS 总时长小于逐项用时之和')
    for c, a, u in zip(PLAN, ats, uma):
        mode = c['mode'] or (best and best[1])
        metrics = check_case(c, a, u, mode)
        if c['up'] == 182400 and (best is None or metrics['proof_us'] < best[0]):
            best = metrics['proof_us'], mode
        row = dict(pair=M['pair'], A_build=M['A'], U_build=M['U'], run=begin['r'], generation=begin['generation'],
                   g=((begin['r'] ^ (0x9e3779b9*c['id'])) & 0xffffffff) | 0x80000000)
        row.update(c, planned_mode=c['mode'])
        row.update(metrics)
        for side, case in (('A', a), ('U', u)):
            for tag, fields in case.items():
                flatten(row, side+'_'+tag, fields)
        for key, d in [('U_RESOURCE', resource), ('A_END', ae), ('A_IDLE', ai), ('U_END', ue), ('U_IDLE', ui)]:
            flatten(row, key, d)
        rows.append(row)

    by_name = {r['name']: r for r in rows}
    notes.append('正确性 PASS。42 项双端核对完成，故障命中并恢复，END 后均 IDLE，fatal=0。')
    notes.append('短样 9 档 %d µs，19 档 %d µs，选用 %d 档。' %
                 (by_name['sample9']['proof_us'], by_name['sample19']['proof_us'], best[1]))
    notes.append('正文从 ATS 开始生产至收到 UMA 校验完成，以 27151888 / 正文微秒数计算 Mbps。'
                 '握手单列。余量为目标时限减正文耗时，负值表示超时。')
    notes.append('|用例|档|正文 µs|Mbps|正文 READY µs|正文 SPI µs|其余 µs|握手 µs|目标余量 µs|5 Mbps 余量 µs|\n'
                 '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
    for r in rows:
        if r['Mbps'] != '':
            notes[-1] += ('\n|{name}|{mode}|{proof_us}|{Mbps:.6f}|{A_SPI_bodyWait}|{A_SPI_bodySpi}|'
                          '{other_us}|{A_TIME_open}|{margin_us}|{margin5_us}|').format(**r)
    passed = True
    for prefix, title, rate in [('raw', '裸流', 3.5), ('tls', 'TLS 记录供数', 3)]:
        runs = [by_name[prefix+n] for n in ('1', '2')]
        slow = max(runs, key=lambda r: r['proof_us'])
        ok = slow['margin_us'] >= 0
        passed &= ok
        notes.append(f"{title}优化档两次取慢值 {slow['name']}，{slow['Mbps']:.6f} Mbps，"
                     f"目标 ≥{rate} Mbps（≤{slow['target_us']} µs），{'达标' if ok else '未达标'}。")
        if prefix == 'raw':
            wait = max(r['A_SPI_bodyWait'] for r in runs)
            notes.append('两次裸流正文 READY 最大 %d µs，%s 2 s 争取目标，不参与硬判定。' %
                         (wait, '达到' if wait <= 2000000 else '未达到'))
    notes.append('CSV 的 WAIT 和 DIST 覆盖整项，分位数为直方图桶上界与实测最大值的较小值。'
                 '控制、写入及两端计时可能重叠，不叠加。UMA 的 RING、WORK 与 CTRL 的 ctrl/pub 按各项 RING.hz 换算，'
                 '200 Hz 时分辨率为 5 ms，零计数可低于分辨率。RESULT.ticks 为 5 ms 时基。')
    notes.append('仅限双板本地合成数据与 TLS 记录供数。未验证 TCP、跨板解密或业务迁移。')
    return 'PASS' if passed else 'PARTIAL'


def analyze(raw, folder=None, extra=None):
    rows, notes = [], []
    try:
        verdict = audit(raw, rows, notes)
    except Incomplete as e:
        verdict = 'INCOMPLETE'
        notes.append('正确性证据不完整，吞吐不判定。'+str(e))
    except Failed as e:
        verdict = 'FAIL'
        notes.append('正确性 FAIL，吞吐不判定。'+str(e))
    if extra:
        if verdict in ('PASS', 'PARTIAL'):
            notes = []
        verdict = 'INCOMPLETE'
        notes.append('采集停止、超时或异常，结果不可用于验收。')
    if verdict in ('INCOMPLETE', 'FAIL'):
        for side in 'AU':
            buf = ANSI.sub(b'', raw.get(side, b''))
            fault = re.search(rb'P4V210 FAULT A r=(\d{1,10}) i=(\d{1,3}) g=(\d{1,10}) '
                              rb'rc=(-?\d{1,10}) ring=(-?\d{1,10}) broken=(-?\d{1,10}) !', buf)
            if fault:
                notes.append('ATS 首次 FAULT，run=%s，项号=%s，g=%s，rc=%s，ring=%s，broken=%s。' %
                             tuple(v.decode() for v in fault.groups()))
            failure = FATAL.search(buf)
            if failure:
                notes.append(f'{side} 首个异常标记位于去除终端控制码后的字节 {failure.start()}。')
    if folder is not None:
        path = Path(folder)
        with (path/'cases.csv').open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ['id', 'name', 'proof_us', 'Mbps'])
            writer.writeheader()
            writer.writerows(rows)
        (path/'RESULT.md').write_text('\n\n'.join(['# '+LABEL+' '+verdict]+notes)+'\n', encoding='utf-8')
    return verdict, rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='离线核对 L26 双端原始日志')
    parser.add_argument('folder', type=Path)
    folder = parser.parse_args().folder
    data = {s: (folder/n).read_bytes() if (folder/n).is_file() else b'' for s, n in FILES.items()}
    result, checked = analyze(data, folder)
    print(result, len(checked), folder/'RESULT.md')
    raise SystemExit(0 if result == 'PASS' else 1)
