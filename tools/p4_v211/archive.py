"""Collect L27 only. No hardware tools. Default action is read-only."""
from pathlib import Path
import sys, difflib, subprocess, re
from bench import ROOT, OUT, A, U, PIN, offline, need, digest
from audit import ATS, UMA, TOOLS, BUILD, V7, DAILY
from binding import freeze

E=OUT/'evidence'
L26=OUT.parent/'V2.0.10/evidence/source'
V=V7/'.local/v211'
PUBLIC=['L27.cmd','bench.py','capture.py','packages.py','analyze.py','manifest.json','regress.py','review.py','review_test.py',
        'BOARD_TEST.md','BUILD.md','VERIFY.md','memory.csv','recovery.py','recovery.sha256']
UPDATED={'bench.py','capture.py','analyze.py','regress.py','BOARD_TEST.md','BUILD.md','VERIFY.md','memory.csv'}


def initial():
    """Keep the original 111 hashes auditable after the capture-only update."""
    data=(E/'recovery/initial.sha256').read_bytes()
    need(digest(data)=='270869e7f48957e0883cfc0a802c90daf955fda2741835656aea5d85e2a60780','initial inventory')
    for row in data.decode().splitlines():
        h,name=row.split('  ',1)
        old=E/'source/ATS/tools/p4_v211'/name if name in UPDATED else OUT/name
        need(digest(old.read_bytes())==h,'initial '+name)
    need((TOOLS/'archive.py').read_bytes()==(E/'review/archive.py').read_bytes(),'archive verifier')
    from review import check_list, OLD, CAPTURE_SHA
    need(len(check_list(OLD/'SHA256SUMS.txt',OUT,CAPTURE_SHA,True))==117,'capture edition')
    check_list(E/'review/ATS.sha256',ROOT)
    print('PASS original delivery, capture and review tools')
def put(path,data):
    need(OUT in path.resolve().parents and not (OUT/'logs').exists(),'sealed or invalid path')
    path.parent.mkdir(exist_ok=True,parents=True)
    if isinstance(data,Path):data=data.read_bytes()
    if isinstance(data,str):data=data.encode('utf8')
    if path.exists() and path.read_bytes()==data:return
    need(path.name not in PIN or not path.exists(),'package or identity already sealed')
    path.write_bytes(data)

def sources(side,base):
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=base).decode().strip()
    need(head==('0c81a4fed390aff63c2c5b36c979192db251f47e' if side=='ATS'
               else '1734bd0351b8856cda1b1ec15cfaab78cfa2a63a'),'HEAD '+side)
    names=[p.relative_to(base) for p in sorted((base/'tools/p4_v211').iterdir()) if p.is_file()]
    if side=='ATS':
        names.extend([p.relative_to(ROOT) for p in (ROOT/'docs').glob('P4_V2_0_V2.0.11*md')])
        names.extend([p.relative_to(ROOT) for p in (ROOT/'tools/p4_v208').iterdir()
                      if p.suffix in ('.c','.h','.inc','.cmake') or p.name=='reference.py'])
        names.extend(Path('TAG_ZS3085E_241230')/p for p in [
            'application/bt_watch_no_psram/CMakeLists.txt','application/bt_watch_no_psram/src/main/system_app_main.c',
            'zephyr/drivers/spi/spi_acts_spi2_circular.h','zephyr/drivers/bluetooth/bt_drv.c'])
    else:
        names.extend(Path(n.split('  ',1)[1]) for n in (V/'integrated.sha256').read_text().splitlines())
    delta=[]
    index=[head]
    for name in sorted(set(names)):
        now=(base/name).read_bytes()
        put(E/'source'/side/name,now)
        index.append(digest(now)+'  '+name.as_posix())
        old=L26/side/name
        if old.is_file() and old.read_bytes()!=now:
            delta.extend(difflib.unified_diff(old.read_bytes().decode().splitlines(True),now.decode().splitlines(True),
                         fromfile='a/'+name.as_posix(),tofile='b/'+name.as_posix()))
    put(E/(side+'.txt'),'\n'.join(index)+'\n')
    put(E/(side+'-from-L26.patch'),''.join(delta) if side=='ATS' else V/'UMA-from-L26.patch')

