"""Two-port, one-shot L30 runner. COM6 is receive-only."""
import contextlib,hashlib,re,time,zipfile
from analyze import LABEL,FILES,identity,analyze,ANSI,OLD,FATAL,clean_record

# Only fixed local diagnostics may be copied into a return archive.
SAFE_ERRORS = {
    'changed V7 USB', 'no confirmed disconnect', 'final USB changed', 'V7 lost after stabilization',
    'eject not confirmed', 'fresh status timeout', 'USB changed', 'missing idle status',
    'unexpected prior activity', 'wrong V7 normal identity or location', 'wrong V7 ROM location or count',
    'ambiguous V7 USB', 'prior identity', 'ambiguous status', 'ambiguous fresh status',
    'V7 markers', 'adapter channel', 'reset identity', 'location changed', 'final location',
    'unsolicited status', 'fresh V7 model', 'storage returned before start', 'V7 model',
}

def safe_to_pack(raw):
    forbidden=rb'private[ _-]?key|dhkey:|authorization:|\b(?:IMEI|IMSI|ICCID)\b|-----BEGIN [^\r\n]*KEY'
    return not any(re.search(forbidden,buf,re.I) for buf in raw.values())

def openport(name,rate):
    import serial
    sp=serial.Serial(None,rate,bytesize=8,parity='N',stopbits=1,timeout=0,write_timeout=1,
                     xonxoff=False,rtscts=False,dsrdtr=False)
    sp.dtr=sp.rts=False
    sp.port=name
    sp.open()
    return sp

def readkey():
    import msvcrt
    return msvcrt.getwch().lower() if msvcrt.kbhit() else ''

