"""Local file evidence only. No fabricated receipt, no second install."""
import hashlib,json,re,stat
from pathlib import Path
from analyze import ANSI,OLD,FATAL,FILES,records,identity,prior_status

LOCATION='Port_#0013.Hub_#0001'
IDLE=b'L30 active=0 run=0 case=0 pass=0 rc=0 fatal=0'
LOCK='L30.recover'
def require(ok,label):
    if not ok:raise RuntimeError('recovery '+label)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def snapshot(root,out,trace,reserved=False):
    logs=out/'logs'
    first=logs/'L30_01'
    history=root/'.local/bench-capture'
    require(trace==max(history.glob('FLASH_*')) and re.fullmatch(r'FLASH_\d+_\d+_\d+',trace.name),'receipt superseded')
    require(re.fullmatch(r'[1-9]\d{17,19}\n',(logs/'L30.install').read_text()) and
            (logs/'L30.receipt').read_text()==trace.name,'install record')
    require(not (first/'start.reserved').exists(),'already reserved')
    require(not list(first.glob('*.fw')) and 'INCOMPLETE' in (first/'RESULT.md').read_text('utf8').splitlines()[0],'not interrupted')
    ctl=(first/'control.log').read_text('utf8').splitlines()
    events=[row.split(' ',1)[1] for row in ctl]
    stamps=[int(row.split(' ',1)[0]) for row in ctl]
    require(stamps==sorted(stamps) and stamps[0]>0,'timestamps')
    pre=['receipts '+trace.name,'COM4 + COM6 recording, COM6 receive only','CGMM exact UMA503-V7']
    if events[3]=='ATS storage safe eject requested':pre.append(events[3])
    pre+=['prior ATS status idle, run=0, pass=0','one ordinary V7 reset, fresh evidence starts']
    require(events[:len(pre)]==pre,'start or history')
    phases=events[len(pre):-1]
    drop='V7 USB disconnected in reset, one ordinary ATS reboot'
    require(events[-1]=='STOP TimeoutError dual ready timeout' and phases.count(drop)==1 and
            all(e in (drop,'V7 enum normal','V7 enum absent','V7 enum same-port ROM') for e in phases)
            and phases.index(drop) in (1,2) and phases[phases.index(drop)-1] in
            ('V7 enum absent','V7 enum same-port ROM') and
            (phases.index(drop)==1 or phases[0]=='V7 enum normal') and
            stamps[events.index(drop)]-stamps[len(pre)-1]<=25000000000 and
            stamps[-1]-stamps[len(pre)-1]>=180000000000,'only interrupted USB stabilization')
    for side in 'AU':
        for name in ['pre_'+side+'.log',FILES[side]]:
            buf=ANSI.sub(b'',(first/name).read_bytes())
            require(not OLD.search(buf) and not FATAL.search(buf) and
                    not re.search(rb'p4echobench\s+(?:all|stop)|SPI11 DMA open',buf),'prior activity')
            if name=='pre_A.log':prior_status(buf)
            elif name!='pre_U.log':require(b'p4echobench' not in buf and b'L30 active=' not in buf,'fresh command')
            tags=list(records(buf,side))
            labels=[tag for tag,_,_ in tags]
            allowed=['BOOT','READY'] if side=='A' else ['BOOT','RESOURCE','READY']
            if name.startswith('pre_'):
                require(not labels or (side=='A' and labels==['READY']),'prior activity')
            else:require(labels==allowed[:len(labels)],'old activity')
            for tag,fields,_ in tags:
                if tag!='RESOURCE':require(' '.join(fields)==identity(side),'old identity')
    expected={'L30.install','L30.receipt','L30_01'}
    if (logs/'L30.seal').exists():expected.add('L30.seal')
    if reserved:
        expected.update((LOCK,'L30_02'))
        dest=logs/'L30_02'
        require((logs/LOCK).read_text()==sha(logs/'L30.seal') and dest.resolve()==dest,'bad reservation')
        require(all(f.is_file() and f.name in set(FILES.values())|{'timing.csv','pre_A.log','pre_U.log','control.log'}
                    for f in dest.iterdir()),'unexpected files')
        if (dest/'control.log').exists():
            require(not re.search(rb'STOP|all reserved|COM4 sent (?:all|stop)',(dest/'control.log').read_bytes()),'new activity')
    require({p.name for p in logs.glob('L30*')}==expected,'additional attempt')
    files=[logs/'L30.install',logs/'L30.receipt']
    for folder in (trace,first):
        require(folder.resolve()==folder,'redirected evidence')
        for item in folder.rglob('*'):
            require(item.resolve()==item,'redirected file')
            if item.is_file():files.append(item)
    return {f.relative_to(root).as_posix():sha(f) for f in files}

