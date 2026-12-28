"""Desktop checks of archived inputs or an explicitly identified V220 build."""
import argparse
import csv
import hashlib
import json
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from board_evidence import AUDIO_SHA, SIZE, check_command, receipts, require

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'artifacts/board_test/V2/P4_V2_0'
ARC = BASE / 'V2.0.20'
OLD = BASE / 'V2.0.17'
HIST = OLD / 'L31_17'
OLD_BUILD = ROOT / '.local/t217/l3117live/w52'
REF = HIST / 'P4_V2_0_V2.0.17_L31_17_LIVE_ATS3085E_W52_POST_MOSI1_KEEP_NOR.fw'
REF_SHA = 'eec2fb3bda80d16044d0204f8b154a892f6cde2bbb7b45fcb2123006547e3437'
APP = ROOT / 'TAG_ZS3085E_241230/application/bt_watch_no_psram'
UMA_SHA = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
PEER_ELF_SHA = '176548d953a85bd050e447b7ec4b4e06291d345a3267ee20b23a906bb0cb6502'
sys.path.insert(0, str(ROOT / 'tools'))
import flash_boards
from p4_prepare_recording import manifest


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_list(path, base, uma_prefix=False):
    items = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        expected, name = line.split('  ', 1)
        root = flash_boards.UMA_ROOT if uma_prefix and name.startswith('UMA/') else base
        relative = name[4:] if root == flash_boards.UMA_ROOT and uma_prefix else name
        target = (root / relative).resolve(strict=True)
        require(root in target.parents and name not in items and digest(target) == expected,
                'handover checksum mismatch: ' + name)
        items[name] = expected
    require(items, 'empty checksum list')
    return items


def peer():
    directory = flash_boards.UMA_ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.17/live'
    prefix = 'P4_V2_0_V2.0.17_DIAG_UMA503_R10_LIVE'
    package = directory / (prefix + '_APP_ONLY.zip')
    require(digest(directory / (prefix + '.elf')) == PEER_ELF_SHA, 'peer ELF mismatch')
    validator = flash_boards.load_uma(flash_boards.UMA_ROOT)
    app = validator.validate(package.read_bytes(), UMA_SHA)
    require(hashlib.sha256(app).hexdigest() ==
            'bdf9099ca9e56a1a6148bf099bfbfbb609fe2d1e71f5f3d7d28413a372219196', 'peer APP mismatch')


def members(path):
    data = path.read_bytes()
    flash_boards.verify_atf(data)
    result = {}
    for i in range(data[12]):
        name, offset, size = struct.unpack_from('<12s4xII', data, 32 + i * 32)
        result[name.rstrip(b'\0')] = data[offset:offset + size]
    return result


def history():
    require(digest(REF) == REF_SHA, 'historical ATS mismatch')
    members(REF)
    peer()
    clip = ROOT / '.local/p4_large_20261203/p4large35.m4a'
    require(digest(clip) == AUDIO_SHA and clip.stat().st_size == SIZE, 'controlled audio mismatch')
    run = OLD / 'L31_13'
    excerpt = run / 'tmp/L31_13_accept_20261228_220147_554988/COM4_excerpt.tsv'
    old_id = check_command(receipts(excerpt), False)
    require(manifest(clip, old_id, 181376, '2026-12-03T09:56:11Z', 4096) ==
            json.loads((run / 'p4217m.jsn').read_bytes()), 'historical manifest mismatch')
    print('L31_17 W52 + R10 ELF/APP_ONLY + L31_13 normal receipt + controlled input verified')
    with (BASE / 'V2.0.18/registration.csv').open(encoding='ascii', newline='') as stream:
        rounds = [r['round'] for r in csv.DictReader(stream)]
    require(rounds[:8] == ['L%d' % n for n in range(32, 40)], 'V218 registration changed')
    print('V218 registration:', ','.join(rounds), '(read-only snapshot)')
    scope = OLD / 'L31_04/tmp/P4_V2_0_V2.0.17_L31_04_R2_write-scope.log'
    require('[0x1ee000,0x1f0000)' in scope.read_text('utf8'), 'missing user NVRAM erase evidence')
    print('Historical writer erases nvram_user. Inspect actual old board and install path before release.')
    local_cli = flash_boards.ats.DEFAULT_FLASH_CLI
    require(digest(local_cli) == digest(flash_boards.ats.DEFAULT_ACTIONS_CLI), 'vendor CLI mismatch')
    print('Actions CLI SHA256', digest(local_cli), '(file only, cache access untested)')
    print('DESKTOP ONLY; this check does not allocate a round')


