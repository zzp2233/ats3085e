"""Independent reference with the OpenSSL EVP implementation shipped with CPython."""
import ctypes as c
import hashlib
from pathlib import Path
import sys
import zlib

dll = c.CDLL(str(Path(sys.executable).parent/'DLLs/libcrypto-1_1.dll'))
P = c.c_void_p
I = c.c_int
N = 3393986


def bind(name, result, *args):
    f = getattr(dll, 'EVP_'+name)
    f.argtypes, f.restype = args, result
    return f


new = bind('CIPHER_CTX_new', P)
free = bind('CIPHER_CTX_free', None, P)
ctrl = bind('CIPHER_CTX_ctrl', I, P, I, I, P)
init = bind('EncryptInit_ex', I, P, P, P, P, P)
update = bind('EncryptUpdate', I, P, P, P, P, I)
finish = bind('EncryptFinal_ex', I, P, P, P)


def encrypt(key, data, iv=None):
    ctx = new()
    cipher = bind('aes_%d_%s' % (len(key)*8, 'ecb' if iv is None else 'gcm'), P)()
    buf = c.create_string_buffer(len(data)+32)
    n = I()
    try:
        assert init(ctx, cipher, None, key, iv)
        assert update(ctx, buf, c.byref(n), data, len(data))
        if iv is None:
            assert n.value == len(data)
            return buf.raw[:len(data)]
        assert finish(ctx, c.byref(buf, n.value), c.byref(n))
        assert ctrl(ctx, 16, 16, c.byref(buf, len(data)))
        return buf.raw[:len(data)+16]
    finally:
        free(ctx)


def block(i):
    return i.to_bytes(4, 'little') + bytes((j*29+71) & 255 for j in range(4, 4096))


def vectors():
    data = b''.join(block(i) for i in range((N+4095)//4096))[:N]
    result = dict(synth_hash=hashlib.sha256(data).digest())
    for size in (4096, 16384):
        digest = hashlib.sha256()
        for off in range(0, N, size):
            iv = size.to_bytes(4, 'big')+bytes(4)+(off//size).to_bytes(4, 'big')
            digest.update(encrypt(bytes(16), data[off:off+size], iv))
        result['gcm%d' % size] = digest.digest()
    for n in (0, 16, 1023, 1024, 1025):
        result['kat%d' % n] = hashlib.sha256(encrypt(bytes(16), bytes(n), bytes(12))).digest()
    assert encrypt(bytes(16), bytes(16), bytes(12)).hex() == (
        '0388dace60b6a392f328c2b971b2fe78ab6e47d42cec13bdf53a67b21257bddf')
    result['nor_hash'] = bytes.fromhex('60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631')
    print('synthetic', N, hex(zlib.crc32(data)), result['synth_hash'].hex())
    return result


def header(path, items):
    with path.open('w', encoding='ascii') as f:
        for label, data in items.items():
            f.write('static const unsigned char %s[] = {%s};\n' % (label, ','.join(map(str, data))))


if __name__ == '__main__':
    print({k: v.hex() for k, v in vectors().items()})
