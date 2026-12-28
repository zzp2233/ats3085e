"""L25 offline-only tests. No serial devices, no DNS, no non-loopback sockets."""
import io,contextlib,binascii,hashlib,struct,zlib,tempfile,threading,socket,zipfile,sys
from pathlib import Path
from receiver import serve,REMOTE,M,N,header,generation,data,SHA,exact,PAIR
from analyze import analyze,identity,goals,FILES,LABEL
from capture import capture,safe_to_pack
run=39
def serial_sample():
    raw={s:'' for s in 'AU'}
    def emit(s,tag,i=0,**kw):
        fields=dict(r=run,i=i)
        if i:fields['g']=generation(run,i)
        fields.update(kw)
        raw[s]+='P4V209 '+tag+' '+s+' '+' '.join('%s=%s'%x for x in fields.items())+' !\r\n'
    for s in 'AU':
        for k in ('BOOT','READY'):raw[s]+='[12:20] P4V209 '+k+' '+s+' '+identity(s)+' !\r\n'
        if s=='U':raw[s]+='P4V209 RESOURCE U heap=400000 !\r\n'
        emit(s,'BEGIN',count=M['local'],remote=0,generation=77)
    for c in M['cases'][:M['local']]:
        i=c['id'];name=c['name'];up=c['up'];down=c['down'];fault=c['fault']
        tls=c['kind'] in ('TLS','FALL')
        crc=zlib.crc32(data(up,0 if up==N else 17*i));dcrc=zlib.crc32(data(down,93+29*i))
        for s in 'AU':
            emit(s,'CASE',i,name=name,win=c['win'] or 2,hz=187000000)
            emit(s,'FLOW',i,take=up,sent=up,recv=up,down=down,crc=crc,hit=int(fault!='NONE'),stalls=4,reverse=7,upmax=4800,downmax=4096)
            emit(s,'MEM',i,worker=512,shell=64,cs=300,ps=512,ss=1000,fd=0)
        emit('A','ACCOUNT',i,downcrc=dcrc)
        emit('A','PRODUCE',i,writes=0)
        emit('A','LEASE',i,park=int(tls),restore=int(tls),rx=8,tx=4,err=0)
        emit('U','LEVEL',i,upmax=4800,downmax=4096)
        emit('U','PACE',i,pause=301)
        for tag in ('DIAL','CHECK','SEND','DRAIN','HEAP'):emit('U',tag,i)
        emit('A','STAT',i,low=187000000,high=187000000,reject=int(tls),zero=1)
        emit('A','TLS',i,mask=48 if tls else 0,plain=N,cipher=3418027,aes=4144,bulk=3314,records=829,grant=2,free=2)
        emit('A','SPI',i,mask=12,batch=(up+4799)//4800)
        emit('A','TIME',i,proof=6000000)
        emit('A','WAIT',i,zero=2)
        emit('U','NET',i,first=0xffffffff,last=700,reply=800)
        emit('U','PEER',i,first=5,last=799,pause=301)
        emit('U','STAT',i,eof=1,downcrc=dcrc,remoteTicks=0)
        emit('U','SOCK',i,half=1)
        emit('U','BLOCK',i,ticks=4)
        emit('U','IO',i,rx=down,tx=up,**{'in':up,'out':down})
        for s in 'AU':emit(s,'RESULT',i,state=int(c['kind']=='FALL'),rc=c['expected'])
    for s in 'AU':
        emit(s,'END',state=0,skip=1,miss=0,count=M['local'],**{'pass':M['local']-1})
        emit(s,'IDLE',fatal=0)
    return {s:v.encode() for s,v in raw.items()}

def logs():
    raw=serial_sample()
    assert safe_to_pack(raw) and not safe_to_pack(dict(A=b'PRIVATE KEY: test',U=b''))
    assert not safe_to_pack(dict(A=b'',U=b'IMSI: hidden'))
    v,lines=analyze(raw)
    assert v=='PASS',lines[:24]
    a,u=raw.values()
    for changed in [a[:-45],a+a,a.replace(b'pair=',b'pair=0',1),a.replace(b'r=39',b'r=123',1),
                    a.replace(b'RESULT',b'LOST',1),a.replace(b'sent=37',b'sent=38',1),
                    a.replace(b'restore=1',b'restore=0'),a.replace(b'rx=8',b'rx=4'),a.replace(b'rc=-22',b'rc=0'),a.replace(b'hit=1',b'hit=0',1),b'',a.replace(b'CASE',b'CASE ! P4V209 CASE',1)]:
        assert changed!=a and analyze(dict(A=changed,U=u))[0]!='PASS'
    assert analyze(dict(A=a,U=b''))[0]=='INCOMPLETE'
    assert analyze(dict(A=a.replace(b'proof=',b'pro\r\nof='),U=u))[0]=='PASS'
    assert goals(9050629)==[1,0] and goals(9050630)==[0,0] and goals(5430377)==[1,1] and goals(5430378)==[1,0]
    print('Synthetic parser tests OK: clean/split/truncated/wrong image/run/restart/missing/duplicate/offset/error/injection/one-sided/3 and 5 Mbps')
    for scenario in ['ok','timeout','wrong','busy','stop','disconnect']:
        writes={'A':[],'U':[]}
        tick=[1]
        class Port:
            def __init__(self,s,rate):
                if s=='U' and scenario=='busy':raise OSError()
                self.s=s
                ready,body=raw[s].split(b'P4V209 BEGIN')
                if scenario=='wrong':ready=ready.replace(b'pair=',b'pair=0')
                self.buf=b'' if scenario=='timeout' else ready
                self.body=b'P4V209 BEGIN'+body
            def __enter__(self):return self
            def __exit__(self,*args):pass
            @property
            def in_waiting(self):return min(177,len(self.buf))
            def read(self,n):
                if writes['A'] and scenario=='disconnect':raise OSError()
                if writes['A'] and self.body and scenario=='ok':
                    self.buf+=self.body;self.body=b''
                d=self.buf[:n];self.buf=self.buf[n:];return d
            def write(self,d):writes[self.s].append(d);return len(d)
        cmd=b'app p4tcpbench all\r'
        with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
            d=Path(tmp);(d/'unrelated').write_text('exclude')
            status=capture(d,{'A':('A',1),'U':('U',2)},cmd,Port,lambda:tick[0],
                           lambda n:tick.__setitem__(0,tick[0]+(.2 if scenario=='ok' else 1)),
                           lambda:'q' if scenario=='stop' and writes['A'] else '')
            assert not writes['U']
            assert writes['A']==([cmd,b'app p4tcpbench stop\r'] if scenario=='stop' else [cmd] if scenario in ('ok','disconnect') else []),(scenario,writes)
            assert (status=='PASS')==(scenario=='ok'),(scenario,status)
            with zipfile.ZipFile(d/(LABEL+'_LOGS.zip')) as z:
                assert 'unrelated' not in z.namelist() and not z.testzip()
                for s in 'AU':
                    assert z.read(FILES[s])==(d/FILES[s]).read_bytes()
                    if scenario=='ok':assert z.read(FILES[s])==raw[s]
    print('Simulated dual COM OK: exactly one all, zero U writes, quit, occupied, timeout, mismatch, disconnect, byte-preserving ZIP')

def network():
    from compare import join
    records=[]
    rows=[dict(A_CASE_r=run)]*M['local']
    assert hashlib.sha256(data(N)).hexdigest()==SHA
    for c in REMOTE:
        reports=[]
        with socket.socket() as listener,socket.socket() as client:
            listener.bind(('127.0.0.1',0));listener.listen(1);listener.settimeout(8)
            def sink():
                with listener.accept()[0] as s:reports.append(serve(s,c,run))
            t=threading.Thread(target=sink,daemon=True);t.start()
            client.settimeout(12);client.connect(listener.getsockname())
            g=generation(run,c['id'])
            h=header(c,g)
            body=data(c['up'],0 if c['up']==N else 17*c['id'])
            client.sendall(h[:3]);client.sendall(h[3:]+body[:11]);client.sendall(body[11:])
            client.shutdown(socket.SHUT_WR)
            assert exact(client,c['down'])==data(c['down'],93+29*c['id'])
            ack=exact(client,12 if len(h)==12 else 24)
            assert ack[:12]==struct.pack('<III',0x413450,g,len(body))
            if len(ack)>12:assert struct.unpack_from('<III',ack,12)[::2]==(zlib.crc32(body),PAIR)
            assert not client.recv(1);t.join(2)
            r,=reports
            records.append(r)
            rows.append(dict(name=c['name'],U_IO_tx=c['up'],U_FLOW_recv=c['up'],
                             A_FLOW_crc=zlib.crc32(body),A_RESULT_state=0,
                             U_NET_reply=1200,U_NET_first=0xffffffff,send_us=5000000,
                             U_BLOCK_ticks=10,proof_us=6200000))
            if c['rate']:assert r['Mbps']<=6.01 and r['wait_ns']>0
            if c['fault']=='PAUSE':assert r['pause_ns']>=1999000000
            print('PC loopback only',c['name'],r['bytes'],r['down'],r['sha256'],r['first_to_full_ns'],flush=True)
    assert join(rows,records)[1]['blocked_us']==50000
    records[1]['gen'] ^= 1
    try:join(rows,records)
    except ValueError:pass
    else:raise AssertionError('wrong generation')
    print('Receiver receipts joined with synthetic serial counters. Wrong generation refused.')

def model():
    class Window:
        def __init__(self,gen):
            self.g=gen;self.owned=b'';self.sent=0;self.last=None
        def put(self,g,off,p,crc):
            if g!=self.g or zlib.crc32(p)!=crc:return -1
            if (off,p)==self.last:return len(self.owned)
            if off!=len(self.owned) or len(self.owned)-self.sent+len(p)>4800:return -2
            self.last=(off,p);self.owned+=p;return len(self.owned)
    w=Window(1)
    p=data(4800);h=zlib.crc32(p)
    assert w.put(1,0,p,h)==w.put(1,0,p,h)==4800
    assert w.put(1,0,p[:-1],zlib.crc32(p[:-1]))<0 and w.put(1,4800,p,h)<0
    w.sent=13
    assert w.put(1,4800,p,h)<0
    w.sent=4800
    assert w.put(1,4801,p,h)<0 and w.put(1,4800,p,h^1)<0 and w.put(1,4800,p,h)==9600
    w=Window(2)
    assert w.put(1,0,p,h)<0 and w.put(2,0,p,h)==4800
    assert (3-0xfffffffe)&0xffffffff==5
    print('Model OK: credit, ACK replay, conflict, CRC, reorder, partial write, cancel/reopen, stale generation and tick wrap')
if __name__=='__main__':
    if not __debug__:raise SystemExit('run without -O')
    logs();model();network()
