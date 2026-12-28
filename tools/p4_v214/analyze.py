"""Offline L30 audit. Only the two byte streams and the frozen plan are inputs."""
import argparse
import hashlib
import csv
import json
import re
import zlib
from functools import lru_cache
from pathlib import Path

LABEL = 'P4_V2_0_V2.0.14_L30'
FILES = dict(A=LABEL+'_COM4.log', U=LABEL+'_COM6.log')
M = json.loads(Path(__file__).with_name('manifest.json').read_text(encoding='utf-8-sig'))
PLAN = [dict(id=i) for i in range(1,33)]
ANSI = re.compile(rb'\x1b\[[0-9;?]*[a-zA-Z]')
OLD = re.compile(rb'P4V(?!214\b)\d{3}\b')
FATAL = re.compile(rb'SPI11 STOP|SPI11 FIRST|SPI11 FAIL|SPI11 DMA fail|FATAL ERROR|HardFault|Kernel panic|P4V214\s+FAULT\b', re.I)
SCHEMA={
    'A':dict(CASE='n idle',FLOW='take crc c s',BUS='arms pages pairs bus',
             TIME='call head body reply dma ready',LEASE='park restore rx tx mask grant free',
             MEM='peak headers held stack worker shell',PUT='path sub verify http drop fail',
             RESULT='rc open close abort live ms'),
    'U':dict(CASE='mode',FLOW='take crc down dc',BUS='arms pages pairs wake fallback',
             MEM='heap low ss alloc live',RESULT='rc ticks')
}

