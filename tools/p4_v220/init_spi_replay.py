"""Replay sanitized L31_16 POST captures and exercise the installed ARM code offline."""
import binascii
import hashlib
import io
from pathlib import Path
import re
import struct
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.17'
sys.path.insert(0, str(ARCHIVE / 'L31_07'))
import rx_boundary_model as rx  # installs the existing no-sockets audit hook

b = rx.business
v7 = rx.v7
PAD = 0x400680f0
WITNESS = 0xa35ce719


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture(folder, bad):
    base = ARCHIVE / 'L31_16'
    hashes = {}
    for line in (base / 'SHA256SUMS.txt').read_text().splitlines():
        checksum, name = line.split('  ', 1)
        hashes[name] = checksum

    def checked(name):
        path = base / 'tmp' / folder / name
        assert digest(path) == hashes[path.relative_to(base).as_posix()]
        return path.read_bytes()

    host, peer = checked('COM4.tsv'), checked('COM6.tsv')
    flow = [(int(op), int(half), int(wait)) for op, half, wait in re.findall(
        rb'QT E \d+ cmd=(\d+) half=(\d+) wait_us=(\d+)', host)]
    finish = next(i for i, event in enumerate(flow) if event[:2] == (5, 0))
    assert [event[:2] for event in flow[finish-2:finish+2]] == [(3, 0), (4, 1), (5, 0), (4, 1)]
    assert flow[finish][2] >= 9000000 and flow[finish+1][2] == 0
    host_rc = -77 if bad else 0
    peer_rc = -217 if bad else 0
    assert re.search(rb'QT RESULT tid=\d+ hold_ms=9230 groups=\d+ crc=2f3d2305 samples=2 ret='
                     + str(host_rc).encode() + rb'\s', host)
    assert re.search(rb'Q217 BEGIN tid=\d+ slot=1 scale=1 rc=' + str(peer_rc).encode() + rb'\s', peer)
    assert re.search(rb'SPI HTTPS QUIET end status=0 ticks=185[12]\s.*?'
                     rb'SPI QUIET REARM ret=0 count=\d+ slot=1', peer, re.S)
    assert (b'sent=277 http=200 bytes=4 error=0' in peer) == (not bad)
    assert b'0000000d' in checked('clock.txt') and b'00003103' in checked('mosi_after.txt')
    pair = checked('ATS_TX.bin')
    assert pair == checked('UMA_RX.bin') and checked('ATS_RX.bin') == checked('UMA_TX.bin')
    assert len(pair) == 1024
    for slot, op, size in [(pair[:512], 5, 4), (pair[512:], 4, 0)]:
        assert slot[0] == 0xac and slot[2] == op and int.from_bytes(slot[14:16], 'little') == size
        assert int.from_bytes(slot[510:], 'little') == binascii.crc_hqx(slot[:16+size], 65535)
        assert int.from_bytes(slot[504:508], 'little') == WITNESS ^ int(bad and op == 5)
    return pair


class Receiver(rx.Receiver):
    """Replay the L31_16 narrow DMA layout at a full or partial ring boundary."""
    def __init__(self, elf, partial=False):
        self.partial = partial
        with patch.object(rx, 'ELF', elf):
            super().__init__()
        self.cpu.mem_write(self.sym['ld_owned'], b.pack(1))
        # lc_slot=1 after BOOT. On full return the receiver is back at 1.
        # For a partial return slot 1 finished but only one byte of slot 0 arrived.
        self.snapshots = 0
        current = 0 if partial else 1
        moved = 1 if partial else 0
        source = self.sym[('ld_tx', 'lc_tx1')[current]] + 64
        dest = self.sym[('ld_rx', 'lc_rx1')[current]] + 64
        for slot in (0, 1):
            self.cpu.mem_write(self.sym['lc_rx_desc'] + 64*slot + 12, b.pack(0x60014200))
            self.cpu.mem_write(self.sym['lc_tx_desc'] + 64*slot + 12, b.pack(0x90014200))
        self.trace = b.pack(0x80000200, 0x80000000, 0x60014200-moved, 0x900141e8,
                            0x000f8c48, 0x00032cf9, 0x00020df6, 0x30, 0x400,
                            0xd401c010, dest+moved, source+24, 0xd401c010, 0x9e, 0x9d,
                            self.sym['lc_rx_desc']+64*(1-current),
                            self.sym['lc_tx_desc']+64*(1-current))

    def hook(self, cpu, pc, size, name):
        if name == 'lc_stable_boundary' and hasattr(self, 'trace'):
            return  # Run both register reads and comparisons in the pinned receiver.
        super().hook(cpu, pc, size, name)

    def model_registers(self, cpu, pc, size, name):
        if name == 'lc_snapshot':
            self.snapshots += 1
            self.tick += int(self.partial)
            cpu.mem_write(cpu.reg_read(v7.R), self.trace)
            cpu.reg_write(v7.PC, cpu.reg_read(v7.LR))
        elif name != 'lc_boundary':
            super().model_registers(cpu, pc, size, name)