def bind(build, package, elf_sha, fw_sha):
    build, package = build.resolve(strict=True), package.resolve(strict=True)
    require(ROOT in build.parents and (ARC in package.parents or package.parent == build.parent),
            'expected current project and matching candidate output or stage archive')
    require(re.fullmatch(r'P4_V2_0_V2\.0\.20_.+ATS3085E.+KEEP_NOR\.fw', package.name),
            'incorrect release name')
    stage = build / '_firmware'
    elf = build / 'zephyr/zephyr.elf'
    official = ARC / 'offline'
    files = check_list(official / 'SHA256SUMS.txt', official)
    require(files.get(package.name) == fw_sha, 'package not registered by source session')
    check_list(official / 'source.sha256', ROOT)
    pair = check_list(official / 'pair.sha256', build.parent, uma_prefix=True)
    require(pair.get('w52/zephyr/zephyr.elf') == elf_sha and pair.get('peer/image/app.elf') == PEER_ELF_SHA,
            'incorrect registered ELF pair')
    require(digest(elf) == elf_sha and digest(package) == fw_sha, 'source-session hash mismatch')
    built_fw, = stage.glob('*.fw')
    require(digest(built_fw) == fw_sha and fw_sha != REF_SHA, 'staged package mismatch')
    cache = (build / 'CMakeCache.txt').read_text(encoding='utf8').splitlines()
    require('CMAKE_HOME_DIRECTORY:INTERNAL=' + APP.as_posix() in cache, 'wrong application root')
    for val, names in [('ON', 'V220_RECOVERY V217_LIVE V217 ATS_TLS W52_TRIM READER LOCAL_UPLOAD'),
                       ('OFF', 'V218_MEASURE V217_QUIET_TRACE LOCAL_FAULT_TEST R14_DIAG')]:
        for name in names.split():
            require(f'P4_{name}:BOOL={val}' in cache, 'unexpected profile ' + name)
    entries = json.loads((build / 'compile_commands.json').read_bytes())
    for name in ['p4_upload.c', 'p4_checkpoint.c', 'system_app_shell.c']:
        row, = [r for r in entries if Path(r['file']).resolve() == APP / 'src/main' / name]
        require('-DP4_V220_RECOVERY=1' in row['command'] and '-DP4_V217_LIVE=1' in row['command'],
                'wrong compile flags')
    binary = (build / 'zephyr/zephyr.bin').read_bytes()
    objcopy = Path('C:/Actions/ZEPHYR_SDK/1.10/gcc-arm-none-eabi-9-2020-q2-update-win32/bin/arm-none-eabi-objcopy.exe')
    with tempfile.TemporaryDirectory(dir=ARC) as tmp:
        rebuilt = Path(tmp) / 'from_elf.bin'
        subprocess.run([str(objcopy), '--gap-fill', '0xff', '--output-target=binary',
                        '--remove-section=.comment', '--remove-section=COMMON', '--remove-section=.eh_frame',
                        str(elf), str(rebuilt)], check=True)
        require(rebuilt.read_bytes() == binary, 'ELF does not produce candidate binary')
    for marker in (b'/NOR:/P4RECOV.LOG\0', b'P4_RECOVERY_HEAD\0', b'p4reconcile\0', b'--ats-tls\0'):
        require(marker in binary, 'missing production marker')
    packed = (stage / 'bin_orig/app.bin').read_bytes()
    require(len(binary) > 512 and binary[64:] == packed[64:len(binary)]
            and len(binary) <= len(packed) <= len(binary) + 512, 'packed app mismatch')
    original_fw, = (OLD_BUILD / '_firmware').glob('*.fw')
    require(digest(REF) == digest(original_fw) == REF_SHA, 'wrong reference package')
    old, new = members(REF), members(package)
    require(old.keys() == new.keys() and {k for k in old if old[k] != new[k]} == {b'upgrade.fw'},
            'unexpected ATF change')
    require(new[b'upgrade.fw'] == (stage / 'bin_orig/ATT/upgrade.fw').read_bytes(), 'upgrade member mismatch')
    version = '1.00_' + (stage / 'fw_build_time.bin').read_text().strip()
    require(re.fullmatch(flash_boards.VERSION, version), 'unknown firmware version')
    for name in ['firmware.xml', 'bin_orig/product.ini', 'bin_orig/fw_maker.cfg', 'bin_orig/bootloader.ini',
                 'bin_orig/config/defcfg.bin', 'bin_orig/config/syscfg.bin', 'bin_orig/config/usrcfg.bin',
                 'bin_orig/config/config.xml', 'bin_orig/nvram.bin', 'bin_orig/res.bin',
                 'bin_orig/fonts.bin', 'bin_orig/sdfs.bin', 'bin_orig/sdfs_k.bin']:
        data = (stage / name).read_bytes()
        if name == 'bin_orig/fw_maker.cfg':
            require(data.count(version.encode()) == 1, 'version missing from maker config')
            data = data.replace(version.encode(), b'1.00_2612282150')
        require(data == (OLD_BUILD / '_firmware' / name).read_bytes(), 'layout/config changed: ' + name)
    peer()
    print('CANDIDATE BINDING ONLY', version, 'ELF', elf_sha, 'FW', fw_sha)
    return version


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('history')
    p = sub.add_parser('bind')
    p.add_argument('build', type=Path)
    p.add_argument('package', type=Path)
    p.add_argument('elf_sha')
    p.add_argument('fw_sha')
    args = parser.parse_args()
    if args.command == 'history':
        history()
    else:
        bind(args.build, args.package, args.elf_sha, args.fw_sha)
