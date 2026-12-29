"""Inspect the exact two W52 packages. --official also evaluates both PRODUCT_CONFIGs."""
import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from board_vendor import payloads
from vendor_package import (L40, L42, OVERRIDE_SHA, PACKAGE_SHA, ROOT, XML_SHA, config_values,
                            digest, input_hash, members, require, verify_package)


ARC = ROOT / 'artifacts/board_test/V2/P4_V2_0'
ROUND = ARC / 'V2.0.20/L42'
OLD = ARC / 'V2.0.17/L31_16'
CANDIDATE = ROUND / 'REVIEW_ONLY' / L42.name
RESTORE = ROUND.parent / 'L40' / L40.name
CANDIDATE_SHA = '83228333a37dfe7bbd841ff0dc36f655ec43e626c85ac95f41316bc07c8c92dc'
ELF_SHA = '3ffdc145574915bc234627d5ef3974b7145fcb186d3fc12f30f8d80a27c0b62c'
PEER_LIVE = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
# Exclusive partition ends, from firmware.xml (checked by SHA).
ENDS = {0: 0x1000, 0x1000: 0x2000, 0x4000: 0x24000, 0x24000: 0x1c9000,
        0x1db000: 0x1eb000, 0x1eb000: 0x1ec000, 0x200000: 0x400000,
        0x400000: 0xa00000, 0xa40000: 0xac0000}


def inspect():
    f = L42.firmware
    require(digest(CANDIDATE) == CANDIDATE_SHA and digest(RESTORE) == PACKAGE_SHA, 'delivery SHA')
    require(digest(next(OLD.glob('*.fw'))) == digest(next(f.glob('*.fw'))) == L42.mother_sha and
            digest(f/'firmware.xml') == XML_SHA and input_hash(f/'bin_orig') == L42.input_sha, 'frozen input')
    receipt = OLD/'tmp/flash_receipt.log'
    require(digest(receipt) == '6d1fa13cda3d95f25b8f437ec5cb71828f9833c47f6efe448cc05e3d029cca09' and
            L42.mother_sha.encode() in receipt.read_bytes() and b'1.00_2612282150' in receipt.read_bytes(),
            'L31_16 historical installation receipt')
    require(input_hash(L40.firmware/'bin_orig') == L40.input_sha and
            digest(L40.firmware/'firmware.xml') == XML_SHA, 'frozen LIVE inputs')
    original, candidate = members(next(f.glob('*.fw'))), members(CANDIDATE)
    require(list(original) == list(candidate) and len(candidate) == 9 and
            [k for k in original if original[k] != candidate[k]] == [b'upgrade.fw'], 'ATF siblings')
    cache = (f.parent/'CMakeCache.txt').read_text().splitlines()
    require('P4_V217_LIVE:BOOL=OFF' in cache and 'P4_V217_QUIET_TRACE:BOOL=ON' in cache and
            not any(f.parent.rglob('p4_local_key.h')) and digest(f.parent/'zephyr/zephyr.elf') == ELF_SHA,
            'L31_16 diagnostic build')
    app = (f/'ota_firmware/app.bin').read_bytes()
    require(app == (f/'bin_orig/app.bin').read_bytes() + (f/'bin/ksdfs.bin').read_bytes() and
            hashlib.sha256(app).hexdigest() == L42.payloads[0x24000] and
            digest(f/'bin_orig/param.bin') == L42.payloads[0x1000], 'diagnostic APP or version params')
    for name in ('vendor-installed-full.pass', 'vendor-write.pass'):
        require((RESTORE.parent/name).read_text().strip() == PACKAGE_SHA, 'L40 installation receipt')
    require(digest(next(RESTORE.parent.glob('*LIVE_APP_ONLY.zip'))) ==
            (RESTORE.parent/'peer-writer.pass').read_text().strip() == PEER_LIVE, 'L40 peer receipt')
    sizes = {a: len(data) for a, data in payloads().items()}
    left, right = f/'bin_orig', L40.firmware/'bin_orig'
    names = {p.relative_to(left) for p in left.rglob('*') if p.is_file()}
    require(names == {p.relative_to(right) for p in right.rglob('*') if p.is_file()} and
            {p.as_posix() for p in names if digest(left/p) != digest(right/p)} ==
            {'app.bin','param.bin','fw_maker.cfg','udisk.bin','ATT/upgrade.fw'}, 'cross-snapshot input delta')
    require((f/'bin_orig/fw_maker.cfg').read_bytes().replace(b'2612282150',b'2612282347') ==
            (right/'fw_maker.cfg').read_bytes(), 'unexpected maker script change')
    return sizes, {**sizes, 0x24000: len(app)}