def receiver_cases(elf, clean, bad):
    second = clean[512:]
    lags = [n for n in range(17)
            if ((int.from_bytes(second, 'big') >> n).to_bytes(512, 'big')[504:508]
                == bytes.fromhex('0679d728'))]
    assert lags == [2]
    # Only the witness is constrained by the field report. Vary only those bytes.
    shifted = clean[:1016] + bytes.fromhex('0679d728') + clean[1020:]
    for label, pair, expected, rebuilds in [
            ('clean', clean, 0, 0), ('injected bit', bad, 2, 1),
            ('second witness lag 2', shifted, 2, 1),
            ('second slot stalled', clean[:513] + bytes(511), -216, 0)]:
        board = Receiver(elf, partial=expected == -216)
        result = board.receive(pair)
        assert (result, board.rebuilds) == (expected, rebuilds)
        if rebuilds:
            fault = bytes(board.cpu.mem_read(rx.FAULT, 1400))
            assert struct.pack('<i', -217) in fault[:48] and pair[512:] + pair[:512] in fault
        if expected == -216:
            reason = board.word(rx.TRACE + 256)
            assert board.cpu.mem_read(reason, 13) == b'partial_pair\0'
            assert board.snapshots == 20
            assert board.cpu.mem_read(board.sym['lc_pair_first_seen'], 1) == b'\x01'
        print(label, 'lc_receive', result, 'rebuilds', rebuilds)


class Host(b.ats.Device):
    """Execute p4_spi_request, replacing only the transfer, shell and SDK boundaries."""
    def __init__(self, elf, transfer_rc):
        super().__init__(elf, SimpleNamespace(stdout=io.BytesIO(bytes(8))))
        self.transfer_rc = transfer_rc
        self.calls = []
        self.u.mem_map(PAD & ~4095, 4096)
        for name in ('sfile_run_context', 'shell_fprintf', 'p4_spi_stack.isra.0'):
            pc = self.s[name]
            self.u.hook_add(b.ats.UC_HOOK_CODE, self.boundary, name, begin=pc, end=pc)

    def boundary(self, u, pc, size, name):
        rc = 0
        if name == 'sfile_run_context':
            hz, = self.words_at(u.reg_read(b.UC_ARM_REG_SP), 1)
            pad, = self.words_at(PAD, 1)
            self.calls.append((hz, pad))
            rc = self.transfer_rc
            if not rc:
                # Layout from these two pinned W52 ELFs. Supply a complete synthetic response.
                u.mem_write(b.BASE + 74, struct.pack('<HH', 200, 4))
                u.mem_write(b.BASE + 88, b'\x01')
                u.mem_write(b.BASE + 20, b.pack(4))
                u.mem_write(b.ats.OUTPUT, b'TEST')
        u.reg_write(b.R[0], rc & 0xffffffff)
        u.reg_write(b.UC_ARM_REG_PC, u.reg_read(b.UC_ARM_REG_LR))

    def post(self, explicit, original):
        ctx, spec, body = b.BASE, b.ats.SPEC, b.BASE + 0x3000
        self.u.mem_write(ctx, bytes(512))
        self.u.mem_write(ctx + 5, bytes([explicit]))
        self.u.mem_write(spec, b'POST\nhttps://offline.invalid/fixture\n\0')
        self.u.mem_write(body, bytes(i*29 & 255 for i in range(277)))
        self.u.mem_write(PAD, b.pack(original))
        result = self.call('p4_spi_request', ctx, spec, body, 0, 277, b.ats.OUTPUT, 64,
                           b.ats.RESULT, b.ats.RESULT+4)
        assert self.words_at(PAD, 1) == (original,)
        return result


def main():
    clean = capture('http-post_20261228_215320_503098', False)
    bad = capture('http-post-bad_20261228_215344_819659', True)
    for stage, host, host_hash, peer, peer_hash in [
            ('V218', ROOT/'.local/v218/uart/w52/zephyr/zephyr.elf',
             '353baa376d27d4ddf29411bbbbf5ff13fc7f2abfba08de908b3060d8ff2db1c7',
             b.UMA/'.local/v218/timing/image/app.elf',
             'e8c9b9047b37450a4864be6dd27573437adffa3538ae87568ff4c84015e035c3'),
            ('V220', ROOT/'.local/v220/final/w52/zephyr/zephyr.elf',
             '4c9fda55f3c72e24e7c9eab5433b368fbaeb5259daf86b658496ea3a35a78264',
             ROOT/'.local/v220/final/peer/image/app.elf',
             '176548d953a85bd050e447b7ec4b4e06291d345a3267ee20b23a906bb0cb6502')]:
        assert digest(host) == host_hash and digest(peer) == peer_hash
        print(stage, 'installed ELF hashes verified')
        receiver_cases(peer, clean, bad)
        for explicit in (False, True):
            for rc in (0, -77, -110):
                board = Host(host, rc)
                assert board.post(explicit, 0x3103) == (-1002 if rc else 0)
                assert board.calls == ([(2300000, 0x1103)] if explicit else [(4000000, 0x3103)])
        board = Host(host, 0)
        assert board.post(True, 0x3100) == -1002 and not board.calls
        print('W52 both POST profiles, transfer errors, pad restoration and mux refusal PASS')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    main()
