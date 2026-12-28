"""L25 single-suite sink. IPv4 loopback by default. No outbound connections."""
import argparse, hashlib, ipaddress, json, socket, struct, time, zlib
from pathlib import Path
M=json.loads(Path(__file__).with_name('manifest.json').read_text())
REMOTE=M['cases'][M['local']:]
PAIR=int(M['pair'],16)
N=3393986
SHA='51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869'
clock=time.perf_counter_ns
def data(size,seed=0):
    group=(bytes((v+seed)&255 for v in range(256))*188)[:48000]
    return (group*(size//48000+1))[:size]

def exact(sock,n):
    buf=bytearray()
    while len(buf)<n:
        part=sock.recv(n-len(buf))
        if not part:raise EOFError('truncated')
        buf.extend(part)
    return bytes(buf)

def generation(run,i):
    return ((run^(0x9e3779b9*i))&0xffffffff)|0x80000000

def header(c,g):
    if c['name'] in ('wanDirect','wanForward'):
        return struct.pack('<3I',0x543450,g,N)
    return struct.pack('<8I',0x393250,g,c['up'],c['down'],c['id'],PAIR,c['rate'],13 if c['fault']=='PAUSE' else 0)

def serve(sock,c,run=None):
    sock.settimeout(12)
    start=clock()
    prefix=exact(sock,12)
    g=struct.unpack('<III',prefix)[1]
    if run is None:run=(g^(0x9e3779b9*c['id']))&0x7fffffff
    expected=header(c,generation(run,c['id']))
    if prefix+exact(sock,len(expected)-12)!=expected:raise ValueError('wrong suite/header')
    n=c['up']
    legacy=len(expected)==12
    reverse=data(c['down'],93+29*c['id'])
    if c['fault']=='PAUSE':sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)
    early=min(len(reverse),2048)
    if early:sock.sendall(reverse[:early])
    buf=bytearray(exact(sock,1))
    first=last=clock()
    rate=c['rate']*125000
    paused=wait=0
    while len(buf)<n:
        now=clock()
        if now-start>c['seconds']*10**9:raise TimeoutError()
        if c['fault']=='PAUSE' and not paused and len(buf)>=8192:
            time.sleep(2)
            paused=clock()-now
        size=min(n-len(buf),16384)
        if rate:
            due=first+(len(buf)+size-1)*10**9//rate
            if now<due:
                time.sleep((due-now)/10**9)
                wait+=clock()-now
        part=sock.recv(size)
        if not part:raise EOFError('short body')
        last=clock()
        buf.extend(part)
    if early<len(reverse):sock.sendall(reverse[early:])
    digest=hashlib.sha256(buf).hexdigest()
    if buf!=data(n,0 if n==N else 17*c['id']) or (legacy and digest!=SHA):raise ValueError('integrity')
    crc=zlib.crc32(buf)
    checked=clock()
    ack=struct.pack('<III',0x413450,g,n)
    if not legacy:ack+=struct.pack('<III',crc,(last-first)//5000000,PAIR)
    sock.sendall(ack)
    reply=clock()
    return dict(case=c['name'],id=c['id'],gen=g,run31=run,pair=M['pair'],bytes=n,down=len(reverse),
                sha256=digest,crc=crc,first_to_full_ns=last-first,check_ns=checked-last,
                ack_ns=reply-checked,wait_ns=wait,pause_ns=paused,Mbps=8000*n/max(1,last-first))

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--bind',type=ipaddress.IPv4Address,default='127.0.0.1')
    p.add_argument('--port',type=int,default=20532)
    p.add_argument('--approved-listener',action='store_true')
    p.add_argument('--out',type=Path,default=Path('L25_receiver.jsonl'))
    a=p.parse_args()
    if not 1024<=a.port<=65535 or a.bind.is_unspecified or a.bind.is_multicast or (not a.bind.is_loopback and not a.approved_listener):
        p.error('explicit approved interface and non-privileged port required')
    with socket.socket() as s,a.out.open('x') as out:
        s.bind((str(a.bind),a.port))
        s.listen(1)
        s.settimeout(1200)
        run=client=None
        for c in REMOTE:
            conn,addr=s.accept()
            with conn:
                if client and client!=addr[0]:raise ValueError('source changed')
                client=addr[0]
                r=serve(conn,c,run)
                run=r['run31']
                print(json.dumps(r),file=out,flush=True)
                print(c['name'],r['bytes'],r['Mbps'],flush=True)
                s.settimeout(95)
if __name__=='__main__':main()