def capture(folder,ports,opener=openport,now=time.monotonic,sleep=time.sleep,key=readkey,gate=None):
    if gate is None:raise ValueError("controlled capture only")
    raw={s:bytearray() for s in 'AU'}
    active=complete=False;stopping=tail=None;reason=None
    with contextlib.ExitStack() as stack:
        logs={s:stack.enter_context((folder/n).open('xb',buffering=0)) for s,n in FILES.items()}
        timing=stack.enter_context((folder/'timing.csv').open('x',buffering=1))
        timing.write('time_ns,side,offset,size\n')
        try:
            if ports['A'][0].upper()==ports['U'][0].upper():raise ValueError('串口重复')
            handles={s:stack.enter_context(opener(*ports[s])) for s in 'AU'}
            if gate:
                gate.prepare(handles)
            else:
                print('正在记录，请同时冷启双板。S 查状态，Q 停止。',flush=True)
            begin=now()
            resource=False;ready=set();boot=set();end=set();idle=set();began=set()
            buffers={s:b'' for s in 'AU'}
            def send(line):
                if gate:
                    return gate.send(handles['A'],line)
                if handles['A'].write(line)!=len(line):raise IOError('COM4 短写')
            while True:
                for s,p in handles.items():
                    chunk=p.read(max(1,min(65536,p.in_waiting)))
                    if not chunk:continue
                    logs[s].write(chunk)
                    timing.write('%d,%s,%d,%d\n'%((int(now()*1e9)),s,len(raw[s]),len(chunk)))
                    raw[s].extend(chunk)
                    buffers[s]+=chunk
                    stream=ANSI.sub(b'',buffers[s])
                    if OLD.search(stream) or FATAL.search(stream):
                        raise ValueError('旧版或异常启动')
                    while b'!' in buffers[s]:
                        rec,buffers[s]=buffers[s].split(b'!',1)
                        rec=ANSI.sub(b'',rec)
                        if b'P4V214' not in rec:continue
                        rec=rec[rec.index(b'P4V214'):]
                        if len(rec)>=512 or rec.count(b'P4V214')!=1:raise ValueError('串口记录截断或交错')
                        prefix,tag,src,*fields=clean_record(rec).split()
                        if prefix!='P4V214' or src!=s:raise ValueError('来源不明')
                        if tag in ('BOOT','READY'):
                            if active or ' '.join(fields)!=identity(s):raise ValueError('错包或重启')
                            if tag=='BOOT':
                                if s in boot:raise ValueError('重复引导')
                                boot.add(s)
                            else:
                                if s not in boot or s in ready or (s=='U' and not resource):raise ValueError('READY 顺序错误')
                                ready.add(s)
                        elif tag=='FAULT':raise ValueError('固件故障')
                        elif tag=='RESOURCE':
                            match=re.fullmatch(r'heap=([1-9]\d{0,9}) low=([1-9]\d{0,9}) rx=30 tx=29 tasks=1',' '.join(fields))
                            if s!='U' or resource or s not in boot or s in ready or not match or not int(match[2])<=int(match[1])<=0xffffffff:
                                raise ValueError('UMA DMA 或堆标识不符')
                            resource=True
                        elif not active:raise ValueError('启动前已有作业')
                        elif tag=='BEGIN':
                            if s in began:raise ValueError('重复作业')
                            began.add(s)
                        elif tag=='END':
                            if s not in began or s in end:raise ValueError('END 顺序错误')
                            end.add(s)
                        elif tag=='IDLE':
                            if s not in end or s in idle:raise ValueError('IDLE 顺序错误')
                            idle.add(s)
                        if tag in ('READY','BEGIN','END','IDLE') or (s=='A' and tag in ('CASE','TICK')):
                            progress=[f for f in fields if re.fullmatch(r'(?:i|ms|tx|rx|pass|rc|fatal|stop)=-?\d{1,10}',f)]
                            print(s,tag,*progress,flush=True)
                    if len(buffers[s])>8192:
                        if b'P4V214' in ANSI.sub(b'',buffers[s]):raise ValueError('串口记录过长')
                        buffers[s]=buffers[s][-2048:]
                if active and not stopping and not complete and now()>=gate.scan:
                    gate.scan=now()+1
                    if gate.usb_state()!='normal':raise RuntimeError('V7 lost after stabilization')
                if not active and gate:
                    gate.poll(boot,ready)
                if not active and len(ready)==2 and (not gate or gate.allow(handles,raw)):
                    if any(b'P4V' in ANSI.sub(b'',buf) for buf in buffers.values()):
                        raise ValueError('启动前出现未完成的协议记录')
                    if not safe_to_pack(raw):raise ValueError('启动日志含敏感标记')
                    send(b'app p4echobench all\r');active=True;begin=now()
                if idle and tail is None:tail=now()
                if tail is not None:
                    if len(end)==len(idle)==2:
                        if not complete:
                            tail=now()
                            complete=True
                        if now()-tail>=10:
                            timing.write('%d,END,0,0\n'%int(now()*1e9))
                            if gate:gate.note('dual IDLE tail complete')
                            break
                    elif now()-tail>=15:raise TimeoutError('对侧缺失终态')
                else:
                    k=key()
                    if k=='q' and not active:raise InterruptedError('启动前停止')
                    if active and not stopping:
                        if k=='s':send(b'app p4echobench status\r')
                        if k=='q' or now()-begin>=1200:
                            send(b'app p4echobench stop\r');stopping=now();reason='主动停止或总时限'
                    if stopping is not None and now()-stopping>=5:raise TimeoutError('停止无应答')
                    if not active and now()-begin>=180:raise TimeoutError('dual ready timeout')
                    if active and len(began)<2 and now()-begin>=25:raise TimeoutError('配对超时')
                sleep(.01)
        except (Exception,KeyboardInterrupt) as e:
            reason=type(e).__name__+(' '+str(e) if type(e) is RuntimeError and str(e) in SAFE_ERRORS else '')
            if type(e) is TimeoutError and str(e)=='dual ready timeout':reason+=' dual ready timeout'
            print(reason)
            if gate:
                gate.failure(reason)
            # Keep both sides' cleanup and first-fault context, without transmitting.
            if (active or gate.sent) and not stopping and 'A' not in idle and 'A' not in end:
                try:send(b'app p4echobench stop\r')
                except Exception:pass
            if active:
                until=now()+10
                while now()<until:
                    for s,p in handles.items():
                        try:
                            chunk=p.read(max(1,min(65536,p.in_waiting)))
                            if chunk:
                                logs[s].write(chunk)
                                timing.write('%d,%s,%d,%d\n'%(int(now()*1e9),s,len(raw[s]),len(chunk)))
                                raw[s].extend(chunk)
                        except Exception:
                            continue
                    sleep(.01)
    if not safe_to_pack(raw):
        (folder/'RESULT.md').write_text('INCOMPLETE 原始日志含敏感标记，仅限本机排查，禁止回传。',encoding='utf8')
        print('敏感标记，已禁止生成回传包。',folder)
        return 'INCOMPLETE'
    try:verdict,_=analyze(raw,folder,reason,controlled=bool(gate))
    except Exception:
        verdict='INCOMPLETE'
        (folder/'RESULT.md').write_text(verdict+' 离线解析异常',encoding='utf8')
    names=[*FILES.values(),'timing.csv','RESULT.md']
    if gate:
        names += [n for n in ('control.log','start.reserved') if (folder/n).is_file()]
        # Pre-reset streams stay local and are never added to the return archive.
        with (folder/'segments.sha256').open('x') as checks:
            for n in ('pre_A.log','pre_U.log'):
                if (folder/n).is_file():
                    print(hashlib.sha256((folder/n).read_bytes()).hexdigest()+'  '+n,file=checks)
        names.append('segments.sha256')
    if (folder/'cases.csv').is_file():names.append('cases.csv')
    (folder/'SHA256SUMS.txt').write_text(''.join(hashlib.sha256((folder/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in names))
    dest=folder/(LABEL+'_LOGS.zip')
    with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED) as z:
        for n in names+['SHA256SUMS.txt']:z.write(folder/n,n)
    print(verdict,dest,flush=True)
    return verdict

if __name__=='__main__':
    from bench import main
    raise SystemExit(main())
