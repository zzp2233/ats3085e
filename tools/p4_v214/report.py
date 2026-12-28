"""Summarize retained local ARM runs. Never access a peripheral."""
import argparse, hashlib, json, re
from pathlib import Path
from collections import Counter
from elftools.elf.elffile import ELFFile

ROOT=next(p for p in Path(__file__).resolve().parents if (p/'tools/p4_v214').is_dir())
OUT=ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.14'
LOG=OUT/'logs'
def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()

def compare_builds():
    for tag in ('d3','c2','r2','a4'):
        base=ROOT/'.local/t214'/tag
        z=base/'zephyr'
        cache=(base/'CMakeCache.txt').read_text('utf8')
        cfg=(z/'.config').read_text('utf8')
        elf=z/'zephyr.elf'
        with elf.open('rb') as f:
            symbols={s.name for s in ELFFile(f).get_section_by_name('.symtab').iter_symbols()
                     if s['st_shndx']!='SHN_UNDEF'}
        assert ('P4_ECHO_BENCH:BOOL=ON' in cache)==(tag=='a4')
        assert ('P4_ATS_TLS:BOOL=ON' in cache)==(tag=='c2')
        assert ('P4_LOCAL_UPLOAD:BOOL=ON' in cache)==(tag!='a4')
        assert ('CONFIG_P4_R15_TRIM=y' in cfg)==(tag=='r2')
        assert ('CONFIG_EPD_W52_READER=y' in cfg)==(tag!='r2')
        assert 'CONFIG_SENSOR_SERVICE=y' not in cfg and 'CONFIG_SENSOR_MANAGER=y' not in cfg
        names=set()
        for symbol,targets in [('p4_spi_request','d3 c2 r2'),('p4_put','r2'),
                               ('p4_upload_run','d3 c2'),('p4_tls_request','c2 a4'),
                               ('mbedtls_ssl_handshake','c2 a4'),('p214_command','a4'),
                               ('mbedtls_ssl_handshake_server_step','a4')]:
            assert (symbol in symbols)==(tag in targets),(tag,symbol)
            if symbol in symbols:names.add(symbol)
        fn=z/'zephyr.bin'
        image=fn.read_bytes()
        print(tag,'ELF',sha(elf),'BIN',sha(fn),len(image),sorted(names))
        if tag!='a4':
            assert all(x not in image for x in (b'L30-test-root',b'echo.invalid',b'P4V214',b'p4echobench'))
        if tag not in ('d3','c2'):continue
        prior=ROOT/'.local/t213'/('d1' if tag=='d3' else 'a2')/'zephyr'
        old=(prior/'zephyr.bin').read_bytes()
        print('L29',prior,'ELF',sha(prior/'zephyr.elf'),'BIN',sha(prior/'zephyr.bin'))
        assert len(image)==len(old)
        changed={i for i,(x,y) in enumerate(zip(image,old)) if x!=y}
        print('BIN changed offsets',sorted(changed))
        for data in (old,image):
            pos=data.index(b'use default bp\0')+15
            assert re.fullmatch(rb'\d\d:\d\d:\d\d',data[pos:pos+8])
            print('time',pos,data[pos:pos+8])
            changed.difference_update(range(pos,pos+8))
        for offset in (782180,782196) if tag=='d3' else ():
            def target(data):
                ptr=int.from_bytes(data[offset:offset+4],'little')-0x10000000
                return data[ptr:ptr+2]
            assert target(old)==target(image) in (b'5\0',b'9\0')
            print('same string',offset,target(image))
            changed.difference_update(range(offset,offset+4))
        assert not changed
        print('PASS remaining bytes identical')

def results():
    for name in ('endurance','endurance_c2','archive'):
        lines=(LOG/(name+'.log')).read_text('utf8').splitlines()
        rows=[json.loads(s) for s in lines if s.startswith('{')]
        puts=[r for r in rows if 'request' in r]
        clean=[r for r in rows if 'release' in r]
        assert len(puts)==177 and rows[-1]['result']=='PASS' and len(clean)==35
        assert all(x['cleared'] and not x['active'] for x in clean)
        assert sum(x['streams'] for x in clean)==clean[-1]['release']==134
        assert all(not (r['live'] or r['cached'] or r['retained'] or r['accepted']) for r in puts if r['rc'])
        assert sum(r['submitted']==3393986 and r['accepted'] for r in puts)==3
        if name=='archive':
            for test in ('PASS 7 L28 dual ARM cases','PASS 40 ARM PUT cases','ARM HTTP PASS requests=26 responses=19'):
                assert sum(test in x for x in lines)==2
        i,=[i for i,r in enumerate(puts) if r['case']=='lost']
        assert puts[i]['submitted']==8193 and puts[i]['rc']==-1006
        assert puts[i+1]['case']=='recovery' and puts[i+1]['accepted'] and puts[i+1]['path']==1
        print(name,len(clean),'releases',rows[-1])
        print('first causes',[(x['case'],x['rc']) for x in puts if x['rc']])
    lines=(LOG/'dual.log').read_text('utf8').splitlines()
    assert lines[-1].startswith('PASS dual ARM')
    for i,path in enumerate(('ATS/zephyr.elf','UMA/app.elf')):
        assert lines[i].split()[-1]==sha(OUT/'evidence'/path)
    data={}
    for line in lines:
        if line.startswith('P4V214 '):
            _,tag,side,*fields=line.split()
            data.setdefault(side+'_'+tag,[]).append({k:int(v) for k,v in (s.split('=') for s in fields[:-1])})
    for k,keys in [('A_FLOW','take c s'),('A_PUT','sub verify'),('A_LEASE','park restore grant free'),
                   ('A_BUS','arms pages pairs bus'),('A_TIME','call head body reply dma ready'),
                   ('A_RESULT','ms'),('U_FLOW','take down')]:
        assert len(data[k])==32
        print(k,'simulation totals',[(n,sum(x[n] for x in data[k])) for n in keys.split()])
    a=data['A_MEM']
    print('pool peak',max(x['peak'] for x in a),'bound',max(x['peak']+32*(1+x['headers']) for x in a),
          'held',sorted(set(x['held'] for x in a)),'min stack',min(x['stack'] for x in a),
          'U stack model',min(x['ss'] for x in data['U_MEM']))
    assert Counter(x['http'] for x in data['A_PUT'])=={201:30,0:2}
    assert data['A_RESULT'][-1]['open']==data['A_RESULT'][-1]['close']==6
    print('PASS simulation totals only. For physical L30_03 run replay.py closed. Power NOT_RUN.')

if __name__=='__main__':
    if not __debug__:raise SystemExit('assertions required')
    p=argparse.ArgumentParser()
    p.add_argument('--local-builds',action='store_true')
    if p.parse_args().local_builds:compare_builds()
    else:results()
