"""Independent offline checks for a completed P4_V2_0 V2.0.19 local series."""
import argparse
import json
from pathlib import Path
import re


def check(ok, message):
    if not ok:
        raise ValueError(message)


def resources(path):
    data = path.read_text(encoding='ascii')
    stack, = re.findall(r'shell_uart \(real size 4096\):\s+unused (\d+)',data)
    heaps = re.findall(r'(\d+) free bytes, (\d+) allocated bytes, overhead = (\d+) bytes',data)
    check(len(heaps)==4 and 0<int(stack)<4096, 'incomplete resources')
    return int(stack),heaps


def review(path):
    results = []
    stack,heaps = resources(path/'pre.txt')
    seen = set()
    for i,(case,n,crc) in enumerate([('1',4800,'b1f7b82c'),('2',9600,'f9b60936'),
                                     ('16',76800,'67746a87'),('full',3393986,'4d12f801')]):
        p = path/case
        check((p/'once.lock').read_text().strip()==f'{path.name} memory {case} {n} {crc}',case)
        lines = [line.split('\t') for line in (p/'events.tsv').read_text(encoding='ascii').splitlines()]
        def event(port, pattern):
            row, = [(int(ns),m) for ns,source,msg in lines if int(source)==port
                    for m in [re.fullmatch(pattern,msg)] if m]
            return row
        start,begin = event(4,'V219R BEGIN run=(219[a-f0-9]{5}) mode='+case)
        run = begin[1]
        check(run not in seen and int(run,16)%4==i, 'stale or incorrect mode')
        seen.add(run)
        k = (n+4799)//4800
        event(6,f'V219R UMA run={run} bytes={n} crc={crc} PASS')
        _,cpu = event(4,r'V219 CPU before=(70000000|93333333) enter=186666666 exit=186666666 after=(70000000|93333333) rc=0')
        if cpu[1]!=cpu[2]:
            check((p/'frequency-change.txt').read_text().strip()==cpu[0],'missing frequency transition')
        _,timing = event(4,rf'V219 READY grants={5*k+5} sum=(\d+) peak=(\d+) pre=\d+ post=\d+ spi=(\d+) blocks={14*k+10}')
        _,host = event(4,rf'V219R ATS run={run} seq={k+2} bytes={n} crc={crc} ms=(\d+) rc=0 end=0')
        end,_ = event(4,f'V219R END run={run} rc=0 PASS')
        ms = int(host[1])
        check(ms>0 and start<end and all(not re.search('RECOVERY|suspended|FAIL|rc=-',s) for _,_,s in lines),
              'invalid timing or fault')
        check((p/'verified.pass').read_text().strip()==f'{run} bytes={n} crc={crc} ms={ms} Mbps={n*.008/ms:.4f}',
              'bad receipt')
        free,after = resources(p/'post.txt')
        check(heaps==after, 'heap changed')
        stack = min(stack,free)
        results.append(dict(case=case,bytes=n,crc32=crc,blocks=14*k+10,grants=5*k+5,
                            ready_us=int(timing[1]),peak_us=int(timing[2]),spi_us=int(timing[3]),
                            before_hz=int(cpu[1]),after_hz=int(cpu[2]),
                            device_ms=ms,uart_ms=round((end-start)/1e6,3),Mbps=round(n*.008/ms,4)))
    check((path/'verified.pass').read_text().strip()==(path/'installed.pass').read_text().strip()+' memory 4/4',
          'incomplete final verification')
    return dict(scope='memory_only',minimum_free_stack=stack,results=results)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    report = json.dumps(review(args.folder),indent=2)
    if args.output:
        with args.output.open('x',encoding='ascii') as f:
            print(report,file=f)
    print(report)
