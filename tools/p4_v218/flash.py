"""Install the two pinned UART timing images once. Private logs stay under .local."""
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import hashlib
import os
import subprocess
import sys

from bench import ARC, FW_VERSION, LOCATION, ROOT, check, flash503, prep
import flash_boards

WORK = ROOT/'.local/v218/uart'
FLASH = WORK/'flash'
ATS = WORK/'P4_V2_0_V2.0.18_L32-L39_DIAG_ATS3085E_W52_UART_KEEP_NOR.fw'
UMA = flash503.ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.18/live/P4_V2_0_V2.0.18_DIAG_UMA503_R10_TIMING_APP_ONLY.zip'
ATS_SHA = 'e24d20943105d9d2f1796f76fdd794aac6ebad13ba2ee7af8d264fb0d48fd899'
UMA_SHA = '3e662face7175482b1216c8fb43558971f6e5d3e0032102b59b85f8f9935e4b8'


def lock(path, data):
    with path.open('x', encoding='ascii') as stream:
        print(data, file=stream, flush=True)
        os.fsync(stream.fileno())


def idle():
    names = subprocess.check_output(['powershell.exe', '-NoProfile', '-Command',
        "$ErrorActionPreference='Stop'; Get-Process | Select-Object -ExpandProperty ProcessName"])
    check(names.strip() and not set(names.lower().splitlines()) & {b'adownload', b'aboot'}, 'UMA writer active')


def install_ats(cfg):
    lock(FLASH/'ATS3085E.lock', ATS_SHA)
    prep.bench.flash(cfg)
    flash_boards.verify_ats_log((cfg.log_dir/'COM4.log').read_bytes(), FW_VERSION)
    lock(FLASH/'ATS3085E.pass', ATS_SHA)


def flash():
    check(__debug__, 'assertions required')
    cal = sorted((ARC/'evidence').glob('cal_*.log'))[-1].read_text()
    check('p4local 3393986 CRC32=6abe20cd resent=0 PASS' in cal and
          'lower_dBm=' in cal and 'COM6 offline QUIET intervals=' in cal, 'original fixture calibration')
    check(len(prep.files(ROOT/'.local/v218/nor-backup')) == 32, 'NOR backup')
    check(prep.sha(ATS) == ATS_SHA and FW_VERSION == '1.00_2612282236', 'ATS identity')
    flash_boards.verify_atf(ATS.read_bytes())
    app = flash503.validate(UMA.read_bytes(), UMA_SHA)
    check(hashlib.sha256(app).hexdigest() == '055b87a192cb9b1dc32affa4f92e746990bdaa09a67bc48013009c3e8e1dd58a','R10 app')
    flash503.check_idle = idle
    check(flash503.preflight('COM5','COM6') == LOCATION, 'UMA location')
    FLASH.mkdir(exist_ok=True)
    cfg = SimpleNamespace(firmware=ATS, sha256=ATS_SHA, version=FW_VERSION,
        actions_cli=prep.bench.DEFAULT_FLASH_CLI, port='COM4', baud=2000000,
        usb_location=prep.LOCATION, eject_udisk=True, log_dir=FLASH/'ATS3085E')
    flash_boards.probe_ats(cfg, FLASH, True, print)
    uma_dir = FLASH/'UMA503'
    uma_dir.mkdir()
    target = SimpleNamespace(zip=UMA, sha256=UMA_SHA, tool=flash503.TOOL, at='COM5', log='COM6', check=True)
    flash503.run(target, uma_dir, print)
    target.check = False
    lock(FLASH/'UMA503.lock', UMA_SHA)
    flash503.run(target, uma_dir, print)
    lock(FLASH/'UMA503.pass', UMA_SHA)
    install_ats(cfg)
    print('PASS both verified', flush=True)


if __name__ == '__main__':
    with (WORK/'flash-session.log').open('x', encoding='utf8', buffering=1) as logfile, redirect_stdout(logfile):
        flash()