def seal(root,out,trace):
    data=snapshot(root,out,trace)
    with (out/'logs/L30.seal').open('x',encoding='utf8') as f:json.dump(data,f,sort_keys=True)

def verify(root,out,reserved=False):
    logs=out/'logs'
    trace=root/'.local/bench-capture'/(logs/'L30.receipt').read_text()
    expected=json.loads((logs/'L30.seal').read_text('utf8'))
    require(snapshot(root,out,trace,reserved)==expected,'originals changed')
    return trace

def reserve(out):
    logs=out/'logs'
    with (logs/LOCK).open('x') as f:f.write(sha(logs/'L30.seal'))
    dest=logs/'L30_02'
    dest.mkdir()
    return dest

def readback(trace, version, rom):
    data = (trace/'ATS3085E/COM4.log').read_bytes()
    banner = re.search(rb'\bVer[0-9.]+-adfu\b', data, re.I)
    require(banner, 'ADFU')
    body, end, boot = data[banner.end():].partition(b'finshed:a=1')
    require(end and re.search(rb'Version Name:\s*'+re.escape(version.encode())+rb'\s', boot), 'ATS version')
    crcs = re.findall(rb'off-0x(\w+), size=0x(\w+), source data crc (\w+)\s+calculate crc (\w+)', body)
    offsets = {0x1000, 0x4000, 0x24000, 0x1db000, 0x1eb000, 0x200000, 0x400000, 0xa40000}
    require(len(crcs) == 8 and {int(c[0], 16) for c in crcs} == offsets and
            all(src.lower() == dst.lower() and int(n, 16) > 0 for _, n, src, dst in crcs), 'ATS CRC')
    ops = re.findall(rb'(erase|write) start (\w+), size (\w+)', body)
    require({op for op, _, _ in ops} == {b'erase', b'write'} and
            all(int(a, 16)+int(n, 16) <= 0xbe0000 for _, a, n in ops), 'ATS boundary')
    log = (trace/'UMA503/adownload.log').read_bytes()
    writes = re.findall(rb'<COM\d+> processing command \[(?:flash |erase|fuse)[^\]]*\]', log)
    statuses = re.findall(rb'"status"\s*:\s*"([^"]+)"', log)
    require(writes == [(b'<'+rom.encode()+b'> processing command [flash app app.bin]')] and
            (b'<'+rom.encode()+b'> (flasher) program "app" done.') in log and (b'<'+rom.encode()+b'> all finished. total time:') in log
            and statuses[:2] == [b'ONLINE', b'CONNECTING'] and statuses[-2:] == [b'SUCCEEDED', b'OFFLINE']
            and set(statuses[2:-2]) == {b'RUNNING'}, 'APP_ONLY')


# This interrupted preparation predates the ordinary reset. It cannot satisfy
# the timeout seal above. Its sole authorization is a separate immutable index.
TRACE='FLASH_20261228_021415_275248'
CHECK='FLASH_20261228_021407_910657'
INDEX='a7d35a931ce73328924480ed19193c79990fb74cc042c716c4d72db1759e5b37'
SEGMENT='L30_03'
NEXT_LOCK='L30_03.recover'
BOTH='590ae7ec3fb66e620803c70ae1767548019c7b780dcca8dffd13135217a86dbd'
SOURCE='L30_03 recovery L30_01+02 '+BOTH


