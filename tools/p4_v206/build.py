"""Independent, keyless, link-only matrix. Run in the Actions SDK shell."""
from pathlib import Path
import os,subprocess,sys,datetime,json,shutil
T=Path(__file__).resolve().parent
A=T.parents[1]
Z=A/'TAG_ZS3085E_241230'
W=Z/'application/bt_watch_no_psram'
E=A/'artifacts/board_test/V2/P4_V2_0/V2.0.6'
G=Path('C:/Actions/ZEPHYR_SDK/1.10/gcc-arm-none-eabi-9-2020-q2-update-win32')
def run(name):
    native=name=='M2native'
    if native:name='M2'
    assert name in ('M0','M1','M2','E0','E1','E2','M3','E3','M4','E4','M5','E5')
    env=dict(os.environ,ZEPHYR_BASE=str(Z/'zephyr'),ZEPHYR_TOOLCHAIN_VARIANT='gnuarmemb',GNUARMEMB_TOOLCHAIN_PATH=str(G),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1')
    for key in ('P4_DEVICE_KEY_FILE','P4_BUNDLE_DIR','OVERLAY_CONFIG','CONF_FILE'):
        env.pop(key,None)
    out=E/'tmp'/(name+'_'+datetime.datetime.now().strftime('%y%m%d_%H%M%S'))
    out.mkdir(parents=True,exist_ok=False)
    args=['west','build','-d',str(out),'-b','ats3085e_dev_watch_ext_nor',str(W),'--','-DP4_LOCAL_UPLOAD=ON','-DUSER_CACHE_DIR='+str(out/'cache')]
    overlays=[]
    if name.startswith('M'):
        args+=['-DP4_READER=ON','-DP4_R14_DIAG=ON','-DP4_LOCAL_FAULT_TEST=ON','-DP4_R15_TRIM=ON']
    else:
        overlays+=['epd_se0390nqz02.conf','epd_se0368nqw52.conf','epd_v193_w52.conf']
        args+=['-DEPD_UTF8_TRIAL=OFF']
    if name[1]!='0':
        args+=['-DCMAKE_PROJECT_bt_watch_no_psram_INCLUDE='+ (T/'probe.cmake').as_posix(),'-DP206_HW='+name[1]]
    if name=='E5':args.append('-DP4_READER=ON')
    if name[1] in '25':
        overlays.append((T/('aes.conf' if native else 'se.conf')).as_posix())
    if overlays:
        args+=['-DOVERLAY_CONFIG='+';'.join(overlays)]
    print(out,flush=True)
    with (out/'run.log').open('wb') as log:
        rc=subprocess.call(args,cwd=Z/'zephyr',env=env,stdout=log,stderr=subprocess.STDOUT)
    (out/'run.json').write_text(json.dumps(dict(command=subprocess.list2cmdline(args),cwd=str(Z/'zephyr'),rc=rc),indent=2))
    print(name,rc,flush=True)
    return rc
if __name__=='__main__':
    sys.exit(max([int(run(n)!=0) for n in sys.argv[1:]]))
