"""L226 registration for the reviewed L225/R3 protected pair."""
import json
import re

import net_protection as guard
from flash_boards import load_uma, verify_atf

ARCHIVE = guard.ARC / 'V2.0.24/L226'
L225 = ARCHIVE.with_name('L225')
R3 = L225 / 'R3'
TAG = 'P4_V2_0_R3_V2.0.24_L225_DIAG_'
PAIR = ('deb86fb4aac9f280ceea15290a3db8089238389fc532f97caf6a1753be372ff3',
        '309f8370ee2e8a360bf298c07e977f8af6c569b907150ab4b1fa345ad70e4cf6')
PLAN_SHA = '7ddbe8692f2eebf3b07160ac4a50023d4e1ef76174bab05db7df4fd2711ea240'
APP_SHA = '2570e42dd2ec8961f3c7d754fa5dd47618af64d4effd47f4d383f7388de7c29f'
VERSION = '1.00_2612302254'
READBACK_REFS = {0x24000: 'ota_firmware/app.bin', 0x1000: 'bin/param.bin'}


def write_spans(plan, fonts_size):
    guard.require(plan['flags'] == [True, True, False] and ['sinit', '0'] in plan['commands'],
                  'R3 ATS protection flags')
    spans = []
    for operation, *args in plan['commands']:
        guard.require(operation.strip() in {'adfu_switch', 'baudrate', 'disconnect', 'payload',
                                          'serase', 'sinit', 'swrite', 'verify_fw'}, 'unexpected ATS command')
        if operation not in ('serase', 'swrite'):
            continue
        address = int(args[0], 0)
        size = plan['write_sizes'][str(address)] if operation == 'swrite' else int(args[1], 0)
        if address == 0x400000 and size == 0:
            size = fonts_size
        end = address + size
        guard.require(0 <= address < end <= 0xbe0000 and (end <= 0x1ec000 or address >= 0x1f0000),
                      'R3 ATS write intersects protected storage')
        chunk = min(size, 0x100000) if operation == 'swrite' else size
        spans.extend(['write' if operation == 'swrite' else 'erase', start, min(chunk, end - start)]
                     for start in range(address, end, chunk))
    guard.require(len(spans) == 26, 'expected 26 R3 ATS operations')
    return spans


def r3_ref():
    package = R3 / (TAG + 'ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw')
    zipped = R3 / 'uma' / (TAG + 'UMA503_R10_APP_ONLY.zip')
    fw = L225 / 'tmp/ats-r3/_firmware'
    raw = package.read_bytes()
    guard.require(guard.sha(raw) == PAIR[0] and (fw / 'fw_build_time.bin').read_bytes().rstrip(bytes((0, 10, 13))) == VERSION[5:].encode(),
                  'R3 ATS digest or build version')
    verify_atf(raw)
    import struct
    sizes = {raw[i:i+12].rstrip(b'\0'): struct.unpack_from('<I', raw, i+20)[0]
             for i in range(32, 32 + 32 * raw[12], 32)}
    guard.require(sizes[b'fonts.bin'] == 6254912, 'R3 font span differs from ATS receipt validator')
    plan_raw = (R3 / 'ats-write-plan.json').read_bytes()
    guard.require(guard.sha(plan_raw) == PLAN_SHA, 'R3 vendor plan digest')
    plan = json.loads(plan_raw)
    spans = write_spans(plan, sizes[b'fonts.bin'])
    writes = {int(row[1], 0): row[3] for row in plan['commands'] if row[0] == 'swrite'}
    for address, path in READBACK_REFS.items():
        guard.require(guard.digest(fw / path) == writes[address] and
                      (fw / path).stat().st_size == plan['write_sizes'][str(address)], 'R3 ATS readback reference')
    uma = load_uma(guard.UMA)
    app = uma.validate(zipped.read_bytes(), PAIR[1])
    guard.require(guard.sha(app) == APP_SHA and b'L225 UMA run=' in app and
                  all(marker in app for marker in guard.audit.UMA_MARKERS), 'R3 UMA APP digest or markers')
    return dict(pair=PAIR, package=package, zip=zipped, fw=fw, version=VERSION, plan=plan,
                spans=spans, markers=guard.audit.UMA_MARKERS)