def inspect_build(directory):
    original, built = L42.firmware/'bin_orig', directory/'bin_orig'
    names = {f.relative_to(original) for f in original.rglob('*') if f.is_file()}
    require(names == {f.relative_to(built) for f in built.rglob('*') if f.is_file()} and
            {p.as_posix() for p in names if digest(original/p) != digest(built/p)} ==
            {'ATT/upgrade.fw','config/usrcfg.bin'}, 'maker workspace delta')
    cfg = built/'config/usrcfg.bin'
    require(digest(cfg) == OVERRIDE_SHA and config_values(cfg.read_bytes()) == {(3,0): 1} and
            digest(directory/'firmware.xml') == XML_SHA and
            members(CANDIDATE)[b'upgrade.fw'] == (built/'ATT/upgrade.fw').read_bytes(),
            'generated inner firmware or config delta')


def storage_plan(plan, sizes):
    """Reject extra commands, even if the frozen mother had the same command."""
    require(plan['flags'] == [True, True, False], 'storage policy')
    rows = iter(plan['commands'])
    require([next(rows)[0].strip() for _ in range(4)] == ['adfu_switch', 'baudrate', 'payload', 'sinit'],
            'production preamble')
    require(next(rows) == ['serase', '0x0', '16384', '0'], 'initial boot erase')
    actions = [['erase', 0, 0x4000]]
    for address in [a for a in ENDS if a] + [0]:
        if not address:
            require(next(rows) == ['verify_fw'], 'production verify')
        erase, write = next(rows), next(rows)
        require(len(erase) == len(write) == 4 and erase[0] == 'serase' and write[0] == 'swrite' and
                int(erase[1], 0) == int(write[1], 0) == address and erase[3] == write[2] == '0',
                'unexpected flash operation')
        inline = plan['write_sizes'][str(address)]
        size = sizes[address]
        require(inline == (0 if address == 0x400000 else size), 'official write length')
        n = int(erase[2], 0)
        require(0 <= n <= ENDS[address]-address and 0 < size <= ENDS[address]-address, 'partition crossing')
        # The writer resolves the outer font and erases each effective payload size.
        actions.append(['erase', address, max(n, size)])
        for off in range(0, size, 0x100000):
            actions.append(['write', address+off, min(0x100000, size-off)])
    require(list(rows) == [['disconnect', 'reboot']], 'production trailer')
    return actions


def official():
    sizes = inspect()
    result = {}
    for snap, fw, lengths in ((L40, RESTORE, sizes[0]), (L42, CANDIDATE, sizes[1])):
        with tempfile.TemporaryDirectory() as tmp:
            plan = verify_package(next(snap.firmware.glob('*.fw')), fw, Path(tmp), snap)
        result[fw.name] = dict(sha256=digest(fw), production=plan, effective=storage_plan(plan, lengths))
    live = result[RESTORE.name]['production']['commands']
    diag = result[CANDIDATE.name]['production']['commands']
    require(len(live) == len(diag), 'cross-package command count')
    for old, new in zip(live, diag):
        if old == new:
            continue
        same_target = old[:2] == new[:2]
        if same_target and old[0] == 'swrite' and int(old[1],0) in (0x1000,0x24000):
            require(old[2] == new[2], 'storage ID changed')
        elif same_target and old[0] == 'serase' and int(old[1],0) == 0x24000:
            require(old[3] == new[3] and int(old[2],0)-int(new[2],0) == sizes[0][0x24000]-sizes[1][0x24000],
                    'APP erase length delta')
        else:
            raise ValueError('unreviewed difference between the two official production plans')
    return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--official', action='store_true')
    cli.add_argument('--maker-work', type=Path, help='also bind retained maker inputs and output to the candidate')
    args = cli.parse_args()
    if args.maker_work:
        inspect_build(args.maker_work)
    if args.official:
        print(json.dumps(official(), indent=2))
    else:
        live, diag = inspect()
        print('address  L40 archived bytes  L42 input-based bytes  exclusive partition end')
        for a, end in ENDS.items():
            print(f'{a:06x} {live[a]:19d} {diag[a]:22d} {end:23x}')
        print('PASS frozen inputs, delivery hashes, ATF siblings and L40 receipts. L42 PRODUCT_CONFIG needs --official.')