def plain(path):
    require(not (getattr(path.lstat(),'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and path.resolve(strict=True)==path,'redirected original')


def original_index(root,out,both=False):
    history=root/'.local/bench-capture'
    logs=out/'logs'
    rows=[]
    def add(p,name):
        plain(p)
        if p.is_dir():
            rows.append('DIR  '+name+'/')
            for child in p.iterdir():add(child,name+'/'+child.name)
        else:
            require(p.is_file(),'unexpected original type')
            rows.append(sha(p)+'  '+name)
    plain(history)
    plain(logs)
    sessions=[p for p in history.iterdir() if p.name.lower().startswith('flash_')]
    require(len(sessions)==24 and sorted(p.name for p in sessions)[-2:]==[CHECK,TRACE],
            'changed FLASH history')
    for path in sessions:add(path,'.local/bench-capture/'+path.name)
    for name in ('L30.install','L30.receipt','L30_01'):add(logs/name,'logs/'+name)
    if both:
        for name in (LOCK,'L30_02'):add(logs/name,'logs/'+name)
    return ('\n'.join(sorted(rows))+'\n').encode()


def prior_interruption(first):
    events=[row.split(' ',1)[1] for row in (first/'control.log').read_text('utf8').splitlines()]
    second=first.name=='L30_02'
    expected=['receipts '+TRACE]
    if second:expected.append('L30_02 recovery L30_01 '+INDEX)
    expected+=['COM4 + COM6 recording, COM6 receive only','CGMM exact UMA503-V7']
    if not second:expected.append('ATS storage safe eject requested')
    require(events==expected+['STOP Incomplete'],'not the pre-reset interruption')
    for name in ('segments.sha256','SHA256SUMS.txt'):
        for line in (first/name).read_text('utf8').splitlines():
            h,n=line.split('  ',1)
            require(sha(first/n)==h,'old segment inventory')
    require(not (first/'start.reserved').exists() and
            (first/'RESULT.md').read_text('utf8').splitlines()[0].endswith(' INCOMPLETE') and
            (first/'timing.csv').read_text('utf8')=='time_ns,side,offset,size\n','previous activity')
    for side in 'AU':
        data=(first/('pre_'+side+'.log')).read_bytes()
        require(data and not (first/FILES[side]).read_bytes() and
                not re.search(rb'SPI11 DMA open|SPI BOOT SYNC PASS|dbg reboot|p4echobench\s+(?:all|stop)',
                              ANSI.sub(b'',data)),'previous command')
        tags=[(tag,' '.join(fields)) for tag,fields,_ in records(data,side)]
        require(tags==([('READY',identity('A'))] if side=='A' and not second else []),'original identity')
        if side=='A':prior_status(data)
        else:require(b'p4echobench' not in data and b'L30 active=' not in data,'unexpected command')


def verify_interruption(root,out,reserved=False):
    logs=out/'logs'
    index=(out/'evidence/L30_01.index').read_bytes()
    require(hashlib.sha256(index).hexdigest()==INDEX,'changed original index')
    require((logs/'L30.receipt').read_text()==TRACE,'original receipt')
    both=(out/'evidence/L30_01_02.index').read_bytes()
    prior=b''.join(row for row in both.splitlines(True)
                   if b'  logs/L30_02/' not in row and not row.endswith(b'  logs/L30.recover\n'))
    require(prior==index and hashlib.sha256(both).hexdigest()==BOTH and original_index(root,out,True)==both,
            'changed prior attempts or history')
    require((logs/LOCK).read_bytes()==(TRACE+' '+INDEX+'\n').encode(),'prior recovery lock')
    prior_interruption(logs/'L30_01')
    prior_interruption(logs/'L30_02')
    names={'L30.install','L30.receipt','L30_01',LOCK,'L30_02'}
    if reserved:
        names.update((NEXT_LOCK,SEGMENT))
        dest=logs/SEGMENT
        plain(logs/NEXT_LOCK)
        plain(dest)
        require((logs/NEXT_LOCK).read_bytes()==(TRACE+' '+BOTH+'\n').encode(),'recovery lock')
        allowed=set(FILES.values())|{'timing.csv','control.log','pre_A.log','pre_U.log'}
        for p in dest.iterdir():
            plain(p)
            require(p.name in allowed and p.is_file(),'new activity or reservation')
        if (dest/'control.log').exists():
            data=(dest/'control.log').read_text('utf8')
            require(not re.search(r'STOP|all reserved|COM4 sent (?:all|stop)',data)
                    and data.count('receipts '+TRACE)==1 and
                    data.count(SOURCE)==1,'changed control')
    require({p.name for p in logs.iterdir() if p.name.lower().startswith('l30')}==names,
            'unknown or reserved segment')
    return root/'.local/bench-capture'/TRACE


def reserve_interruption(out):
    logs=out/'logs'
    with (logs/NEXT_LOCK).open('xb') as f:f.write((TRACE+' '+BOTH+'\n').encode())
    dest=logs/SEGMENT
    dest.mkdir()
    return dest
