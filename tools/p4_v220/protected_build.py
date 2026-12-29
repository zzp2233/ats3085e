"""Verify a new W52 build against the L40 partition policy before publishing it."""
import argparse
import json
import re
import tempfile
from pathlib import Path

from board_evidence import require
from board_prepare import BASE, digest, members
from board_vendor import DIGESTS
from vendor_package import L40, Snapshot, build, input_hash, verify_package


def publish(folder, stage, pen, revision=1, memory=False):
    compact_memory = stage == 25 and pen == 138 and memory
    require((stage in (18, 19, 20, 21) and 48 <= pen <= 999) or compact_memory, 'unsupported round')
    tag = f'P4_V2_0_V2.0.{stage}_L{pen}'
    dest = BASE / f'V2.0.{stage}' / f'L{pen}'
    if revision > 1:
        tag = tag.replace('P4_V2_0_', f'P4_V2_0_R{revision}_')
        dest = dest / f'R{revision}'
    dest.mkdir(parents=True, exist_ok=True)
    fw = folder / '_firmware'
    code = fw / 'ota_firmware/app.bin'
    raw = (folder / 'zephyr/zephyr.bin').read_bytes()
    require(len(raw) >= 512 and raw[512:] in code.read_bytes(), 'ELF output not packaged')
    require(all(x in raw for x in (b'P4_RECOVERY_HEAD', b'P4RECOV.LOG')),
            'missing recovery protection')
    require(code.read_bytes() == (fw/'bin_orig/app.bin').read_bytes() + (fw/'bin/ksdfs.bin').read_bytes(),
            'unexpected APP layout')
    cache = (folder/'CMakeCache.txt').read_text(encoding='utf8')
    if pen == 89 or 'P4_V219_OVERLAP:BOOL=ON' in cache.splitlines():
        require(stage == 19 and pen >= 89 and
                b'V219 overlap staged=' in raw and
                'P4_V219_OVERLAP:BOOL=ON' in cache.splitlines() and
                'P4_V219_COMPACT:BOOL=ON' in cache.splitlines() and
                b'-DP4_V219_OVERLAP=1' in (folder/'compile_commands.json').read_bytes(),
                'unexpected overlap build')
    if pen == 87 or 'P4_V219_COMPACT:BOOL=ON' in cache.splitlines():
        require(compact_memory or (stage == 19 and not memory and pen >= 87 and
                (0x02190087).to_bytes(4,'little') in raw and
                all('P4_V219_'+name+':BOOL=ON' in cache.splitlines()
                    for name in ('RING', 'RING_LIVE', 'COMPACT')) and
                b'-DP4_V219_COMPACT=1' in (folder/'compile_commands.json').read_bytes()),
                'unexpected compact build')
    switches = ['V220_RECOVERY', 'W52_TRIM', 'READER', 'LOCAL_UPLOAD']
    if memory:
        require((stage == 19 or compact_memory) and 'P4_V217_LIVE:BOOL=OFF' in cache.splitlines()
                and not (folder/'src/main/p4_local_key.h').exists()
                and not re.search(r'^P4_DEVICE_KEY_FILE:[^=]+=.+$', cache, re.M), 'not keyless')
        switches += ['V217', 'V218_MEASURE', 'V219_COMPARE', 'V219_RING', 'V219_MEMORY',
                     'V219_DRAIN_FETCH', 'V219_ARM_FETCH']
        cmds = (folder/'compile_commands.json').read_bytes()
        if compact_memory:
            switches += ['V219_COMPACT']
            require(b'-DP4_V219_COMPACT=1' in cmds and b'-DP4_V219_OVERLAP=1' not in cmds,
                    'compact fixture profile')
        require(b'CONFIG_SHELL_STACK_SIZE=4096' in (folder/'zephyr/.config').read_bytes().splitlines()
                and b'-DP4_V219_MEMORY=1' in cmds and not any(x in cmds for x in
                (b'P4_LOCAL_DEVICE_KEY', b'P4_V217_LIVE=1', b'P4_V220_RESPONSE_LOSS',
                 b'P4_LOCAL_FAULT_TEST', b'P4_EMBEDDED_VALIDATION')), 'memory build flags')
        require(all(x+b'\0' in raw for x in (b'p4219ring', b'p4local', b'dbg', b'adfu', b'reboot'))
                and not any(x in raw for x in (b'p4reconcile', b'P4 V217 PUT route=',
                                                b'DROP_PUT_ACK', b'DROP_COMPLETE_ACK')), 'memory commands')
    else:
        switches.append('V217_LIVE')
        require(b'p4reconcile\0' in raw and b'p4219ring\0' not in raw, 'missing live recovery')
        if 'P4_V219_RING:BOOL=ON' in cache.splitlines():
            require(stage==19 and pen>=76 and 'P4_V219_MEMORY:BOOL=OFF' in cache.splitlines(),
                    'live ring identity')
            switches += ['V217', 'V218_MEASURE', 'V219_COMPARE', 'V219_DVFS',
                         'V219_DRAIN_FETCH', 'V219_ARM_FETCH', 'V219_RING_LIVE']
            cmds = (folder/'compile_commands.json').read_bytes()
            require(b'CONFIG_SHELL_STACK_SIZE=4096' in (folder/'zephyr/.config').read_bytes().splitlines()
                    and b'-DP4_V219_RING_LIVE=1' in cmds and not any(x in cmds for x in
                    (b'P4_V219_MEMORY=1', b'P4_V220_RESPONSE_LOSS', b'P4_LOCAL_FAULT_TEST',
                     b'P4_EMBEDDED_VALIDATION')), 'live ring build flags')
            require(all(x in raw for x in (b'p4local\0', b'dbg\0', b'adfu\0', b'reboot\0',
                    b'V219 CPU before=', b'V219 READY grants=', b'P4 V217 PUT route=')),
                    'missing commands or timing')
    for switch in switches:
        require('P4_'+switch+':BOOL=ON' in cache.splitlines(), 'missing '+switch)
    version = '1.00_' + (fw/'fw_build_time.bin').read_text().strip()
    require(re.fullmatch(r'1\.00_\d{10}', version), 'invalid version')
    mother, = fw.glob('*.fw')
    reference, = L40.firmware.glob('*.fw')
    ref = members(reference)
    cur = members(mother)
    require(digest(reference) == L40.mother_sha and list(ref) == list(cur) and
            [k for k in ref if ref[k] != cur[k]] == [b'upgrade.fw'], 'unexpected outer payloads')
    info = Snapshot(fw, digest(mother), input_hash(fw/'bin_orig'),
                    tag+'_DIAG_ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw',
                    {**DIGESTS, 0x1000: digest(fw/'bin/param.bin'), 0x24000: digest(code)})
    output = dest/info.name
    if not output.exists():
        with tempfile.TemporaryDirectory() as temp:
            build(output, Path(temp), info)
    with tempfile.TemporaryDirectory() as temp:
        plan = verify_package(mother, output, Path(temp), info)
    for row in plan['commands']:
        if row[0] not in ('serase', 'swrite'):
            continue
        start, size = int(row[1], 0), int(row[2], 0)
        if row[0] == 'swrite':
            size = plan['write_sizes'][str(start)]
        if start == 0x400000 and not size:
            size = len(cur[b'fonts.bin'])
        require(0 <= start < start + size <= 0xbe0000 and
                (start+size <= 0x1ec000 or start >= 0x1f0000), 'write touches reserved storage')
    report = dict(package=info.name, sha256=digest(output), version=version, mother=info.mother_sha,
                  inputs=info.input_sha, payloads=info.payloads, elf=digest(folder/'zephyr/zephyr.elf'),
                  storage_flags=plan['flags'])
    with (dest/'build.json').open('x') as stream:
        json.dump(report, stream, indent=2)
    with (dest/'SHA256SUMS.txt').open('x') as sums:
        for path in [output, dest/'build.json']:
            print(digest(path), path.name, sep='  ', file=sums)
    print(version, info.name, report['sha256'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('stage', type=int)
    parser.add_argument('pen', type=int)
    parser.add_argument('--revision', type=int, default=1)
    parser.add_argument('--memory', action='store_true')
    args = parser.parse_args()
    publish(args.folder.resolve(), args.stage, args.pen, args.revision, args.memory)
