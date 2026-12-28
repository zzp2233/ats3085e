"""Audit the final official W52 file OTA without accessing a device."""
import lzma
import struct
import xml.etree.ElementTree as ET
from zlib import crc32

from board_prepare import ARC, ROOT, bind, digest, require

BUILD = ROOT / '.local/v220/final/w52'
FW = BUILD / '_firmware'
IMAGE = FW / 'ota_firmware.bin'
OTA_SHA = 'c79b541e11bb2acb530b6871e56a51a7bc2f35ce48173d43cb748522414c52d9'
ELF_SHA = '4c9fda55f3c72e24e7c9eab5433b368fbaeb5259daf86b658496ea3a35a78264'
FW_SHA = 'b175a1a723467dcd1b1ab9ff9e11b661c053487445e238014b39d10531ddf6fc'
BOARD = 'ats3085e_dev_watch_ext_nor'
BOARD_DIR = ROOT / 'TAG_ZS3085E_241230/zephyr/boards/arm' / BOARD
TARGETS = {'TEMP.bin': ('TEMP', 'fw0_temp', 254, 0xac0000, 0xbd0000),
           'app.bin': ('SYSTEM', 'fw0_sys', 4, 0x24000, 0x1c9000),
           'sdfs.bin': ('DATA', 'fw0_sdfs', 5, 0x1db000, 0x1eb000)}


def unpack(data, names, layout, version):
    magic, hcrc, fmt, hdr, count, flags, directory, start, end, crc = struct.unpack_from('<4sI6H2I', data)
    require((magic, fmt, hdr, count, flags, directory, start, end) ==
            (b'AOTA', 0x100, 1024, len(names)+1, 0, 512, 1024, len(data)), 'AOTA header')
    require(crc32(data[8:start]) == hcrc and crc32(data[start:]) == crc, 'AOTA CRC')
    files = {}
    pos = start
    for i in range(count):
        name, offset, size, check = struct.unpack_from('<12s4xII4xI', data, directory+32*i)
        name = name.rstrip(b'\0').decode('ascii')
        chunk = data[offset:offset+size]
        require(offset == pos and len(chunk) == size and name not in files and crc32(chunk) == check, 'AOTA member')
        pos += (size+511)//512*512
        files[name] = chunk
    require(pos == end and set(files) == set(names) | {'ota.xml'}, 'AOTA directory')
    manifest = ET.fromstring(files.pop('ota.xml'))
    ver = manifest.find('firmware_version')
    require(ver.findtext('version_name') == version and ver.findtext('board_name') == BOARD and
            all(int(ver.findtext(k), 0) == 0x10000 for k in ('version_code', 'version_res')), 'OTA version')
    parts = manifest.findall('partitions/partition')
    require(len(parts) == len(names) == int(manifest.findtext('partitions/partitionsNum')) and
            {p.findtext('file_name') for p in parts} == set(names), 'OTA partition list')
    for part in parts:
        name = part.findtext('file_name')
        kind, label, ident, lo, hi = TARGETS[name]
        ref = layout[label]
        for node in (part, ref):
            require((node.findtext('type'), node.findtext('name'), int(node.findtext('file_id')),
                     int(node.findtext('storage_id'))) == (kind, label, ident, 0), 'storage identity')
        require(int(ref.findtext('address'), 0) == int(ref.findtext('file_address'), 0) == lo and
                int(ref.findtext('size'), 0) == hi-lo, 'partition range')
        require(len(files[name]) == int(part.findtext('file_size'), 0) == int(part.findtext('orig_size'), 0)
                <= hi-lo and crc32(files[name]) == int(part.findtext('checksum'), 0), 'manifest size/CRC')
        print(f'{name} id={ident} storage=0 partition=[{lo:#x},{hi:#x}) payload={len(files[name])}')
    return files


def audit():
    package = ARC / 'offline/P4_V2_0_V2.0.20_RC_ATS3085E_W52_KEEP_NOR.fw'
    version = bind(BUILD, package, ELF_SHA, FW_SHA)
    require(digest(IMAGE) == OTA_SHA, 'final OTA digest')
    current = ROOT / '.local/v218/uart/w52/_firmware'
    def partitions(root):
        return {p.findtext('name'): p for p in ET.parse(root / 'firmware.xml').findall('.//partition')}
    layout = partitions(FW)
    require({k: ET.tostring(v) for k, v in layout.items()} ==
            {k: ET.tostring(v) for k, v in partitions(current).items()}, 'current layout mismatch')
    temp = unpack(IMAGE.read_bytes(), ['TEMP.bin'], layout, version)['TEMP.bin']
    sdk_loader = (BOARD_DIR/'ota_app.bin').read_bytes()
    loader = (FW/'bin/ota_app.bin').read_bytes()
    require(loader[64:len(sdk_loader)] == sdk_loader[64:] and
            temp == (FW/'ota_firmware/TEMP.bin').read_bytes() and temp.startswith(loader) and
            loader == (current/'bin/ota_app.bin').read_bytes(), 'SDK loader mismatch')
    offset = len(loader)
    inner = bytearray()
    while offset < len(temp):
        magic, header, size, raw = struct.unpack_from('<4I', temp, offset)
        require((magic, header) == (0x414d5a4c, 16) and 0 < raw <= 32768, 'LZMA header')
        offset += header
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        block = decoder.decompress(temp[offset:offset+size], max_length=raw+1)
        require(len(block) == raw and decoder.eof and not decoder.unused_data, 'XZ data')
        inner.extend(block)
        offset += size
    require(offset == len(temp), 'XZ end')
    files = unpack(inner, ['app.bin', 'sdfs.bin'], layout, version)
    require(files['app.bin'] == (FW/'bin/app.bin').read_bytes() + (FW/'bin/ksdfs.bin').read_bytes() and
            files['sdfs.bin'] == (FW/'bin/sdfs.bin').read_bytes(), 'OTA build payload mismatch')
    print('OTA payload PASS', version, OTA_SHA)


if __name__ == '__main__':
    audit()
