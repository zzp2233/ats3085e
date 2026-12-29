"""Read L45-L47 DL16 samples, replay L45 in R10 and verify W52 POST routing.

Only emits timing, checked offsets and classifications. Never prints frame bytes.
Run from the ATS root with Python 3.9, no devices or network are used.
"""
from argparse import ArgumentParser
from binascii import crc_hqx
from functools import lru_cache
from pathlib import Path
import re
from struct import unpack_from
from zipfile import ZipFile

from init_spi_replay import Host, Receiver, ROOT, PAD, b, capture, digest, rx

CHUNK = 8 * 1024 * 1024  # bits per channel segment in the DL16 archive
ORIGINAL = ROOT / '.local/v220/final'


def positions(value):
    while value:
        bit = value & -value
        yield bit.bit_length() - 1
        value ^= bit


def decode(archive):
    """Decode just the first three pairs after the first long CS-high interval."""
    rate = int(re.search(rb'SamplingFrequency=(\d+)', archive.read('channel.ini'))[1]) * 1000
    channels = {i: archive.read(f'{i}/channel.ini').splitlines() for i in range(1, 5)}
    assert [ch[0] for ch in channels.values()] == [b'PCM_DIM', b'PCM_SYNC', b'PCM_CLK', b'PCM_DOUT']

    @lru_cache(maxsize=16)
    def read(channel, j):
        group, bit = divmod(j, 64)
        flat, levels = map(int, channels[channel][group + 5].split(b','))
        if flat >> bit & 1:
            return -(levels >> bit & 1)
        return int.from_bytes(archive.read(f'{channel}/{group}-{bit}.bin'), 'little')

    def span(channel, start, end):
        j, offset = divmod(start, CHUNK)
        count = min(end - start, CHUNK - offset)
        value = (read(channel, j) >> offset) & ((1 << count) - 1)
        if start + count < end:
            value |= span(channel, start + count, end) << count
        return value

    def cs_edges():
        last = span(2, 0, 1)
        for i in range(0, int(channels[2][2]), CHUNK):
            data = read(2, i // CHUNK)
            count = min(int(channels[2][2]) - i, CHUNK)
            if data in (0, -1):
                if data & 1 != last:
                    yield i, data & 1
            else:
                changes = (data ^ (data << 1 | last)) & ((1 << count) - 1)
                for bit in positions(changes):
                    yield i + bit, (data >> bit) & 1
            last = (data >> (count - 1)) & 1

    frames = []
    previous = quiet = None
    for index, level in cs_edges():
        if not level:
            start = index
            if previous is not None and quiet is None and index - previous > 8 * rate:
                quiet = (index - previous) / rate
            continue
        previous = end = index
        if quiet is None:
            continue
        sclk = span(3, start, end)
        edges = list(positions(sclk & ~(sclk << 1 | span(3, start - 1, start))))
        assert len(edges) == 4096
        hz = round(rate * 4095 / (edges[-1] - edges[0]))

        def sample(channel):
            signal = span(channel, start, end)
            return bytes(sum(((signal >> k) & 1) << (7 - d)
                             for d, k in enumerate(edges[j:j + 8])) for j in range(0, 4096, 8))

        frames.append((hz, sample(1), sample(4)))
        if len(frames) == 6:
            return quiet, frames
    raise ValueError('missing post-quiet samples')


def valid(p):
    length, = unpack_from('<H', p, 14)
    return length <= 480 and crc_hqx(p[:16 + length], 65535) == int.from_bytes(p[-2:], 'little')


def offsets(frames):
    # Slot 1 has a reply preloaded by R10. Compare against it in the previous pair.
    # A sequence match does not establish the number of edges seen inside the SSP.
    ref = ''.join(f'{n:08b}' for i in (2, 3, 2) for n in frames[i][2])
    seen = ''.join(f'{n:08b}' for i in (4, 5) for n in frames[i][2])
    limits = ((4080, 4096), (4096, 4352), (8160, 8192))
    return [[shift for shift in range(-32, 33) if seen[a:z] == ref[a+shift:z+shift]]
            for a, z in limits]


def waves(logs):
    for number, shot, tid, hz in [(45, '1122', 971380035, 4000000),
                                  (46, '1143', 1998307469, 4000000),
                                  (47, '1204', 288202053, 2285714)]:
        path = logs / (shot + '.atkdl')
        with ZipFile(path) as archive:
            quiet, frames = decode(archive)
        assert all(abs(clock - hz) < 1000 and valid(tx) for clock, tx, _ in frames)
        assert [tx[2] for _, tx, _ in frames] == [4, 4, 4, 4, 5, 4]
        assert all(unpack_from('<I', tx, 4)[0] == tid for _, tx, _ in frames)
        checks = ''.join(str(int(valid(reply))) for _, _, reply in frames)
        assert checks == ('111100' if number == 45 else '111111')
        shifts = offsets(frames)
        if number == 45:
            assert frames[4][2][:510] == frames[2][2][:510]
            assert shifts == [[1], [1], [14]]
        else:
            assert shifts == [[0], [0], [0]]
        print(f'L{number} {shot} sha256={digest(path)} quiet={quiet:.8f}s '
              f'SCLK={frames[0][0]}Hz 4096x6 MOSI=111111 MISO={checks} offsets={shifts}')


class FieldReceiver(Receiver):
    """Execute the linked lc_fault, including its DMA mapping checks."""
    def __init__(self, elf, fields, partial=False):
        super().__init__(elf, partial=partial)
        self.cpu.mem_map(0xd4000000, 4096)
        self.cpu.mem_write(0xd40001f0, b.pack(fields['map60'], fields['map61']))
        self.cpu.mem_write(self.sym['ld_top'], b.pack(0x32cf8))

    def model_registers(self, cpu, pc, size, name):
        if name != 'lc_fault':
            super().model_registers(cpu, pc, size, name)


def r10(logs):
    peer = ORIGINAL / 'peer/image/app.elf'
    assert digest(peer) == '176548d953a85bd050e447b7ec4b4e06291d345a3267ee20b23a906bb0cb6502'
    uart = (logs / 'COM6_2026_12_29.11.20.16.377.txt').read_bytes()
    uart = uart.split(b'SPI HTTPS QUIET begin tid=971380035 finish=0 first=0')[1]
    assert b'P4R7 IDLE reject=partial_pair ret=-216 rx_rem=1 tx_rem=480' in uart
    trace = b' '.join(re.findall(rb'(?:SPI DMA FIRST_FAULT|SPI11 FIRST_DESC) (.+)', uart))
    fields = {k.decode(): int(v, 16) for k, v in re.findall(rb'(\w+)=([A-Fa-f0-9]{8})\b', trace)}
    keys = ('rxcsr txcsr rxcmd txcmd sta top fifo ien timeout rxsrc rxdst txsrc '
            'txdst map60 map61 rxnext txnext').split()
    assert set(keys) == fields.keys()
    board = FieldReceiver(peer, fields, partial=True)
    assert fields['rxnext'] == board.sym['lc_rx_desc'] + 64
    assert fields['txnext'] == board.sym['lc_tx_desc']
    assert fields['rxdst'] - board.sym['ld_rx'] - 64 == 512 - (fields['rxcmd'] & 8191) == 511
    assert fields['txsrc'] - board.sym['lc_tx1'] - 64 == 512 - (fields['txcmd'] & 8191) == 32

    # Supply the frozen snapshot, not a model of the electrical event that led to it.
    board.trace = b.pack(*(fields[k] for k in keys))
    clean = capture('http-post_20261228_215320_503098', False)
    before = board.edges
    assert board.receive(clean[:1023] + b'\0') == -216
    assert board.snapshots == 20 and board.rebuilds == 0 and board.edges == before
    assert board.cpu.mem_read(board.sym['lc_pair_first_seen'], 1) == b'\1'
    assert board.cpu.mem_read(board.word(rx.TRACE + 256), 13) == b'partial_pair\0'
    healthy = FieldReceiver(peer, fields)
    assert healthy.receive(clean) == 0
    print('R10 clean=0 L45 RX=512+511 TX next slot prefetch=32 '
          'partial_pair=-216 snapshots=20 READY_delta=0 rebuilds=0')


def legacy_put(board):
    ctx, spec, piece = b.BASE, b.ats.SPEC, b.BASE + 0x3000
    board.u.mem_write(ctx, bytes(512))
    board.u.mem_write(spec, b'PUT\nhttps://offline.invalid/test\n\0')
    board.u.mem_write(piece, bytes(512))
    board.u.mem_write(PAD, b.pack(0x3103))
    rc = board.call('p4_spi_request', ctx, spec, 0, piece, 8193, b.ats.OUTPUT,
                    5500, b.ats.RESULT, b.ats.RESULT+4)
    assert board.words_at(PAD, 1) == (0x3103,)
    assert board.calls == [(4000000, 0x3103)]
    return rc


def w52(candidate):
    old = ORIGINAL / 'w52/zephyr/zephyr.elf'
    assert digest(old) == '4c9fda55f3c72e24e7c9eab5433b368fbaeb5259daf86b658496ea3a35a78264'
    assert digest(candidate) != digest(old)
    for elf in (old, candidate):
        print('W52', 'candidate' if elf == candidate else 'installed', digest(elf))
        for explicit in (False, True):
            protected = explicit or elf == candidate
            expected = [(2300000, 0x1103)] if protected else [(4000000, 0x3103)]
            for rc in (0, -77, -110):
                board = Host(elf, rc)
                assert board.post(explicit, 0x3103) == (-1002 if rc else 0)
                assert board.calls == expected
            if protected:
                board = Host(elf, 0)
                assert board.post(explicit, 0x3100) == -1002 and not board.calls
            print('ATS_TLS' if explicit else 'LEGACY',
                  'POST', expected, 'return, mux policy, pad restoration, no resend PASS')
        for rc in (0, -77, -110):
            assert legacy_put(Host(elf, rc)) == (-1002 if rc else 0)
        print('LEGACY PUT 4000000Hz GPIO60=0x3103 return and no resend PASS')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    parser = ArgumentParser()
    parser.add_argument('candidate', type=Path, help='W52 LIVE zephyr.elf')
    parser.add_argument('--logs', type=Path, default=Path('C:/Users/PC/Documents/log/20261226'))
    args = parser.parse_args()
    waves(args.logs)
    r10(args.logs)
    w52(args.candidate.resolve())
    print('PASS offline only')
