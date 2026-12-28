"""Offline L27 audit. Only the two byte streams and the frozen plan are inputs."""
import argparse
import hashlib
import csv
import json
import re
import zlib
from functools import lru_cache
from pathlib import Path

LABEL = 'P4_V2_0_V2.0.11_L27'
FILES = dict(A=LABEL+'_COM4.log', U=LABEL+'_COM6.log')
M = json.loads(Path(__file__).with_name('manifest.json').read_text(encoding='utf-8-sig'))
PLAN = M['cases']
PLAIN = 3393986
BITS = PLAIN * 8
LIMIT = {0: 7757682, 1: 9050629}
ANSI = re.compile(rb'\x1b\[[0-9;?]*[a-zA-Z]')
OLD = re.compile(rb'P4V(?!211\b)\d{3}\b')
FATAL = re.compile(rb'SPI11 FAIL|SPI11 DMA fail|FATAL ERROR|HardFault|Kernel panic|P4V211\s+FAULT\b', re.I)
SCHEMA = {
    'A': dict(CASE='name mode hz', FLOW='take crc down dc hit tail',
              TIME='proof open close ms lo hi', BUS='bus batch seal pairs rate retry again',
              SPI='dma ready bodySpi bodyWait ctrl credit', WAIT='ctrl arm data seal fetch',
              DIST='n p50 p95 max pre post', WORK='fill pack check gap lease write',
              PIPE='on start join seen samples moved high', SPAN='span overlap block stall neg prep',
              SINK='eat sc shortN zero age polls', LEASE='park restore rx tx mask grant free err',
              TLS='plain wire records tail aes bulk reject', MEM='cp pp cf pf worker shell',
              RESULT='rc total'),
    'U': dict(CASE='name mode', FLOW='take crc down dc hits',
              BUS='arms batch seal retry pairs', RING='hz arm resume wait',
              WORK='unpack check copy consume', CTRL='ctrl pub wake fallback',
              SINK='eat sc shortN zero age high expire', MEM='heap low ss alloc live', RESULT='rc ticks')
}


