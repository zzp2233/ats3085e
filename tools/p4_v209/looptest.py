"""Run the linked V7 listener and client tasks with only PC loopback sockets.
Two CPU instances, OSA scheduler and SPI producer/consumer are host stand-ins.
No assertions about CP routing or physical bandwidth follow from this test.
"""
import sys, socket, struct, time, threading, concurrent.futures, zlib
from pathlib import Path
from wiretest import Board, R, SP, U32
from receiver import M, data, generation, N


def check(elf,case):
    local='127.0.0.1'
    i=case['id']
    up,down=case['up'],case['down']
    direct=case['kind']=='DIRECT'
    body=data(up,0 if up==N else 17*i)
    cap=48000 if direct else (case['win'] or 2)*4800
    ready=threading.Event()
    armed=threading.Event()
    endpoint=[]
    observed=bytearray()
    def task(server):
        board=Board(elf,False)
        cpu,s=board.cpu,board.s
        flow=s['flow']
        def get(k):
            return int.from_bytes(cpu.mem_read(flow+4*k,4),'little')
        def put(k,x):
            cpu.mem_write(flow+4*k,U32(x))
        if not server:assert ready.wait(4)
        buf=0x81001000
        for k,x in enumerate([s['plan']+(i-1)*40,buf,buf+cap,cap,generation(39,i),0 if server else endpoint[0],0]):
            put(k,x)
        board.var('ui',i)
        put(33,1)
        if not server:
            put(38,1)
            if not direct:
                cpu.mem_write(buf,body[:cap])
                put(23,min(cap,up))
        clock=time.perf_counter()
        sockets={}
        closed=0
        err=0
        def dispatch(name):
            def hook(c):
                nonlocal closed,err
                a,b,n=[c.reg_read(R+j) for j in range(3)]
                if name=='OsaSemaphoreAcquire':
                    if closed:
                        c.emu_stop()
                    return 0
                if name=='OsaGetTicks':return int((time.perf_counter()-clock)*200)
                if name=='OsaTaskSleep':
                    time.sleep(a*.005)
                    return 0
                if name=='socket':
                    sockets[3]=socket.socket()
                    sockets[3].settimeout(4)
                    return 3
                if name=='bind':
                    assert bytes(c.mem_read(b+2,6))==struct.pack('!HI',0,0x7f000001)
                    sockets[a].bind((local,0))
                if name=='listen':
                    sockets[a].listen(1)
                    endpoint.append(sockets[a].getsockname()[1])
                    ready.set()
                if name=='accept':
                    sockets[4],addr=sockets[a].accept()
                    assert addr[0]==local
                    sockets[4].settimeout(4)
                    c.mem_write(b+4,socket.inet_aton(local))
                    return 4
                if name=='connect':
                    assert bytes(c.mem_read(b+2,6))==struct.pack('!HI',endpoint[0],0x7f000001)
                    sockets[a].connect((local,endpoint[0]))
                    err=115
                    return -1
                if name=='um_get_soc_errno':return err
                if name=='setsockopt' and n==0x80:
                    assert case['fault']=='RST'
                    sockets[a].setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,
                                          struct.pack('HH' if sys.platform=='win32' else 'ii',1,0))
                if name=='select':return 1
                if name=='shutdown':sockets[a].shutdown(socket.SHUT_WR)
                if name=='closesocket':
                    sockets.pop(a).close()
                    closed+=1
                if name=='send':
                    sent=sockets[a].send(bytes(c.mem_read(b,min(n,2048))))
                    if not server and armed.is_set() and not direct:
                        old=get(23)
                        end=min(old+sent,up)
                        c.mem_write(buf+old%cap,body[old:end])
                        put(23,end)
                    elif not server:armed.set()
                    return sent
                if name=='recv':
                    try:part=sockets[a].recv(min(n,997))
                    except ConnectionResetError:
                        err=104
                        return -1
                    if part:c.mem_write(b,part)
                    if not server and len(observed)<down:
                        observed.extend(part)
                        put(11,len(observed))  # flow.ack after the simulated SPI read
                    return len(part)
                return 0
            return hook
        for name in ('OsaSemaphoreAcquire OsaGetTicks OsaTaskSleep socket bind listen accept connect select '
                     'shutdown ioctlsocket getsockopt setsockopt closesocket send recv um_get_soc_errno').split():
            board.hook(name,dispatch(name))
        cpu.reg_write(SP,0x810f0000)
        try:
            cpu.emu_start(s['server209' if server else 'pump209']|1,0x810ff000,timeout=20000000)
            assert not sockets and get(37 if server else 36)
            assert get(40 if server else 39)==(0 if server else case['expected']&0xffffffff), (server,closed,get(40),get(39))
            if case['expected']:
                assert not get(26)
                return
            if server:assert (get(21),get(22))==(up,down)
            else:
                assert (get(24),get(25),get(26))==(up,down,up)
                assert get(27)==zlib.crc32(body)
        finally:
            for fd in sockets.values():fd.close()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        tasks=[pool.submit(task,server) for server in (True,False)]
        for t in tasks:t.result()
    assert observed==data(0 if case['expected'] else down,93+29*i)
    print('ELF client + peer on PC',case['name'],up,down,'OK',flush=True)


if __name__=='__main__':
    for c in M['cases']:
        if c['name'] in ('probe','direct','forward','rate6','rate3','sample1','sample2','short','again',
                         'fragment','fin','rst','reopen1','reopen2','reopen3'):
            check(Path(sys.argv[1]),c)

