"""Make an offline evidence index. Never open a device or submit changes."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess as sp
import zipfile
import sys
from manifest import ROOT,U,T,freeze

sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
OUT=ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.9'
def snapshot(repo,files,dest):
    def git(*args):
        return sp.run(['git','-C',repo,*args],check=True,stdout=sp.PIPE).stdout
    paths=git('diff','--name-only','HEAD','--',*files).decode().splitlines()
    new=git('ls-files','--others','--exclude-standard','--','tools/p4_v209').decode().splitlines()
    patch=git('diff','--binary','HEAD','--',*files)
    for p in new:
        diff=sp.run(['git','diff','--no-index','--binary','--','/dev/null',p],cwd=repo,stdout=sp.PIPE)
        if diff.returncode!=1:raise ValueError(p)
        patch+=diff.stdout
    dest.with_suffix('.patch').write_bytes(patch)
    dest.with_suffix('.txt').write_bytes(git('rev-parse','HEAD')+''.join(sha(repo/p)+'  '+p+'\n' for p in paths+new).encode())
    with zipfile.ZipFile(dest.with_suffix('.zip'),'w',zipfile.ZIP_DEFLATED) as z:
        for p in paths+new:z.write(repo/p,p)

def archive(ats,uma):
    old=(T/'manifest.json').read_bytes()
    freeze()
    assert old==(T/'manifest.json').read_bytes()
    m=json.loads(old)
    ev=OUT/'evidence'
    ev.mkdir(exist_ok=True)
    fw,=OUT.glob('*.fw')
    pack,=OUT.glob('*.zip')
    assert fw.read_bytes()==next((ats/'_firmware').glob('*.fw')).read_bytes()
    assert pack.read_bytes()==(uma/'tmp/image/checked.zip').read_bytes()
    with zipfile.ZipFile(pack) as z:
        assert z.testzip() is None and len(set(z.namelist()))==len(z.namelist())
        assert z.read('app.bin')==(uma/'tmp/image/app.bin').read_bytes()
    for side,b in [('A',ats/'zephyr/zephyr.bin'),('U',uma/'tmp/image/app.bin')]:
        for tag in ['BOOT','READY']:
            assert ('P4V209 %s %s pair=%s build=%s v=209 plan=1 !'%(tag,side,m['pair'],m[side])).encode() in b.read_bytes()
    for name in ['manifest.json','L25.cmd','capture.py','receiver.py','analyze.py','compare.py','BOARD_TEST.md','PROTOCOL.md','BUILD.md','VERIFY.md','memory.csv']:
        shutil.copyfile(T/name,OUT/name)
    snapshot(ROOT,['TAG_ZS3085E_241230/application/bt_watch_no_psram/CMakeLists.txt',
                   'TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/system_app_main.c',
                   'TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h',
                   'TAG_ZS3085E_241230/zephyr/drivers/bluetooth/bt_drv.c',
                   'tools/p4_v208/bench.cmake','tools/p4_v208/session.c','tools/p4_v209'],ev/'ATS')
    snapshot(U,['startup/app_release/app_main/app_main.c','startup/app_release/config/common/makefile.mk',
                'startup/app_release/demo/demo_spi.c','startup/app_release/demo/spi_link_dma_circular.h',
                'tools/p4_v209'],ev/'UMA')
    files=[*OUT.glob('*'),*ev.glob('*')]
    (OUT/'SHA256SUMS.txt').write_text(''.join(sha(p)+'  '+p.relative_to(OUT).as_posix()+'\n'
        for p in sorted(files) if p.is_file() and p.name!='SHA256SUMS.txt'),encoding='utf8')
    print(m['pair'],fw.name,sha(fw),pack.name,sha(pack))
if __name__=='__main__':
    if not __debug__:raise SystemExit('assertions required')
    archive(*map(Path,sys.argv[1:]))

