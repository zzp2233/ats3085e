"""Two-port, one-shot L25 runner. COM6 is receive-only."""
import argparse,contextlib,hashlib,ipaddress,re,tempfile,time,zipfile
from pathlib import Path
from analyze import LABEL,FILES,identity,analyze,M
ROOT=Path(__file__).resolve().parent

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

def command(a):
    if not a.approved_ipv4 and not a.port and not a.approve_bytes:return b'app p4tcpbench all\r'
    addr=ipaddress.IPv4Address(a.approved_ipv4)
    if (addr.is_multicast or addr.is_unspecified or addr.is_loopback or addr.is_reserved or addr.is_link_local
        or not a.port or not 1024<=a.port<=65535 or a.approve_bytes!=sum(c['up']+c['down'] for c in M['cases'][M['local']:])):
        raise ValueError('需指定获准的单播地址、端口及本次正文总字节数')
    return ('app p4tcpbench approved %08x %d\r'%(int(addr),a.port)).encode()

def capture(folder,ports,cmd,opener=openport,now=time.monotonic,sleep=time.sleep,key=readkey,prior=None,reset=None):
    raw={s:bytearray() for s in 'AU'}
    active=complete=False;stopping=tail=None;reason=None
    with contextlib.ExitStack() as stack:
        logs={s:stack.enter_context((folder/n).open('xb',buffering=0)) for s,n in FILES.items()}
        timing=stack.enter_context((folder/'timing.csv').open('x',buffering=1))
        timing.write('time_ns,side,offset,size\n')
        try:
            if ports['A'][0].upper()==ports['U'][0].upper():raise ValueError('串口重复')
            handles={s:stack.enter_context(opener(*ports[s])) for s in 'AU'}
            pending=dict(prior or {})
            if reset:reset()
            print('正在记录，等待双端就绪。' if reset else '正在记录，请同时冷启双板。S 查状态，Q 停止。',flush=True)
            begin=now()
            ready=set();boot=set();end=set();idle=set();began=set()
            buffers={s:b'' for s in 'AU'}
            def send(line):
                if handles['A'].write(line)!=len(line):raise IOError('COM4 短写')
            while True:
                for s,p in handles.items():
                    history=pending.pop(s,None)
                    chunk=history or p.read(max(1,min(65536,p.in_waiting)))
                    if not chunk:continue
                    logs[s].write(chunk)
                    timing.write('%d,%s,%d,%d\n'%((-1 if history else int(now()*1e9)),s,len(raw[s]),len(chunk)))
                    raw[s].extend(chunk)
                    buffers[s]+=chunk
                    while b'!' in buffers[s]:
                        rec,buffers[s]=buffers[s].split(b'!',1)
                        if b'P4V209 ' not in rec:continue
                        rec=rec[rec.index(b'P4V209 '):].decode('ascii','replace').replace('\r','').replace('\n','').strip()
                        if active and rec.count('P4V209 ')>1 and not any('P4V209 '+t in rec for t in ('BOOT','READY','FAULT')):
                            reason='truncated serial record'
                            rec=rec[rec.rindex('P4V209 '):]
                        _,tag,src,*fields=rec.split()
                        if src!=s or rec.count('P4V209 ')!=1:raise ValueError('来源不明')
                        if tag in ('BOOT','READY'):
                            if active or ' '.join(fields)!=identity(s):raise ValueError('错包或重启')
                            if tag=='BOOT':
                                if s in boot:raise ValueError('重复引导')
                                boot.add(s)
                            else:
                                if s not in boot or s in ready:raise ValueError('READY 顺序错误')
                                ready.add(s)
                        elif tag=='FAULT':raise ValueError('固件故障')
                        elif tag=='RESOURCE':continue
                        elif not active:raise ValueError('启动前已有作业')
                        elif tag=='BEGIN':
                            if s in began:raise ValueError('重复作业')
                            began.add(s)
                        elif tag=='END':end.add(s)
                        elif tag=='IDLE':idle.add(s)
                        if tag in ('READY','BEGIN','END','IDLE') or (s=='A' and tag in ('CASE','TICK')):print(rec,flush=True)
                    if len(buffers[s])>8192:buffers[s]=buffers[s][-2048:]
                if not active and len(ready)==2:
                    send(cmd);active=True;begin=now()
                if idle and tail is None:tail=now()
                if tail is not None:
                    if len(end)==len(idle)==2:
                        if not complete:
                            tail=now()
                            complete=True
                        if now()-tail>=10:break
                    elif now()-tail>=15:raise TimeoutError('对侧缺失终态')
                else:
                    k=key()
                    if k=='q' and not active:raise InterruptedError('启动前停止')
                    if active and not stopping:
                        if k=='s':send(b'app p4tcpbench status\r')
                        if k=='q' or now()-begin>=1200:
                            send(b'app p4tcpbench stop\r');stopping=now();reason='主动停止或总时限'
                    if stopping is not None and now()-stopping>=5:raise TimeoutError('停止无应答')
                    if not active and now()-begin>=180:raise TimeoutError('双端就绪超时')
                    if active and len(began)<2 and now()-begin>=25:raise TimeoutError('配对超时')
                sleep(.01)
        except (Exception,KeyboardInterrupt) as e:
            reason=type(e).__name__+' '+str(e)
            print(reason)
    if not safe_to_pack(raw):
        (folder/'RESULT.md').write_text('INCOMPLETE 原始日志含敏感标记，仅限本机排查，禁止回传。',encoding='utf8')
        print('敏感标记，已禁止生成回传包。',folder)
        return 'INCOMPLETE'
    try:verdict,_=analyze(raw,folder,reason)
    except Exception as e:
        verdict='INCOMPLETE'
        (folder/'RESULT.md').write_text(verdict+' '+str(e),encoding='utf8')
    names=[*FILES.values(),'timing.csv','RESULT.md']
    if (folder/'cases.csv').is_file():names.append('cases.csv')
    (folder/'SHA256SUMS.txt').write_text(''.join(hashlib.sha256((folder/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in names))
    dest=folder/(LABEL+'_LOGS.zip')
    with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED) as z:
        for n in names+['SHA256SUMS.txt']:z.write(folder/n,n)
    print(verdict,dest,flush=True)
    return verdict

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--ats',default='COM4');p.add_argument('--uma',default='COM6')
    p.add_argument('--ats-baud',type=int,default=2000000);p.add_argument('--uma-baud',type=int,default=115200)
    p.add_argument('--approved-ipv4');p.add_argument('--port',type=int);p.add_argument('--approve-bytes',type=int)
    p.add_argument('--check',action='store_true')
    a=p.parse_args()
    cmd=command(a)
    for name in (a.ats,a.uma):
        if not re.fullmatch('COM[1-9][0-9]*',name,re.I):p.error('需要 Windows COM 端口')
    path=ROOT/'SHA256SUMS.txt'
    if path.exists():
        for line in path.read_text().splitlines():
            h,n=line.split('  ',1)
            if hashlib.sha256((ROOT/n).read_bytes()).hexdigest()!=h:raise ValueError('文件校验失败 '+n)
    import serial
    print('L25',M['pair'],serial.__version__,a.ats,a.uma,'REMOTE' if a.port else 'LOCAL')
    if a.check:return
    logs=ROOT/'logs';logs.mkdir(exist_ok=True)
    d=Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d_%H%M%S_'),dir=logs))
    capture(d,dict(A=(a.ats,a.ats_baud),U=(a.uma,a.uma_baud)),cmd)
if __name__=='__main__':main()