def identity(s):
    return 'pair=%s build=%s v=214 plan=1' % (M['pair'], M[s])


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
    require(buf.count(b'P4V')==buf.count(b'P4V214 '),side+' 截断或混合标识',Incomplete)
    require(not OLD.search(buf), side+' 旧版或混包', Incomplete)
    require(not FATAL.search(buf), side+' 固件异常或 FAULT')
    for stop, starts in re.findall(rb'SPI11 DMA close blocks=\d+ stop=(\S+) rx_starts=(\d+)', buf):
        require(stop == b'0/0' and starts == b'1', side+' SPI DMA 关闭异常')
    for match in re.finditer(rb'P4V214\b', buf):
        pos = match.start()
        end = buf.find(b'!', pos, pos+512)
        where = f'{side} 字节 {pos}'
        require(end > 0 and b'P4V214' not in buf[pos+6:end], where+' 截断或交错', Incomplete)
        fields = clean_record(buf[pos:end]).split()
        require(len(fields) >= 3 and fields[0] == 'P4V214' and fields[2] == side,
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
    begin = read('BEGIN', 'r i count generation'+(' prep' if side=='A' else ''))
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
                    t = event('TICK', 'ms bytes', i)
                    prev = ticks[-1] if ticks else dict(ms=0,bytes=0)
                    require(prev['ms']+7000 <= t['ms'] < 190000 and
                            prev['bytes']<=t['bytes']<=3600000,
                            f'A {i} TICK 进度异常')
                    ticks.append(t)
            d = event(tag, 'g '+schema, i)
            require(d.pop('g') == gen, f'{side} {i} {tag} 代号不符', Incomplete)
            case[tag] = d
        if ticks:
            t = ticks[-1]
            require(t['ms'] <= case['RESULT']['ms'] and t['bytes'] <= case['FLOW']['take'], f'A {i} TICK 越界')
        cases.append(case)
    end = event('END', 'pass rc ms' if side == 'A' else 'pass rc')
    idle = event('IDLE', 'fatal stop')
    require(current is None, side+' 终态后重复作业或重启', Incomplete)
    require(end['pass'] == len(PLAN) and not end['rc'] and not any(idle.values()), side+' END/IDLE 异常')
    return begin, cases, resource, end, idle


def flatten(row, prefix, d):
    row.update((prefix+'_'+k, v) for k, v in d.items())


# Match the raw span. Only complete known asynchronous prints can separate
# consecutive command bytes. Never erase free text, controls, or protocol records.
_BAT = rb'\[bat_drv\]\[I\]\[122\]: current avg: [0-9]{1,4}ma\r\n'
_BTC = rb'\[BTC\] (?:[.-]{1,64}(?:\^[0-9a-f]{1,4}-[0-9]{1,4}-[0-9a-f]{1,8})?|\^[0-9a-f]{1,4}-[0-9]{1,4}-[0-9a-f]{1,8})\r\n'
_CV = rb'\[bat_ctl\]\[I\]\[740\]: cv check: 450ma-225ma-90ma, real: [0-9]{1,4}ma\r\n'
_NTC = rb'\[bat_drv\]\[I\]\[1387\]: NTC ADC Value: 0x[0-9a-f]{1,4}\n\r\n'
_STATE = (rb'\[bat_drv\]\[I\]\[589\]: state:CHG_(?:INIT|LOW|PRECHARGE|NORMAL|CHARGE|FULL)'
          rb' CHG:0x[0-9a-f]{1,8} BDG:0x[0-9a-f]{1,8} dc5v:[01]-[0-9]{1,5}mv'
          rb' chargei_d:0x[0-9a-f]{1,8} bat:[0-9]{1,4}mv real_vol:[0-9]{1,4}mv'
          rb' percent:(?:100|[0-9]{1,2})% current:[0-9]{1,4}ma\r\n\n?')
_PRINT = re.compile(b'(?:'+b'|'.join((_BAT,_BTC,_CV,_NTC,_STATE))+b')')
PROMPTS=(b'uart:~$ ',b'\x1b[1;32muart:~$ \x1b[m')
_PROMPT = rb'(?:uart:~\$ |\x1b\[1;32muart:~\$ \x1b\[m)?'
IDLE = b'L30 active=0 run=0 case=0 pass=0 rc=0 fatal=0'
IDLE_LINE=re.compile(rb'(?m)^'+IDLE+rb'\r?\n')
_COMMANDS = {'reboot':b'dbg reboot','status':b'app p4echobench status','all':b'app p4echobench all'}


def boundary(data):
    return not data or data.endswith((b'\n',)+PROMPTS)


def _pattern(cmd):
    # Nonempty, typed log records only, including bursts between adjacent
    # command bytes. No wildcard or line deletion in the acceptance path.
    gap=_PRINT.pattern+b'{0,5}'
    return gap.join(re.escape(bytes([c])) for c in cmd)+gap


_ECHO = re.compile(rb'(?m)^'+_PROMPT+b'(?:'+b'|'.join(
    b'(?P<'+name.encode()+b'>'+_pattern(cmd)+b')' for name,cmd in _COMMANDS.items())+rb')(?=\r?\n)')


def _echoes(buf,expected):
    data=bytes(buf)
    matches=list(_ECHO.finditer(data))
    require([m.lastgroup for m in matches]==expected,'命令回显缺失、重复或错序',Incomplete)
    for m in matches:
        gaps=_PRINT.findall(m.group())
        require(len(gaps)<=6 and len(m.group())<=768 and
                all(a!=b for a,b in zip(gaps,gaps[1:])),'命令交织超限',Incomplete)
    rest=_ECHO.sub(b'',data)
    # Extra views are rejection-only. Do not strip ANSI or prints to accept a command.
    for view in (rest,_PRINT.sub(b'',rest)):
        clean=ANSI.sub(b'',view)
        require(not re.search(rb'(?im)p4echo|app[ \t]+p4|dbg[ \t]+reboot|^(?:uart:~\$ )?[ \t]*(?:all|stop|status|app p4\w*|dbg(?:[ \t].*)?)[ \t]*\r?$',clean),
                '额外命令或残片',Incomplete)
    return matches


def no_command(data):
    _echoes(data,[])
    require(not re.search(rb'L30 active=|SPI11 DMA open|SPI BOOT SYNC PASS',ANSI.sub(b'',data)),
            '未请求的状态或作业',Incomplete)


def _idle(data,echo):
    idle=IDLE_LINE.search(data)
    require(data.count(b'L30 active=')==1 and idle and echo.end()<idle.start()
            and ANSI.sub(b'',data).count(b'L30 active=')==1,'status echo',Incomplete)
    between=data[echo.end():idle.start()]
    require(len(between)<=768 and re.fullmatch(rb'\r?\n'+_PRINT.pattern+rb'{0,6}',between),
            '状态回显与响应之间含未知数据',Incomplete)


def reboot_echo(trace):
    data=bytes(trace)
    reboot,=_echoes(data,['reboot'])
    replies=list(re.compile(rb'(?m)^reboot\r?\n').finditer(data,reboot.end()))
    system=b'system reboot, type 0x0!'
    require(len(replies)==1 and data.count(b'system reboot,')==1 and
            reboot.end()<replies[0].start()<data.find(system)<data.find(b'P4V214 BOOT A'),
            '普通重启回显或启动顺序异常',Incomplete)


def status_echo(trace,fresh=False):
    data=bytes(trace)
    if fresh:
        _,echo=_echoes(data,['reboot','status'])
        reboot_echo(data[:echo.start()])
        require(0<=data.find(b'P4V214 READY A')<echo.start(),'状态查询早于 READY',Incomplete)
    else:
        echo,=_echoes(data,['status'])
    _idle(data,echo)
    require(not re.search(rb'SPI11 DMA open|SPI BOOT SYNC PASS',data),'状态前已有作业',Incomplete)


def prior_status(trace):
    status_echo(trace)


def command_echo(trace):
    data=bytes(trace)
    _,_,start=_echoes(data,['reboot','status','all'])
    status_echo(data[:start.start()],fresh=True)
    require(start.end()<data.find(b'SPI11 DMA open')<data.find(b'P4V214 BEGIN'),
            '发令、DMA 与 BEGIN 顺序异常',Incomplete)
    return start


def audit(raw,rows,notes,acquired=False):
    require(acquired and M['pair']=='923fa0b9' and M['count']==32,'需要受控双录',Incomplete)
    begin,ats,_,ae,_=parse(raw['A'],'A')
    remote,uma,resource,_,_=parse(raw['U'],'U')
    prep=begin.pop('prep')
    require(begin==remote,'双端代号不符',Incomplete)
    trace=ANSI.sub(b'',raw['A'])
    command_echo(raw['A'])
    opens=re.findall(rb'SPI11 DMA open rx_reload=1 ring=1024 tx_finite=512 rxch=(\d+) txch=(\d+) rev=11c-r5',trace)
    closes=re.findall(rb'SPI11 DMA close blocks=(\d+) stop=0/0 rx_starts=1',trace)
    require(len(opens)==len(closes)==1 and trace.count(b'SPI11 DMA open')==trace.count(b'SPI11 DMA close')==1
            and trace.index(b'SPI11 DMA open')<trace.index(b'P4V214 BEGIN')<trace.index(b'SPI11 DMA close')<trace.index(b'P4V214 END'),
            'SPI 开关证据',Incomplete)
    require(int(closes[0])==11+sum(x['BUS']['bus']//512 for x in ats),'DMA 总帧数')
    rx,tx=map(int,opens[0])
    require(rx!=tx and max(rx,tx)<16,'DMA 通道')
    for marker in [b'SPI DMA READY L30 SSP2 RX30 TX29',b'SPI BOOT SYNC V2 ready L30']:
        require(raw['U'].count(marker)==1,'UMA 启动标记',Incomplete)
    sync=b'SPI BOOT SYNC PASS tid=%d; paired session ready'%begin['r']
    require(raw['U'].count(b'SPI BOOT SYNC PASS')==1 and sync in raw['U'] and
            raw['U'].index(b'P4V214 READY U')<raw['U'].index(sync)<raw['U'].index(b'P4V214 BEGIN U'),
            'UMA 物理握手号或时序不符',Incomplete)
    require(ae['ms']>=prep+sum(x['RESULT']['ms']+x['CASE']['idle'] for x in ats),'总时间')
    op=cl=held=0
    for i,(x,y) in enumerate(zip(ats,uma),1):
        def check(ok,key): require(ok,'第 %d 项 %s'%(i,key))
        n=(1,359,360,361,479,480,481,4095,4096,4097,8193,9119,9120,9121,9601,16385)[(i-1)%16]
        if i==31:n=3393986
        if i==17:n=8193
        check(x['CASE']['n']==n and y['CASE']['mode']==10 and
              (x['CASE']['idle']>=10000 if i==24 else x['CASE']['idle']==0),'计划')
        start=i in (1,10,18,24,31,32)
        op+=start
        cl+=i in (9,17,24,30,31,32)
        err={9:-1002,17:-1003}.get(i,0)
        r=x['RESULT']
        check((r['open'],r['close'],r['abort'],r['live'],r['rc'])==(op,cl,int(bool(err)),op-cl,err)
              and y['RESULT']['rc']==0 and y['RESULT']['ticks']<42000,'开关与故障')
        put=x['PUT']
        sub=4096 if i==17 else n
        check(put==dict(path=1 if start else 3,sub=sub,verify=sub,http=0 if err else 201,
                        drop=int(i==9),fail=int(i==17)),'请求与响应')
        f=x['FLOW']
        g=y['FLOW']
        check(f['take']==g['take']==g['down']==f['c']+f['s'] and g['dc']==f['crc']==g['crc']
              and f['c']>sub and (f['s']==0 if err else f['s']>3),'回送')
        ab,ub=x['BUS'],y['BUS']
        arms,pages=ab['arms'],ab['pages']
        check(arms==ub['arms'] and pages==ub['pages'] and 0<arms<=pages and
              f['take']<=min(arms*4200,pages*360) and ab['pairs']==ub['pairs']+2==4+2*pages and
              ab['bus']==512*(2*ab['pairs']+10*arms) and ub['fallback']<=ub['wake'],'总线计数')
        l=x['LEASE']
        check(l['park']==l['restore']==arms+1 and l['rx']==1<<rx and l['tx'] and
              (i!=1 or l['tx']&(1<<tx)) and l['mask'] and not (l['rx']&(l['tx']|l['mask']))
              and l['grant']==l['free']>0 and not l['grant']%2,'DMA')
        am,um=x['MEM'],y['MEM']
        if start:held=am['held']
        if op!=cl:check(am['held']==held,'持久连接常驻池漂移')
        check(am['stack']>=1024 and am['worker']>=1024 and am['shell']>=512 and
              0<am['peak']<=81920-32*(am['headers']+1) and am['held']<=am['peak'] and
              bool(am['held'])==bool(op-cl) and um['ss']>=1024 and um['alloc']==18340 and
              um['heap']>=um['low']>=8192 and not um['live'],'资源')
        tm=x['TIME']
        check(tm['head']+tm['body']+tm['reply']<=tm['call']<=r['ms']<190000,'阶段时间')
        row=dict(id=i,run=begin['r'],generation=begin['generation'])
        for side,case in [('A',x),('U',y)]:
            for tag,v in case.items():flatten(row,side+'_'+tag,v)
        rows.append(row)
    notes.append('L30 双端 32 项对账通过，30 次 201，两次预期失败，6 次打开全部关闭。')
    notes.append('ATS PUT、工作线程和 Shell 最小余栈分别为 %d、%d、%d B。UMA 最小余栈 %d B，堆低水位 %d B，逐项释放后堆末值减首值 %+d B。'%(
        *(min(x['MEM'][key] for x in ats) for key in ('stack','worker','shell')),
        min(x['MEM']['ss'] for x in uma),min(x['MEM']['low'] for x in uma),
        uma[-1]['MEM']['heap']-uma[0]['MEM']['heap']))
    notes.append('ATS 总计 %d ms，准备 %d ms。UMA 释放后堆范围 %d 到 %d B。仅为合成密文 SPI 回送，功耗及公网均 NOT_RUN。'%
                 (ae['ms'],prep,min(x['MEM']['heap'] for x in uma),max(x['MEM']['heap'] for x in uma)))
    return 'PASS'

def acquisition(path, raw):
    """Validate the reset order and both continuous byte indexes through tail."""
    trace=bytes(raw['A'])
    echo=command_echo(trace)
    require(trace.count(b'L30 active=')==1 and
            b'L30 active=0 run=0 case=0 pass=0 rc=0 fatal=0' in trace.splitlines() and
            0<=trace.find(b'P4V214 READY A')<trace.index(b'L30 active=')<echo.start(),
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
    require(re.fullmatch(r'receipts FLASH_[0-9_]+',events[0]) and
            sum(e.startswith('receipts ') for e in events)==1, '回执缺失',Incomplete)
    if path.name in ('L30_02','L30_03') or any('recovery' in e for e in events):
        from recovery import TRACE,SOURCE
        require(path.name!='L30_02' and events[:2]==['receipts '+TRACE,SOURCE] and
                sum('recovery' in e for e in events)==1,'恢复来源缺失',Incomplete)
    def event_index(prefix,pattern):
        items=[(i,re.fullmatch(pattern,e)) for i,e in enumerate(events) if e.startswith(prefix)]
        require(len(items)==1 and items[0][1],'采集偏移缺失或重复',Incomplete)
        i,m=items[0]
        return (i,*map(int,m.groups()))
    q0,pre_start=event_index('pre status ',r'pre status offset=(\d+)')
    p0,pre_end,pre_read=event_index('pre idle ',r'pre idle complete end=(\d+) read=(\d+)')
    q1,fresh_start=event_index('fresh status ',r'fresh status offset=(\d+)')
    p1,fresh_end,fresh_read=event_index('fresh idle ',r'fresh idle complete end=(\d+) read=(\d+)')
    q2,all_start=event_index('all offset',r'all offset=(\d+)')
    require(events.index(order[1])<q0<p0<events.index(order[2]) and
            stable<q1<events.index(order[6])<p1<q2<events.index(order[7]) and
            pre_start<pre_end<=pre_read and fresh_start<fresh_end<=fresh_read<=all_start<=echo.start('all')
            and IDLE_LINE.search(trace).end()==fresh_end,'查询或发令偏移异常',Incomplete)
    status_echo(trace[fresh_start:all_start])
    if (path/'pre_A.log').is_file():
        pre=(path/'pre_A.log').read_bytes()
        prior_status(pre)
        prior_status(pre[pre_start:])
        require(pre_read<=len(pre) and IDLE_LINE.search(pre).end()==pre_end,'前段响应偏移异常',Incomplete)
    reserved=int((path/'start.reserved').read_text())
    require(stamps[events.index(order[7])]<=reserved<=stamps[events.index(order[8])],
            '发令预留时间不符',Incomplete)
    offsets=dict(A=0,U=0)
    # Locate bytes in the original, unstripped stream, never in a normalized copy.
    # The prompt may already have arrived before send. Time only the echoed
    # command bytes, including any interrupting prints, at their raw offsets.
    start=echo.start('all')
    size_echo=len(echo['all'])
    require(start>=0 and raw['A'].count(echo['all'])==1,'原始命令回显不唯一',Incomplete)
    echo_times=[]
    status_times=[]
    idle_chunk=None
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
            if side=='A' and off<fresh_end and offsets[side]>fresh_start:
                status_times.append(t)
                if offsets[side]>=fresh_end:idle_chunk=offsets[side]
            if side=='A' and off<=start+size_echo-1 and offsets[side]>start:
                echo_times.append(t)
            if side not in began and b'P4V214 BEGIN ' in raw[side][:offsets[side]]:
                began[side]=t
            if side not in idle and re.search(rb'P4V214 IDLE [AU] [^!]{1,256}!',raw[side][:offsets[side]]):
                idle[side]=t
    require(end and len(idle)==2 and end-max(idle.values())>=10000000000 and
            all(offsets[s]==len(raw[s]) for s in 'AU'),'双录缺失或尾段不足',Incomplete)
    require(status_times and idle_chunk==fresh_read and
            stamps[events.index(order[6])]<=status_times[0]<=status_times[-1]<=stamps[p1],
            '查询回显及首个完整响应时序异常',Incomplete)
    require(echo_times and len(began)==2 and stamps[events.index(order[9])]<=echo_times[0]
            and echo_times[-1]<=min(began.values()) and end<=stamps[events.index(order[-1])],
            '控制发令、回显、BEGIN 或尾标时序异常',Incomplete)
    return dict(echo_offset=start,echo_size=size_echo,echo_ns=echo_times,
                begin_ns=began,idle_ns=idle,end_ns=end,tail_ns=end-max(idle.values()),bytes=offsets)

def analyze(raw, folder=None, extra=None, controlled=False, source=None):
    rows, notes = [], []
    try:
        if controlled:
            if extra and not raw.get('A') and not raw.get('U'):
                raise Incomplete('双录主段为空，请核对 control.log 的停止阶段与 pre 原件。')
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
            fault = re.search(rb'P4V214 FAULT A r=(\d{1,10}) i=(\d{1,3}) g=(\d{1,10}) '
                              rb'rc=(-?\d{1,10}) cause=(-?\d{1,10}) broken=(-?\d{1,10}) !', buf)
            if fault:
                notes.append('ATS 首次 FAULT，run=%s，项号=%s，g=%s，rc=%s，cause=%s，broken=%s。' %
                             tuple(v.decode() for v in fault.groups()))
            failure = FATAL.search(buf)
            if failure:
                notes.append(f'{side} 首个异常标记位于去除终端控制码后的字节 {failure.start()}。')
    if folder is not None:
        path = Path(folder)
        with (path/'cases.csv').open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ['id'])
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
    parser = argparse.ArgumentParser(description='离线核对 L30 双端原始日志')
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
