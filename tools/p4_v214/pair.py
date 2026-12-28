"""L30 wire identity. Check only. Build IDs are separate from image digests."""
from pathlib import Path
import hashlib

T = Path(__file__).resolve().parent
U = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/p4_v212')
FILES = [T/'wire.h', T/'slave214.inc', U/'stream212.c', U/'stream212.h']
def identity():
    data = b'L30/v214/32/1'+b''.join(hashlib.sha256(p.read_bytes()).digest() for p in FILES)
    return hashlib.sha256(data).hexdigest()

def header():
    h = identity()
    return f'''#pragma once
#define PAIR_ID 0x{h[:8]}u
#define PAIR_TEXT "{h[:8]}"
#define UID "{h[8:20]}"
#define PROTO 214u
#define CASE_COUNT 32
'''.encode()

if __name__ == '__main__':
    if header() != (T/'pair214.h').read_bytes():
        raise SystemExit('L30 interface changed')
    print('PASS', identity())
