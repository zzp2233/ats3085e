"""Verify the exact L40 manufacturer-produced KEEP_USER_DATA overlay offline."""
import json
import re
from zlib import crc32

from board_evidence import require, sha
from board_ota import ELF_SHA, FW, FW_SHA, audit
from board_prepare import ROOT, digest, flash_boards, members
from board_stage import LOCAL, MANIFEST, MANIFEST_SHA, ROUND
from board_state import valid_values

PROOF = ROOT / '.local/v220/vendor-proof'
NAME = 'P4_V2_0_V2.0.20_L40_DIAG_ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw'
PACKAGE_SHA = 'b5043ecf7651fba99c934d9912d6316c84c4ab3138729382ac9fab669237003b'
# Frozen manufacturer PRODUCT_CONFIG output. Fonts are supplied by the ATF.
DIGESTS = {
    0x000000: '2679972dd33f4a80a16d2f2581c507ea30ba7e9ff64527afa691e5ea38a4f38e',
    0x001000: 'f1f8e5cb0e2ae87b3a47fe253bc32560eed01cf0eafb318777e1ec07dce0dabb',
    0x004000: 'ceb0c0bd0cc449e84c8b9754e19fb5a9c4f8b68e981648c6d5a2372c9e9dc61d',
    0x024000: '03b5cbfb25d73d2427e3a825eec7dd60bae3b061f2f6a60fb5ca490aecd8fba6',
    0x1db000: 'fc088ff0e258edc62d0e987214b347375354a6c41a84d0036a4817c4d3592040',
    0x1eb000: 'db22bde0247843d89df902edd6422f6d7fad6d0c62d47b80eb31682a5fbfc5d7',
    0x200000: '83e32949c2b142f5fce2e213d6c8242035521b8141b84280d063434645538c5e',
    0x400000: '9e48cfa074c4ca7f98a660d198fd531425ab6918a49a837a7869f3e978357080',
    0xa40000: '126bdfad9bc0d2af970689373d851941237315abb951a3447b251bd279fed6a3',
}


def payloads():
    from board_accept import config_values, sdfs_files

    require(digest(ROUND/NAME) == digest(PROOF/NAME) == PACKAGE_SHA, 'wrong L40 manufacturer package')
    mother, = FW.glob('*.fw')
    require(digest(mother) == FW_SHA, 'wrong original package')
    original, variant = members(mother), members(ROUND/NAME)
    require(original.keys() == variant.keys() and
            {k for k in original if original[k] != variant[k]} == {b'upgrade.fw'}, 'ATF member delta')
    result = {}
    for address, expected in DIGESTS.items():
        suffix = f'{address:06x}.bin'
        control = (PROOF/('control-'+suffix)).read_bytes()
        data = (PROOF/('evaluated-'+suffix)).read_bytes()
        if address == 0x1db000:
            old, new = sdfs_files(control), sdfs_files(data)
            canonical = sdfs_files((FW/'ota_firmware/sdfs.bin').read_bytes())
            require(old == canonical and old.keys() == new.keys() and
                    {k for k in old if old[k] != new[k]} == {b'usrcfg.bin'}, 'SDFS member delta')
            require(not config_values(old[b'usrcfg.bin']) and config_values(new[b'usrcfg.bin']) == {(3, 0): 1}
                    and new[b'usrcfg.bin'] == (PROOF/'keep-override.bin').read_bytes(), 'unexpected override')
            defaults = config_values(new[b'defcfg.bin'])
            require([defaults[3, i] for i in range(3)] == [0, 1, 0], 'default factory policy')
        else:
            require(data == control, 'unrelated manufacturer payload changed')
        if address == 0x400000:
            require(not data, 'unexpected inline font data')
            data = variant[b'fonts.bin']
        require(sha(data).hex() == expected, f'frozen payload mismatch at {address:#x}')
        result[address] = data
    require(result[0x24000] == (FW/'bin_orig/app.bin').read_bytes() + (FW/'bin/ksdfs.bin').read_bytes()
            == (FW/'ota_firmware/app.bin').read_bytes(), 'source-session APP differs')
    return result


def check_writer(log, images):
    flash_boards.verify_ats_log(log, '1.00_2612282347')
    ats = flash_boards.ats
    body = log[ats.ADFU_BANNER.search(log).end():].split(ats.WRITE_TERMINAL, 1)[0]
    expected = [(b'erase', 0, 0x4000)]
    for address in [a for a in images if a] + [0]:
        size = len(images[address])
        expected.append((b'erase', address, size))
        for off in range(0, size, 0x100000):
            expected.append((b'write', address+off, min(size-off, 0x100000)))
    actual = [(op, int(a, 16), int(n, 16)) for op, a, n in
              re.findall(rb'(erase|write) start ([0-9a-fA-F]+), size ([0-9a-fA-F]+)', body)]
    require(actual == expected, 'actual erase/write extent or order differs')
    checks = {int(a, 16): (int(n, 16), int(src, 16), int(dst, 16))
              for a, n, src, dst in ats.DEVICE_CRC.findall(body)}
    require(checks == {a: (len(d), crc32(d), crc32(d)) for a, d in images.items() if a},
            'device readback CRC/length differs from frozen bytes')


def installation(images):
    # Called after the bench owner has read the explicit release and verified success.
    handover = ROUND/'VENDOR_RESULT.md'
    require(handover.is_file() and digest(handover) ==
            '29ae140ad4b9fd07667da3952e3439b90bb6146caadb0efc20c02079ec526e3c',
            'L40 vendor release differs from the reviewed explicit handback')
    receipt = LOCAL/'vendor-final'
    check_writer((receipt/'COM4.log').read_bytes(), images)
    require((ROUND/'vendor-write.pass').read_text().strip() == PACKAGE_SHA, 'actual writer package')
    originals = json.loads((LOCAL/'nor.json').read_bytes())
    from board_install import inventory
    require(originals == inventory(LOCAL/'nor-before') and
            json.loads((receipt/'post-flash-fat.json').read_bytes()) == {**originals, MANIFEST.name: MANIFEST_SHA},
            'original FAT or delivered manifest differs')
    values = valid_values((LOCAL/'user-before.bin').read_bytes())
    for name in ('user-immediate-before.bin', 'user-final.bin'):
        require(valid_values((receipt/name).read_bytes()) == values, 'effective user values changed')
    for name in ('factory-ro.bin', 'factory-rw.bin'):
        require((receipt/name).read_bytes() == (LOCAL/name).read_bytes(), 'factory bytes changed')
    return dict(package=PACKAGE_SHA, original=FW_SHA, elf=ELF_SHA, vendor_result=digest(handover),
                writer=digest(receipt/'COM4.log'), fat=digest(receipt/'post-flash-fat.json'),
                user_after=digest(receipt/'user-final.bin'), mode='vendor-adfu-keep-user',
                images={f'{a:06x}': sha(d).hex() for a, d in images.items()})


if __name__ == '__main__':
    audit()
    for address, data in payloads().items():
        print(f'{address:06x} {len(data):7d} {sha(data).hex()}')
