"""Run compact response decoders in a keyless ARM ELF with synthetic inputs."""
import argparse
from binascii import crc_hqx
import io
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v212'))
from offline import BASE, Device, pack

GEN, SEQ, SLOT = 0x9e3779b8, 2, 1
PAIR = 0x6177876c
REQUEST = [PAIR,209,1,GEN,SLOT,SEQ,99,0,0,4637,2,0,0,0,0]


def frame(op, body):
    buf = bytearray(512)
    struct.pack_into('<BBBBIIHH',buf,0,0xca,1,op,0,GEN,SEQ,SLOT,len(body))
    buf[16:16+len(body)] = body
    struct.pack_into('<I',buf,504,0xa35ce719)
    struct.pack_into('<H',buf,510,crc_hqx(buf[:16+len(body)],65535))
    return buf


def example(index, value):
    buf = frame(107,pack(PAIR ^ SEQ ^ GEN))
    parts = pack(0x02190001,GEN,SEQ,index,0,value)+bytes(min(value,352))
    buf[128:128+len(parts)] = parts
    struct.pack_into('<H',buf,128+len(parts),crc_hqx(parts,65535))
    return buf


def run(root):
    folder = root/'model'
    cache = set((folder/'CMakeCache.txt').read_text('utf8').splitlines())
    assert {'P4_V219_COMPACT:BOOL=ON','P4_V219_RING_MODEL:BOOL=ON','P4_V217_LIVE:BOOL=OFF'} <= cache
    assert not list(folder.rglob('p4_local_key.h'))
    d = Device(folder/'zephyr/zephyr.elf', SimpleNamespace(stdout=io.BytesIO(bytes(8))))
    source, target, q = BASE+0x2000, BASE+0x3000, BASE+0x4000
    assert 'p4_local_key' not in d.s
    assert d.sizes['job'] == 0x2744 and d.sizes['arena'] == 49160 and d.sizes['put_stack'] == 10240
    d.u.mem_write(q,pack(*REQUEST))
    d.u.mem_write(d.s['first_seq'],pack(SEQ))
    values = REQUEST[:7] + [4637,4637,0,9600,0,0,1,0,1023] + [0]*10
    original = frame(106,pack(*values)+bytes(360))
    d.u.mem_write(source,bytes(original[:120]+original[504:]))
    d.u.mem_write(target,b'\xa5'*512)
    d.call('expand219',target,source)
    assert d.u.mem_read(target,512) == original
    assert not d.call('reply219',target,q,1)
    for offset in (0,2,4,8,12,14,16,42,119,120,479,504,507,510,511):
        damaged = original.copy()
        damaged[offset] ^= 1
        d.u.mem_write(target,bytes(damaged))
        assert d.call('reply219',target,q,1), offset
    for field in (*range(7),12,13,14,15,23,25):
        mutated = values.copy()
        mutated[field] ^= 2
        d.u.mem_write(target,bytes(frame(106,pack(*mutated)+bytes(360))))
        assert d.call('reply219',target,q,1), field
    for n in (1,359,360,361):
        mutated = values.copy()
        mutated[12] = n
        d.u.mem_write(target,bytes(frame(106,pack(*mutated)+b'x'*360)))
        assert d.call('reply219',target,q,1)
        assert bool(d.call('reply219',target,q,0)) == (n > 360)
    for index, legal in enumerate(({256,352},{352},{320},{0},{0})):
        for size in (0,1,255,256,257,320,352,353,0xffffffff):
            buf = example(index,size)
            d.u.mem_write(d.s['chunk_rx'],bytes(buf))
            assert bool(d.call('chunk219',q,index)) == (size not in legal), (index,size)
            if size in legal:
                buf[128+24+size] ^= 1
                d.u.mem_write(d.s['chunk_rx'],bytes(buf))
                assert d.call('chunk219',q,index)
    print('PASS ARM reconstruction, 15 bit flips, 13 invalid fields with fresh CRC,',
          '4 RX lengths, 45 fragment lengths and 6 outer CRC failures')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    run(args.out.resolve())