def identity(s):
    return 'pair=%s build=%s v=211 plan=1' % (M['pair'], M[s])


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
    require(buf.count(b'P4V')==buf.count(b'P4V211 '),side+' 截断或混合标识',Incomplete)
    require(not OLD.search(buf), side+' 旧版或混包', Incomplete)
    require(not FATAL.search(buf), side+' 固件异常或 FAULT')
    for stop, starts in re.findall(rb'SPI11 DMA close blocks=\d+ stop=(\S+) rx_starts=(\d+)', buf):
        require(stop == b'0/0' and starts == b'1', side+' SPI DMA 关闭异常')
    for match in re.finditer(rb'P4V211\b', buf):
        pos = match.start()
        end = buf.find(b'!', pos, pos+512)
        where = f'{side} 字节 {pos}'
        require(end > 0 and b'P4V211' not in buf[pos+6:end], where+' 截断或交错', Incomplete)
        fields = clean_record(buf[pos:end]).split()
        require(len(fields) >= 3 and fields[0] == 'P4V211' and fields[2] == side,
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
    cancel = fault == 'EXPIRE'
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
    pipe,span,sink,peer=a['PIPE'],a['SPAN'],a['SINK'],u['SINK']
    parallel = name in ('tls1','tls2')
    check(time['ms'] <= a['RESULT']['total'] < c['seconds']*1000 and
          0 < u['RESULT']['ticks'] < c['seconds']*200, '整项时间越界')
    check(proof+time['open']+span['neg']+span['prep'] <= (time['ms']+10)*1000, '正文或准备计时错误')
    if parallel:
        # Replay capacity decisions independently from the device.
        pending, queued, edge, launches, peak = False, 0, 9120, 0, 0
        produced=0
        for length in [4125]*828+[2527]:
            if pending:
                launches+=ceildiv(length-29,1024)
                if queued+length>8192 or length==2527:
                    pending=False
                    edge+=9120
            produced+=length
            if produced>=edge and length!=2527:
                pending=True
                queued=produced-edge
                peak=max(peak,queued)
        check(pipe['on']==1 and pipe['start']==pipe['join']==launches==2975 and
              0<pipe['seen']<=launches and pipe['seen']<=pipe['samples']<=8*pipe['seen'] and
              pipe['samples']<=pipe['moved']<=511*pipe['seen'] and pipe['high']==peak==8190,
              '在途帧、RC 采样或缓冲上限错误')
        check(0<span['overlap']<=min(pipe['moved'],span['span']) and
              span['span']+span['block']<=spi['bodySpi']+1 and
              0<span['stall']<=proof and span['block']>0, '重叠或阻塞证据不符')
    else:
        check(not any(pipe.values()) and not any(span[k] for k in ('span','overlap','block','stall')),
              '串行档出现并行计数')
    if fault in ('LIMIT','EXPIRE'):
        check(all(sink[k]==peer[k] for k in ('eat','sc','shortN','zero','age')) and
              peer['high']==9600 and peer['expire']==int(cancel) and
              sink['eat']==(257 if cancel else 14403) and
              sink['sc']==pattern_crc(sink['eat'],17*i) and sink['shortN']==(1 if cancel else 55)
              and sink['zero']>0 and sink['polls']==sink['zero']+(0 if cancel else 55)
              and sink['polls']<=254 and (16 if cancel else 8)<=sink['age']<=u['RESULT']['ticks']
              and (sink['age']-3)*5000<=spi['credit']<=(time['ms']+10)*1000,
              '短吃、零信用、消费校验或超时证据不符')
    else:
        check(not any(sink.values()) and not any(peer.values()) and not spi['credit'],'意外背压')
    retry = int(fault in ('DUP', 'CONFLICT', 'ORDER', 'CRC'))
    again = int(fault == 'DROP')
    check(ab['retry'] == retry and ab['again'] == again and ub['retry'] == int(fault in ('ORDER', 'CRC')),
          '补传计数不符')
    turns = ceildiv(take, 480*mode)
    if mode == 20:
        arms, seal, batch = turns+retry, 0, ceildiv(take, 4800)+2*retry
    else:
        arms, seal = int(take>0), turns+retry
        batch = seal*(1 if mode == 9 else 2)
    # OPEN, POLL and each successful ARM can return one page. The last page
    # needs a subsequent ACK. CANCEL takes the place of the final POLL.
    polls = max(1, ceildiv(down, 360)+1-2-(turns if mode == 20 else 1))
    pairs = 2*(2+arms+polls+sink['polls']+int(fault == 'STALE'))+again
    slots = batch*10
    check(ab['pairs'] == ub['pairs'] == pairs and ab['batch'] == ub['batch'] == batch and
          ab['seal'] == ub['seal'] == seal and ub['arms'] == arms and ab['rate'] == 2*arms and
          ab['bus'] == (slots+2*pairs)*512, 'PAIR、批次、物理槽或切频不符')
    check(dist['n'] == pairs+batch+seal and dist['p50'] <= dist['p95'] <= dist['max'] <= spi['ready']
          and sum(a['WAIT'].values()) == spi['ready'] , 'READY 分布或阶段计数异常')
    body = spi['bodySpi']+spi['bodyWait']
    check((proof == 0) == cancel and spi['bodyWait'] <= spi['ready'] and spi['bodySpi'] <= spi['dma']
          and (body == 0 if cancel else 0 < spi['bodySpi'] and body <= proof+1)
          and proof < c['seconds']*1000000 and proof+time['open'] <= (time['ms']+10)*1000,
          '正文计时异常')
    if c['up']>=PLAIN:
        check(spi['bodySpi']>=batch*5120 and a['WORK']['pack'] and a['WORK']['check']
              and spi['bodyWait'] and spi['bodySpi']<=proof,'全长 SPI、READY 或工作量不符')
    check(186000000 <= time['lo'] <= a['CASE']['hz'] <= time['hi'] <= 187000000 and u['RING']['hz'] > 0,
          '时钟异常')
    check(0 < am['worker'] <= 8192 and 0 < am['shell'] <= 2048 and 0 < um['ss'] <= 8192
          and 0 < um['low'] <= um['heap'] and not um['live'] and um['alloc'] == (9600 if mode == 20 else 0),
          '栈、堆或释放异常')
    check(am['cf'] and am['pf'],'内存池水位缺失')
    check(max(am[k] for k in ('cp', 'pp', 'cf', 'pf')) <= 49152, '内存池越界')
    if c['tls']:
        check(tls == dict(plain=PLAIN, wire=3418027, records=829, tail=2498, aes=4144, bulk=3314, reject=1)
              and span['neg'] and span['prep'] and time['open'] and time['close'] and 0<a['WORK']['write']<=proof and am['cp'] and am['pp'], 'TLS、握手或硬件批量证据不符')
        check(lease['park'] == lease['restore'] == turns+1+(turns-1+pipe['start'] if parallel else 0) and not lease['err'] and
              lease['grant'] == lease['free'] >= 2*tls['aes'] and lease['grant'] % 2 == 0 and
              lease['rx'] and lease['tx'] and lease['mask'] and
              not (lease['rx'] & (lease['tx'] | lease['mask'])), 'DMA 所有权或回收异常')
    else:
        check(not any(span.values()) and not any(tls.values()) and not any(lease.values()) and not time['open'] and not time['close']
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


# UART shell echoes can be interrupted by a whole asynchronous print. Match
# only the observed message grammars at exact token boundaries, without
# deleting anything from the stream used for protocol, fault or offset checks.
_BAT = rb'\[bat_drv\]\[I\]\[122\]: current avg: [0-9]{1,4}ma\r\n'
_BTC = rb'\[BTC\] (?:\.-){1,32}\^[0-9a-f]{1,4}-[0-9]{1,4}-[0-9a-f]{1,8}\r\n'
_ECHO = re.compile(rb'(?m)^(?:uart:~\$ )?app p4pipebench (?P<bat>'+_BAT+
                   rb')?(?P<action>all|sta(?:'+_BTC+rb')?tus)(?=\r?$)')


def command_echo(trace):
    echoes=list(_ECHO.finditer(trace))
    actions=['all' if m['action']==b'all' else 'status' for m in echoes]
    require(actions in (['all'],['status','all']) and trace.count(b'p4pipebench')==len(echoes)
            and b'p4pipebench stop' not in trace, '单次命令证据不完整或额外命令', Incomplete)
    start=echoes[-1]
    require(len(re.findall(rb'(?m)^all\r?$',trace))==int(bool(start['bat'])),
            '孤立或重复的 all 回显',Incomplete)
    if len(echoes)==2:
        require(echoes[0].end()<trace.find(b'L27 active=')<start.start(),'状态回显顺序异常',Incomplete)
    if start['bat']:
        require(len(echoes)==2 and trace.count(b'L27 active=')==1 and
                b'L27 active=0 run=0 case=0 pass=0 rc=0 fatal=0' in trace.splitlines(),
                '交错回显缺少空闲证据',Incomplete)
    require(start.end()<trace.find(b'SPI11 DMA open')<trace.find(b'P4V211 BEGIN'),
            '发令、DMA 与 BEGIN 顺序异常',Incomplete)
    return start


def audit(raw, rows, notes, acquired=False):
    require((M['proto'], M['plan']) == (211, 1) and [c['id'] for c in PLAN] == list(range(1, 21)),
            '清单版本或编号不符', Incomplete)
    begin, ats, _, ae, ai = parse(raw.get('A', b''), 'A')
    remote, uma, resource, ue, ui = parse(raw.get('U', b''), 'U')
    require(begin == remote, '双端 run 或启动代号不同', Incomplete)
    notes.append("配对 {pair}，ATS {A}，UMA {U}。".format(**M)+
                 "run={r}，generation={generation}。".format(**begin))
    trace=ANSI.sub(b'',raw['A'])
    start=command_echo(trace)
    require(not start['bat'] or acquired,'交错发令回显需要完整控制和时间证据',Incomplete)
    opens=re.findall(rb'SPI11 DMA open rx_reload=1 ring=1024 tx_finite=512 rxch=(\d+) txch=(\d+) rev=11c-r5',trace)
    closes=re.findall(rb'SPI11 DMA close blocks=(\d+) stop=0/0 rx_starts=1',trace)
    require(len(opens)==len(closes)==1 and trace.count(b'SPI11 DMA open')==trace.count(b'SPI11 DMA close')==1
            and trace.index(b'SPI11 DMA open')<trace.index(b'P4V211 BEGIN')<trace.index(b'SPI11 DMA close')<trace.index(b'P4V211 END'),
            'SPI 开关证据缺失或重复',Incomplete)
    require(int(closes[0])==11+sum(a['BUS']['bus']//512+4 for a in ats),'总帧数不符')
    rx,tx=map(int,opens[0])
    require(rx!=tx and max(rx,tx)<16 and all(a['LEASE']['rx']==1<<rx and a['LEASE']['tx']&(1<<tx)
            for a in ats if a['TLS']['records']),'启动通道不符')
    for marker in [b'SPI DMA READY L27 SSP2 RX30 TX29',b'SPI BOOT SYNC V2 ready L27']:
        require(raw['U'].count(marker)==1,'UMA 启动证据缺失或重复',Incomplete)
    require(ae['ms'] >= sum(a['RESULT']['total'] for a in ats), 'ATS 总时长小于逐项用时之和')
    for c, a, u in zip(PLAN, ats, uma):
        mode = c['mode']
        metrics = check_case(c, a, u, mode)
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
    notes.append('正确性 PASS。20 项双端核对完成，故障命中并恢复，END 后均 IDLE，fatal=0。')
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
    serial=by_name['serial']['proof_us']
    slow=max(by_name[k]['proof_us'] for k in ('tls1','tls2'))
    spread=abs(by_name['tls1']['proof_us']-by_name['tls2']['proof_us'])
    faster=slow<min(serial,7809477)
    notes.append(f'并行慢值 {slow} µs，两次相差 {spread} µs。同轮串行 {serial} µs，L26 慢值 7809477 µs。'
                 + ('两项均改善，观察到加速。' if faster else '未同时改善，不能报告加速。')
                 + '仅一轮对照，不能排除板端与轮次波动。')
    notes.append('TLS 冲刺层级 '+('≥5' if BITS>=5*slow else '≥4' if BITS>=4*slow else '<4')+' Mbps。')
    for r in rows:
        if r['tls']:
            notes.append(('{name} 整项 {A_RESULT_total} ms，负例验证 {A_SPAN_neg} µs，正例预处理 {A_SPAN_prep} µs，'
                          '握手 {A_TIME_open} µs，正文 {proof_us} µs，READY {A_SPI_bodyWait} µs，'
                          '等待 DMA 收尾 {A_SPAN_block} µs，排空阻塞 {A_SPAN_stall} µs，'
                          '重叠估计 {A_SPAN_overlap} µs，进度 {A_PIPE_moved} B，暂存峰值 {A_PIPE_high} B。').format(**r))
    notes.append('重叠只统计同一批 GCM 计算内两次均非零且递减的 TX 余量，逐段取墙钟与字节差按 8 MHz 换算值的较小者。'
                 '包含采样开销，不能作为精确线上时间。受限档仅模拟本地消费。')
    notes.append('CSV 的 WAIT 和 DIST 覆盖整项，分位数为直方图桶上界与实测最大值的较小值。'
                 '控制、写入及两端计时可能重叠，不叠加。UMA 的 RING、WORK 与 CTRL 的 ctrl/pub 按各项 RING.hz 换算，'
                 '200 Hz 时分辨率为 5 ms，零计数可低于分辨率。RESULT.ticks 为 5 ms 时基。')
    notes.append('仅限双板本地合成数据与 TLS 记录供数。未验证 TCP、跨板解密或业务迁移。')
    return 'PASS' if passed else 'PARTIAL'


def acquisition(path, raw):
    """Validate the reset order and both continuous byte indexes through tail."""
    trace=ANSI.sub(b'',raw['A'])
    echo=command_echo(trace)
    require(trace.count(b'L27 active=')==1 and
            b'L27 active=0 run=0 case=0 pass=0 rc=0 fatal=0' in trace.splitlines() and
            0<=trace.find(b'P4V211 READY A')<trace.index(b'L27 active=')<echo.start(),
            '缺少一次全零空闲确认',Incomplete)
    control=(path/'control.log').read_text('utf8').splitlines()
    events=[row.split(' ',1)[1] for row in control]
    stamps=[int(row.split(' ',1)[0]) for row in control]
    require(stamps==sorted(stamps) and control,'控制时间倒退',Incomplete)
    order=['COM4 + COM6 recording, COM6 receive only','CGMM exact UMA503-V7',
           'prior ATS status idle, run=0, pass=0','one ordinary V7 reset, fresh evidence starts',
           'V7 USB disconnected in reset, one ordinary ATS reboot',
           'original V7 USB stable and adapters matched','COM4 sent status',
           'fresh dual BOOT READY + idle confirmed','single all reserved','COM4 sent all',
           'dual IDLE tail complete']
    require([e for e in events if e in order]==order and
            [e for e in events if e.startswith('COM4 sent ')]==[order[6],order[9]] and
            not any(e.startswith(('STOP','COM4 sent stop')) for e in events) and
            'ATS storage safe eject requested' in events[events.index(order[5]):events.index(order[6])]
            and int((path/'start.reserved').read_text())>0, '控制段或单次授权缺失',Incomplete)
    reset,drop,stable=map(events.index,order[3:6])
    phases=[i for i,e in enumerate(events) if e.startswith('V7 enum ')]
    require(phases and all(reset<i<stable and events[i] in
            ('V7 enum absent','V7 enum same-port ROM','V7 enum normal') for i in phases)
            and events[drop-1] in ('V7 enum absent','V7 enum same-port ROM')
            and phases[-1]>drop and events[phases[-1]]=='V7 enum normal'
            and 0<=stamps[drop]-stamps[reset]<=25000000000, '缺少断枚举及原位置回归', Incomplete)
    sample=re.fullmatch(r'V7 original samples=(\d+) stable_ms=(\d+) after_reboot_ms=(\d+)',events[stable-1])
    require(sample and sum(e.startswith('V7 original ') for e in events)==1
            and int(sample[1])>=10 and 3000<=int(sample[2])<=int(sample[3]) and int(sample[3])>=16000
            and int(sample[2])*1000000<=stamps[stable]-stamps[phases[-1]]+20000000
            and int(sample[3])*1000000<=stamps[stable]-stamps[drop]+20000000,
            'USB 稳定期证据不足',Incomplete)
    if path.name=='L27_02' or any('recovery' in e for e in events):
        import recovery
        require(events[:3]==['receipts '+recovery.TRACE,'L27_02 recovery L27_01 '+recovery.INDEX,order[0]]
                and sum(e.startswith('receipts ') or 'recovery' in e for e in events)==2,
                '恢复回执或来源不符',Incomplete)
    reserved=int((path/'start.reserved').read_text())
    require(stamps[events.index(order[7])]<=reserved<=stamps[events.index(order[8])],
            '发令预留时间不符',Incomplete)
    offsets=dict(A=0,U=0)
    # Locate bytes in the original, unstripped stream, never in a normalized copy.
    start=raw['A'].find(echo.group())
    require(start>=0 and raw['A'].count(echo.group())==1,'原始命令回显不唯一',Incomplete)
    echo_times=[]
    began={}
    idle={}
    last=0
    end=None
    with (path/'timing.csv').open(encoding='utf8',newline='') as f:
        reader=csv.DictReader(f)
        require(reader.fieldnames==['time_ns','side','offset','size'],'时间索引表头错误',Incomplete)
        for row in reader:
            require(None not in row and all(re.fullmatch(r'[0-9]+',row[k] or '') for k in ('time_ns','offset','size')),
                    '时间索引格式错误',Incomplete)
            t,side,off,size=int(row['time_ns']),row['side'],int(row['offset']),int(row['size'])
            require(last<=t and end is None,'时间索引乱序',Incomplete)
            last=t
            if side=='END':
                require(off==size==0,'尾段标记损坏',Incomplete)
                end=t
                continue
            require(side in offsets and off==offsets[side] and size>0,'双录覆盖不连续',Incomplete)
            offsets[side]+=size
            if side=='A' and off<=start+len(echo.group())-1 and offsets[side]>start:
                echo_times.append(t)
            if side not in began and b'P4V211 BEGIN ' in raw[side][:offsets[side]]:
                began[side]=t
            if side not in idle and re.search(rb'P4V211 IDLE [AU] [^!]{1,256}!',raw[side][:offsets[side]]):
                idle[side]=t
    require(end and len(idle)==2 and end-max(idle.values())>=10000000000 and
            all(offsets[s]==len(raw[s]) for s in 'AU'),'双录缺失或尾段不足',Incomplete)
    require(echo_times and len(began)==2 and stamps[events.index(order[9])]<=echo_times[0]
            and echo_times[-1]<=min(began.values()) and end<=stamps[events.index(order[-1])],
            '控制发令、回显、BEGIN 或尾标时序异常',Incomplete)
    return dict(echo_offset=start,echo_size=len(echo.group()),echo_ns=echo_times,
                begin_ns=began,idle_ns=idle,end_ns=end,tail_ns=end-max(idle.values()),bytes=offsets)

def analyze(raw, folder=None, extra=None, controlled=False, source=None):
    rows, notes = [], []
    try:
        if controlled:
            try:acquisition(Path(source if source is not None else folder),raw)
            except Incomplete:
                raise
            except (OSError,KeyError,ValueError,IndexError,TypeError,csv.Error) as e:
                raise Incomplete('采集控制或时间索引异常') from e
        verdict = audit(raw, rows, notes, acquired=controlled)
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
            fault = re.search(rb'P4V211 FAULT A r=(\d{1,10}) i=(\d{1,3}) g=(\d{1,10}) '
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


def inventory(folder):
    expected=set(FILES.values())|{'timing.csv','control.log','start.reserved','segments.sha256','cases.csv','RESULT.md'}
    seen=set()
    for line in (folder/'SHA256SUMS.txt').read_text('utf8').splitlines():
        h,name=line.split('  ',1)
        require(name in expected and name not in seen and
                hashlib.sha256((folder/name).read_bytes()).hexdigest()==h,'日志清单不符',Incomplete)
        seen.add(name)
    require(seen==expected,'日志清单不完整',Incomplete)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='离线核对 L27 双端原始日志')
    parser.add_argument('folder', type=Path)
    folder = parser.parse_args().folder
    data = {s: (folder/n).read_bytes() if (folder/n).is_file() else b'' for s, n in FILES.items()}
    import tempfile
    # Never overwrite a capture or its hash manifest when rechecking.
    with tempfile.TemporaryDirectory() as work:
        report=Path(work)
        try:
            inventory(folder)
            extra=None
        except (OSError,KeyError,ValueError,IndexError,TypeError,csv.Error):
            extra='invalid acquisition'
        result, checked = analyze(data, report, extra, controlled=True, source=folder)
        print((report/'RESULT.md').read_text('utf8'))
    print(result,len(checked))
    raise SystemExit(0 if result == 'PASS' else 1)
