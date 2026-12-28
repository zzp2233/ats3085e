"""Offline host preflight and interactive official Actions UART utility for L40."""
import argparse
import json
import os
from pathlib import Path

from board_install import inventory
from board_ota import FW_SHA, audit
from board_prepare import ARC, digest, require
from board_stage import LOCAL, ROUND
from board_state import valid_values

PACKAGE = ROUND/'P4_V2_0_V2.0.20_L40_ATS3085E_W52_KEEP_NOR.fw'


def preflight(open_tool):
    audit()
    require(inventory(LOCAL/'nor-before') == json.loads((LOCAL/'nor.json').read_bytes()), 'L40 FAT backup')
    require(valid_values((LOCAL/'user-before.bin').read_bytes()) ==
            valid_values((LOCAL/'user-after-attempt.bin').read_bytes()), 'effective user data differs')
    for name, expected in [('factory-ro.bin', '46ac52ade260ed4b33fd8f80ac7ea47cde1ebffc432a579290034e09f159e087'),
                           ('factory-rw.bin', '6753faf7eee5f45923140ac05c5aaf1bcb98b37a826a4bf4d21453f77c5e94e2')]:
        require(digest(LOCAL/name) == expected, 'factory backup')
    official = ARC/'offline/P4_V2_0_V2.0.20_RC_ATS3085E_W52_KEEP_NOR.fw'
    if not PACKAGE.exists():
        with PACKAGE.open('xb') as fp:
            fp.write(official.read_bytes())
    require(digest(PACKAGE) == FW_SHA, 'L40 candidate copy mismatch')
    print('Official GUI input:', PACKAGE)
    print('UART COM4; KEEP_USER_DATA=1; KEEP_FACTORY_DATA=1; ERASE_ENTIRE_STORAGE=0')
    if open_tool:
        require(not (ROUND/'ats-installed.pass').exists(), 'final W52 already verified')
        app = Path(os.environ['ProgramFiles(x86)'])/'Actions/Config Tool/1.32.01/ROMModify.exe'
        require(app.is_file(), 'Actions Config Tool 1.32.01 unavailable')
        os.startfile(str(app))
        print('Select the printed firmware in the GUI. Keep the one-download receipt.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--open-tool', action='store_true')
    preflight(parser.parse_args().open_tool)
