"""Non-release V7 integration compile, direct from both working trees.
No sources copied, no packaging, no serial tools. Production checks use release.py.
"""
from manifest import T,U,freeze
import subprocess as sp
import sys,os
from pathlib import Path
if __name__=='__main__':
    freeze(check=True)
    dest=Path(sys.argv[1]).resolve()
    dest.mkdir(parents=True)
    app=U/'startup/app_release'
    tools=app/'app_tools/cross_tools'
    env={k:v for k,v in os.environ.items() if not k.startswith(('SPI_','P4_','EXTERNAL_BUILD'))}
    env['PATH']=os.pathsep.join(map(str,[Path(env['SYSTEMROOT']),Path(env['SYSTEMROOT'])/'system32',tools/'gnumake',tools/'gcc-arm-none-eabi/bin']))
    env['C_INCLUDE_PATH']=T.as_posix()
    for name in ['slave210.inc','wire.h']:
        installed=U/'tools/p4_v210'/name
        if installed.exists() and installed.read_bytes()!=(T/name).read_bytes():raise RuntimeError(name+' differs')
    cmd=[tools/'gnumake/gnumake.exe','-B','-j1','-f','Makefile','TOP_DIR='+str(app),'EXTERNAL_BUILD_ROOT='+dest.as_posix(),'P4_V210=1']
    (dest/'command.txt').write_text('C_INCLUDE_PATH='+str(T)+'\n'+sp.list2cmdline(cmd))
    with (dest/'build.log').open('wb') as f:sp.run(cmd,cwd=app,env=env,stdout=f,stderr=sp.STDOUT,check=True)
    freeze(check=True)
    img=dest/'image/app.bin'
    assert b'P4V210 BOOT U' in img.read_bytes()
    print('V7 preflight only',img.stat().st_size)
