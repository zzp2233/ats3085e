"""Host-side one-time file delivery to the already mounted L40 W52. No eject."""
import argparse
import json
import os
import shutil
import sys

from board_install import inventory, lock_once
from board_ota import OTA_SHA, audit
from board_prepare import ARC, OLD, digest, require
from board_state import HANDOVER, PRIVATE, valid_values

ROUND = ARC/'L40'
LOCAL = PRIVATE/'L40'
PACKAGE = ROUND/'P4_V2_0_V2.0.20_L40_ATS3085E_W52_OTA.bin'
MANIFEST = LOCAL/'p4220a.jsn'
MANIFEST_SHA = 'f43d8d08de4233e548820407b3fe279be0f463bf092b1d3e0266dd6cae4e0991'


def stage(copy):
    audit()
    require(digest(HANDOVER) == (ROUND/'round.lock').read_text().strip(), 'handover changed')
    require(digest(PACKAGE) == OTA_SHA and digest(MANIFEST) == MANIFEST_SHA, 'operator artifact mismatch')
    expected = json.loads((LOCAL/'nor.json').read_bytes())
    require(expected == inventory(LOCAL/'nor-before'), 'FAT backup mismatch')
    require(b'P4_RECOVERY_HEAD' not in valid_values((LOCAL/'user-before.bin').read_bytes())
            and 'p4recov.log' not in expected, 'existing journal or anchor')
    sys.path.insert(0, str(OLD/'L31_13'))
    from prepare_live import mounted
    device, vol = mounted()
    require(inventory(vol) == expected, 'mounted FAT differs from preinstall snapshot')
    require(not {MANIFEST.name, 'ota.bin'} & expected.keys(), 'existing input')
    require(shutil.disk_usage(vol).free >= PACKAGE.stat().st_size + MANIFEST.stat().st_size + 8192, 'FAT space')
    if not copy:
        print('L40 verified before delivery')
        return
    lock_once(ROUND/'file-delivery.once.lock', OTA_SHA)
    for src, name in ((MANIFEST, MANIFEST.name), (PACKAGE, 'ota.bin')):
        require(mounted() == (device, vol), 'volume identity changed')
        with (vol/name).open('xb') as fp:
            data = src.read_bytes()
            require(fp.write(data) == len(data), 'short FAT write')
            fp.flush()
            os.fsync(fp.fileno())
        expected[name] = digest(src)
        require(digest(vol/name) == expected[name], 'FAT readback mismatch')
    require(inventory(vol) == expected, 'post-delivery inventory mismatch')
    lock_once(ROUND/'file-delivery.pass', OTA_SHA)
    print('L40 file delivery verified; leave USB connected and mounted for executor capture.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--copy', action='store_true')
    stage(parser.parse_args().copy)
