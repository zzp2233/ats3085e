"""Activate the delivered, audited official file OTA once and capture its result."""
import json
import time

from board_accept import archive_lines, check_image, eject, prep
from board_install import inventory, lock_once
from board_ota import FW_SHA, OTA_SHA, audit
from board_prepare import UMA_SHA, digest, require
from board_stage import LOCAL, MANIFEST, MANIFEST_SHA, ROUND
from board_state import Capture, snapshot, valid_values


def activate():
    audit()
    expected = json.loads((LOCAL/'nor.json').read_bytes())
    expected[MANIFEST.name] = MANIFEST_SHA
    expected['ota.bin'] = OTA_SHA
    dev, vol = prep.mounted()
    require(inventory(vol) == expected and digest(MANIFEST) == MANIFEST_SHA, 'L40 FAT delivery readback')
    require((ROUND/'peer-writer.pass').read_text().strip() == UMA_SHA and
            b'P4_RECOVERY_HEAD' not in valid_values((LOCAL/'user-before.bin').read_bytes()), 'pair preflight')
    if not (ROUND/'file-delivery.pass').exists():
        lock_once(ROUND/'file-delivery.pass', OTA_SHA)
    lock_once(ROUND/'ats-ota.once.lock', OTA_SHA)
    with Capture() as cap:
        try:
            eject(dev)
            print('L40 MSC ejected; observing official file OTA', flush=True)
            # Eject itself remounts FAT. Only a completed OTA followed by a
            # later boot is a reason to interrogate the new application.
            m, _, end = cap.wait(4, 0, rb'ota state: 1->2|\[266\]:\s+ota success', 150)
            require(m[0] == b'ota state: 1->2', 'OTA foreground exited before completion')
            _, _, boot = cap.wait(4, end, rb'Version Name:', 120)
            cap.wait(4, boot, rb'fs \(/NOR:\) init success', 45)
            time.sleep(3)
            require(not cap.error, 'UART capture failed')
        finally:
            archive_lines(cap, 0, LOCAL/'ota-activate.tsv')
    with Capture() as cap:
        check_image(cap, full=True)
        after = snapshot(cap, LOCAL/'user-post-ota.bin')
    before = valid_values((LOCAL/'user-before.bin').read_bytes())
    meta = {b'OTA_BP', b'REC_OTA_FLAG', b'OTA_UPG_FLAG'}
    require({k:v for k,v in before.items() if k not in meta} ==
            {k:v for k,v in after.items() if k not in meta}, 'user configuration changed')
    lock_once(ROUND/'ats-installed.pass', FW_SHA)
    print('L40 full APP and SDFS readback plus NVRAM preservation PASS')


if __name__ == '__main__':
    activate()
