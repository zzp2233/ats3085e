"""Assess packed-slot capacity on real offline ARM replies. No DMA or board emulation."""
import argparse
from binascii import crc_hqx
from pathlib import Path
import struct

import compare


PREFIX = 128  # L27 ACK_AT, in wire bytes
CHUNK = 352
SLOT = 512
HEADER = struct.Struct('<6I')
assert PREFIX*2 >= 128 and (PREFIX*2) % 64 == 0
assert PREFIX + HEADER.size + CHUNK + 2 <= SLOT


def segment(gen, seq, index, payload):
    body = HEADER.pack(0x2190001, gen, seq, index, 3, len(payload)) + payload
    return bytes([0xa5])*PREFIX + (body + struct.pack('<H', crc_hqx(body, 65535))).ljust(SLOT-PREFIX, b'\0')


def collect(gen, seq, slots):
    if len(slots) != 3:
        raise ValueError('missing fragment')
    result = bytearray()
    for i, raw in enumerate(slots):
        n = min(CHUNK, 1024 - len(result))
        data = raw[PREFIX+HEADER.size:PREFIX+HEADER.size+n]
        if raw != segment(gen, seq, i, data):
            raise ValueError('bad fragment')
        result.extend(data)
    if len(result) != 1024 or result[:512] != result[512:]:
        raise ValueError('bad reply pair')
    return bytes(result)


def negative():
    gen, seq = 217, 42
    payload = bytes(range(256))*4
    a, b, c = [segment(gen, seq, i, payload[i*CHUNK:(i+1)*CHUNK]) for i in range(3)]
    assert collect(gen, seq, [a,b,c]) == payload
    wrong = payload[704:-1] + b'\0'
    for label, trial in [('short', [a,b]), ('swapped', [b,a,c]), ('repeated', [a,b,b]),
                         ('previous', [a,b,segment(gen, seq-1, 2, payload[704:])]),
                         ('crc', [a,b,c[:177]+bytes([c[177]^1])+c[178:]]),
                         ('cache mismatch', [a,b,segment(gen,seq,2,wrong)])]:
        try:
            collect(gen, seq, trial)
        except ValueError:
            print('PASS rejected', label)
        else:
            raise AssertionError(label)


class Capture(compare.Trial):
    def begin(self):
        self.runs = self.measured = 0
        self.in_arm = False
        super().begin()

    def dispatch(self, pair, slots=None):
        ret = super().dispatch(pair, slots)
        if slots is None:
            self.in_arm = False
            return ret
        assert len(slots) == 5120 and self.first_slot and self.reply
        data = self.first_slot + self.reply
        gen, seq = struct.unpack_from('<II', data, 4)
        parts = [segment(gen,seq,i,data[i*CHUNK:(i+1)*CHUNK]) for i in range(3)]
        assert collect(gen,seq,parts) == data
        self.runs += not self.in_arm
        self.in_arm = True
        self.measured += 1
        return ret

    def report(self):
        result = super().report()
        assert self.measured == result['arms']
        # Each consecutive ARM run: retain the initial compound PAIR, then use
        # 10 payload + 3 response slots per ARM, plus one packed decision
        # slot per ARM to carry the next compound request or terminate.
        # Retain one ordinary drain PAIR on exit. No change to POLL/control.
        pairs = result['pairs'] - self.measured*2 + self.runs*2
        packed_frames = self.measured*14
        print('MODEL ONLY consecutive ARM runs', self.runs, 'arms',self.measured,
              'replies checked',self.measured*2, 'proposed switches', self.runs*2,
              'old switches', self.measured*2, 'shift_us', pairs*2048+packed_frames*512,
              'nominal reset ticks',self.runs*4)
        return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('--peer-root', type=Path)
    cli.add_argument('--pressure', action='store_true')
    args = cli.parse_args()
    if not __debug__:
        cli.error('assertions required')
    negative()
    compare.Trial = Capture
    args.profiles, args.test = ['dual'], 'full'
    args.offline = True
    args.full_writes = args.reply_eof = not args.pressure
    compare.run(args.output.resolve(), args)
