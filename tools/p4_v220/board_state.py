"""Read and independently verify NOR records using the production debug shell."""
import re
import struct
import sys
import time

from board_prepare import ARC, ROOT, require

sys.path.insert(0, str(ROOT/'tools/p4_v218'))
from capture import Capture

HANDOVER = ARC.parent/'V2.0.18/HANDOVER_TO_V220.md'
PRIVATE = ARC/'tmp/private'
JOURNAL_LIMIT = 32 * 1024
# L201 has 199 committed 160-byte records. Allow four additional records
# per authorized transfer for the pilot and eight paired samples only.
P4_L207_L219_LIMIT = (199 + 9 * 4) * 160


def page(cap, address):
    # Background printk can interrupt a dump mid-line. Keep only intact rows
    # from this address, and require complete, identical pages in the two passes.
    rows = {}
    for _ in range(8):
        time.sleep(.02)
        idx = cap.send(4, f'dbg fread spi_flash {address:#x}'.encode())
        try:
            _, _, idx = cap.wait(4, idx, f'fread 512b: offset={address:#x}, buf='.encode(), 4)
        except TimeoutError:
            # The shell sometimes retains a partial command while busy with printk.
            cap.send(4, b'\x03')
            time.sleep(.2)
            continue
        try:
            _, _, end = cap.wait(4, idx, rb'(?:1f0:\s|uart:~\$)', 2)
        except TimeoutError:
            end = len(cap.lines)
        for line in cap.lines[idx:end]:
            if line.port != 4:
                continue
            m = re.fullmatch(rb'\s*([\da-f]{1,3}):\s+((?:[\da-f]{1,2}\s+){15}[\da-f]{1,2})\s*', line.data)
            if m:
                off = int(m[1], 16)
                chunk = bytes(int(n, 16) for n in m[2].split())
                require(off in range(0, 512, 16) and rows.get(off, chunk) == chunk, 'inconsistent dump row')
                rows[off] = chunk
        if len(rows) == 32:
            return b''.join(rows[k] for k in sorted(rows))
    raise ValueError('incomplete flash page')


def crc8(data):
    value = 0
    for b in data:
        value ^= b
        for _ in range(8):
            value = (value >> 1) ^ (0x8c if value & 1 else 0)
    return value


def valid_values(data):
    require(len(data) == 8192, 'unexpected user region length')
    active = [chunk for chunk in (data[:4096], data[4096:]) if chunk[:5] == b'NVSR\xff']
    require(len(active) == 1, 'user region must have one unambiguous active segment')
    seg, = active
    require(seg[5] == crc8(seg[6:16]) and seg[6] == 1 and seg[9:12] == b'\x10\x00\x10', 'segment header')
    offs = 16
    values = {}
    while offs < len(seg) and seg[offs] != 255:
        magic, state, crc, hashed, _, namesize, size = struct.unpack_from('<6BH', seg, offs)
        end = offs+8+namesize+size
        require(magic == 0x49 and state in (0xff, 0x5a) and end <= len(seg), 'item geometry')
        if state == 0xff:
            key = seg[offs+8:offs+8+namesize]
            require(key.endswith(b'\0') and key[:-1] not in values and
                    hashed == ((sum(key) & 255) ^ 0xa5) and crc == crc8(seg[offs+3:end]), 'item integrity')
            values[key[:-1]] = seg[offs+8+namesize:end]
        offs = (end+15)//16*16
    require(all(b == 255 for b in seg[offs:]), 'unexpected region tail')
    return values


def snapshot(cap, dest):
    def read():
        return b''.join(page(cap, addr) for addr in range(0x1ee000, 0x1f0000, 512))
    data = read()
    require(data == read(), 'user NVRAM changed across two complete reads')
    values = valid_values(data)
    with dest.open('xb') as fp:
        fp.write(data)
    require(dest.read_bytes() == data, 'backup reread mismatch')
    print('NVRAM readback=2 bytes=8192 valid_keys=%d checkpoint_head_bytes=%d' %
          (len(values), len(values.get(b'P4_RECOVERY_HEAD', b''))))
    return values


def journal(cap):
    """Read only the FAT16 directory, both chain entries and committed log bytes."""
    return _read_journal(cap, JOURNAL_LIMIT)


def network_journal(cap):
    """Bounded readback for L207 through L219 and subsequent restoration."""
    return _read_journal(cap, P4_L207_L219_LIMIT)


def _read_journal(cap, limit):
    return read_journal_sectors(_journal_sector_reader(cap), limit)


def _journal_sector_reader(cap):
    def sector(index):
        require(0 <= index < 8448, 'FAT16 sector out of range')
        return page(cap, 0xbe0000 + 512*index)
    return sector


def read_journal_sectors(sector, limit, *, reserve_bytes=None, manifest_count=0):
    """Read protected FAT16 bytes and optionally check space for network additions."""
    boot = sector(0)
    require(struct.unpack_from('<HBHBHHBH', boot, 11) == (512, 2, 2, 2, 512, 8448, 248, 17)
            and boot[39:43] == b'\x6f\0\0\0' and boot[-2:] == b'\x55\xaa', 'L40 FAT geometry')
    matches = []
    free_slots = 0
    directory_end = False
    for s in range(36, 68):
        data = sector(s)
        for p in range(0, 512, 32):
            directory_end |= data[p] == 0
            if directory_end or data[p] == 0xe5:
                free_slots += 1
            elif data[p:p+11] == b'P4RECOV LOG' and not data[p+11] & 0x18:
                matches.append(struct.unpack_from('<HI', data, p+26))
        if directory_end:
            free_slots += (67 - s) * 16
            break
    require(len(matches) == 1, 'missing or ambiguous journal')
    cluster, size = matches[0]
    # The protected series crossed 8 KiB at L67. Keep a bounded read and
    # retain the geometry, chain and dual-FAT validation below.
    require(0 < size <= limit, 'unexpected recovery journal size')
    result = bytearray()
    seen = set()
    while len(result) < size:
        require(2 <= cluster < 4192 and cluster not in seen, 'bad FAT16 chain')
        seen.add(cluster)
        first = 68+(cluster-2)*2
        result.extend(sector(first))
        if len(result) < size:
            result.extend(sector(first+1))
        index, off = divmod(cluster*2, 512)
        copies = [struct.unpack_from('<H', sector(base+index), off)[0] for base in (2, 19)]
        require(copies[0] == copies[1], 'FAT copies differ')
        cluster = copies[0]
    require(cluster >= 0xfff8, 'unexpected FAT16 continuation')
    if reserve_bytes is not None:
        require(size <= reserve_bytes <= limit and manifest_count >= 0, 'invalid journal reservation')
        require(free_slots >= manifest_count, 'insufficient FAT root slots')
        fat = [b''.join(sector(base + i) for i in range(17)) for base in (2, 19)]
        require(fat[0] == fat[1], 'FAT copies differ in capacity scan')
        free_clusters = sum(entry == 0 for (entry,) in struct.iter_unpack('<H', fat[0][4:4192*2]))
        needed = (reserve_bytes + 1023) // 1024 - len(seen) + manifest_count
        require(free_clusters >= needed, 'insufficient FAT data clusters')
    return bytes(result[:size])


def network_journal_preflight(cap, budget_bytes, manifest_count):
    """Reserve one root entry and one data cluster per 8.3 manifest (at most 1 KiB)."""
    return read_journal_sectors(_journal_sector_reader(cap), P4_L207_L219_LIMIT,
                                reserve_bytes=budget_bytes, manifest_count=manifest_count)
