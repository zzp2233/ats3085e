"""Offline archive checks. The closed mode only reads existing local files."""
import argparse,hashlib,subprocess,sys
from pathlib import Path
ROOT=next(p for p in Path(__file__).resolve().parents if (p/'tools/p4_v214').is_dir())
T=ROOT/'tools/p4_v214'
OUT=ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.14'
UMA=Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
L28=OUT.parent/'V2.0.12'
L29=OUT.parent/'V2.0.13'

def sha(data):
    return hashlib.sha256(data).hexdigest()

def rows(path):
    seen=set()
    for line in path.read_text('utf-8-sig').splitlines():
        h,name=line.split('  ',1)
        assert name not in seen
        seen.add(name)
        yield h,name

def verify(root,manifest):
    n=0
    for h,name in rows(manifest):
        assert sha((root/name).read_bytes())==h,name
        n+=1
    print('PASS',manifest,n,flush=True)

def history():
    for stage in (L28,L29):
        verify(stage,stage/'SHA256SUMS.txt')
        restored=[]
        for h,name in rows(stage/'source.sha256'):
            if sha((ROOT/name).read_bytes())==h:continue
            if name.endswith('/bt_watch_no_psram/CMakeLists.txt') or (
               stage==L29 and name.endswith('/p4_tls/client.c')):
                old=(OUT/'evidence/before'/Path(name).name).read_bytes()
            else:
                assert stage==L28 and '/src/main/p4_tls/' in name
                data=(L28/'L28.patch').read_bytes().split(b'+++ b/'+name.encode()+b'\n',1)[1]
                header,*lines=data.split(b'diff --git ',1)[0].splitlines(keepends=True)
                assert header.startswith(b'@@ -0,0 ') and all(x.startswith(b'+') for x in lines)
                old=b''.join(x[1:] for x in lines)
            assert sha(old)==h,name
            restored.append(Path(name).name)
        print('PASS historical source',stage.name, 'preimages',restored,flush=True)

def cross():
    v=UMA/'.local/v214'
    verify(v,v/'SHA256SUMS.txt')
    verify(UMA,v/'integrated.sha256')
    verify(UMA,v/'u2/tmp/sources.sha256')
    for name in ('pair214.h','wire.h','slave214.inc'):
        assert (T/name).read_bytes()==(UMA/'tools/p4_v214'/name).read_bytes()
    print('PASS UMA u2 integration and shared bytes')

def run(script,*args):
    subprocess.run([sys.executable,'-B','-X','utf8',script,*args],cwd=ROOT,check=True)

def main():
    if not __debug__: raise SystemExit('assertions required')
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['closed','check','history','cross','archive','link','all'],default='check',nargs='?')
    mode=parser.parse_args().mode
    if mode in ('cross','all'):cross()
    if mode in ('history','archive','check','all'):history()
    if mode in ('closed','check','all'):
        import closed
        closed.main()
    if mode in ('check','all'):
        verify(ROOT,OUT/'source.sha256')
        verify(ROOT,OUT/'evidence/launch.sha256')
        run(T/'regress.py')
        run(T/'report.py')
    if mode in ('archive','all'):
        sys.path.insert(0,str(T.parent/'p4_v213'))
        import importlib.util
        spec=importlib.util.spec_from_file_location('l29',T.parent/'p4_v213/replay.py')
        old=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        sys.addaudithook(old.deny_network)
        for d in (L28,L29):old.both(d/'arm')
        run(T/'endurance.py')
        run(T/'endurance.py',OUT/'evidence/client/zephyr.elf')
    if mode in ('link','all'):
        run(T/'bench.py','--offline')
        for opt in ([],['slot'],['answer']):
            run(T/'link.py',OUT/'evidence/ATS/zephyr.elf',OUT/'evidence/UMA/app.elf',*opt)

if __name__=='__main__':main()