def index(paths):
    return ''.join(digest(p.read_bytes())+'  '+p.as_posix()+'\n' for p in paths)

def collect():
    freeze(check=True)
    fw,=(ATS/'_firmware').glob('*.fw')
    for p,name in [(fw,A),(UMA.parent/U,U),(TOOLS/'manifest.json','manifest.json')]:
        need(digest(p.read_bytes())==PIN[name],name)
        put(OUT/name,p)
    for name in PUBLIC:put(OUT/name,TOOLS/name)
    sources('ATS',ROOT)
    sources('UMA',V7)
    launch=[ROOT/'tools/flash_boards.py',ROOT/'tools/ats3085e_bench.py',V7/'tools/flash503.py']
    put(E/'launch.sha256',index(launch))
    local=[]
    for base,group,names in [
        (ATS,'ATS','CMakeCache.txt compile_commands.json zephyr/zephyr.map zephyr/zephyr.elf zephyr/zephyr.bin zephyr/.config _firmware/firmware.xml _firmware/bin_orig/product.ini _firmware/bin_orig/fw_maker.cfg _firmware/bin_orig/app.bin'),
        (UMA,'UMA','image/app.map image/app.elf image/app.bin image/package.txt image/inputs.sha256 demo/obj/demo_spi.su command.txt sources.sha256 build.log macros.txt nm.txt addresses.json'),
        (V,'UMA','u1-bench.log u1-pack.log integrated.sha256 audit.log flow.log regression.log'),
        (BUILD,'','verify.log audit.log regress.log golden.txt tls.log link.log realtls.log a1.bench.log a1.pack.log ad1.daily.log')]:
        for name in names.split():
            src=base/name
            local.append(src)
            put(E/group/src.name,src)
    for name in ['host.c.su','session.c.su','crypto.c.su']:
        src,=ATS.rglob(name)
        put(E/'ATS'/name,src)
    local.extend([BUILD/'ad1/zephyr/zephyr.bin',BUILD/'ad1/zephyr/zephyr.map',DAILY/'image/app.bin',
                  UMA/'image/checked.zip',UMA/'image/vendor.zip',ATS/'_firmware/bin_orig/ATT/upgrade.fw'])
    put(E/'local.sha256',index(local))
    inventory=''.join(digest(p.read_bytes())+'  '+p.relative_to(OUT).as_posix()+'\n'
                      for p in sorted(OUT.rglob('*')) if p.is_file() and p!=OUT/'SHA256SUMS.txt')
    put(OUT/'SHA256SUMS.txt',inventory)

if __name__=='__main__':
    if not __debug__:raise SystemExit('assertions required')
    if sys.argv[1:] not in ([],['--collect'],['--ats-only']):raise SystemExit('unknown option')
    local=sys.argv[1:]==['--ats-only']
    if sys.argv[1:]==['--collect']:collect()
    offline()
    freeze(check=True)
    initial()
    for name in ('local.sha256','launch.sha256'):
        for row in (E/name).read_text('utf8').splitlines():
            h,file=row.split('  ',1)
            if local and V7 in Path(file).parents:continue
            need(digest(Path(file).read_bytes())==h,file)
    for side,base in [('ATS',ROOT),('UMA',V7)]:
        items=(E/(side+'.txt')).read_text('utf8').splitlines()[1:]
        for row in items:
            h,file=row.split('  ',1)
            need(digest((E/'source'/side/file).read_bytes())==h,'original '+file)
            if local and side=='UMA':continue
            if side=='ATS' and file in {'tools/p4_v211/'+n for n in UPDATED|{'archive.py'}}:
                continue  # Current versions checked against the recovery archive separately.
            need(digest((base/file).read_bytes())==h,file)
        print('original source inventory',side,len(items))
    for name in PUBLIC:
        need((TOOLS/name).read_bytes()==(OUT/name).read_bytes(),'current '+name)
        if name.endswith('.md'):
            for target in re.findall(r'\]\(([^)]+)\)',(OUT/name).read_text('utf8')):
                need((OUT/target).exists(),target)
    print('PASS ATS and archived UMA sources, inventory and links' if local else
          'PASS archive, local builds, sources, links')
