"""Continue an already pinned ADFU session after a pre-write file-open failure."""
from datetime import datetime
from types import SimpleNamespace
import subprocess
from flash import ARC, ATS, ATS_SHA, FLASH, FW_VERSION, check, flash_boards, lock, prep


def run():
    check(not (FLASH/'ATS3085E.pass').exists(), 'ATS already written')
    check((FLASH/'ATS3085E.lock').read_text().strip()==ATS_SHA,'wrong original lock')
    original=(FLASH/'ATS3085E/COM4.log').read_bytes()
    for path in FLASH.glob('ATS*/COM4.log'):
        content=path.read_bytes()
        check(b'erase start' not in content and b'write start' not in content and
              not prep.bench.DEVICE_CRC.search(content),'inspect previous flash before any write')
    check(not subprocess.check_output(['powershell.exe','-NoProfile','-Command',
          '(Get-Process | Where-Object ProcessName -eq ROMModifyCmd).Id']).strip(),'active Actions writer')
    path=ARC/ATS.name
    check(prep.sha(path)==ATS_SHA and b'reboot adfu' in original,'pinned image and ADFU entry')
    devices=prep.bench.actions_usb_devices(prep.LOCATION)
    check(devices==prep.bench.actions_usb_devices(None) and len(devices)==1 and
          next(iter(devices)).startswith(prep.bench.ADFU_USB_PREFIX),'ADFU identity')
    folder=FLASH/datetime.now().strftime('ATS_archive_%H%M%S')
    folder.mkdir()
    cfg=SimpleNamespace(version=FW_VERSION,port='COM4',baud=2000000)
    with (folder/'COM4.log').open('xb') as log,prep.bench.open_uart(cfg) as port:
        log.write(original)
        log.flush()
        prep.bench.download(cfg,port,log,prep.bench.DEFAULT_FLASH_CLI,path,folder)
    flash_boards.verify_ats_log((folder/'COM4.log').read_bytes(),FW_VERSION)
    lock(FLASH/'ATS3085E.pass',ATS_SHA)


if __name__=='__main__':
    run()
