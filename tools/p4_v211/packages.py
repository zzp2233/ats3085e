"""Standard-library, offline-only ATF and V7 checks.
Rules frozen from tools/flash_boards.py and UMA tools/flash503.py.
"""
import hashlib,io,json,re,struct,zipfile,zlib

HELPERS = {
    'preboot.img': '48fdf39c1d8112e47f62c497f6ae3c68e99bf29da1247cc2b67d147aff63b7b7',
    'flasher.img': '56c8a1e905c5ff9b7fc078328dd8e7b7a9b552d7603bc30f075d3ba58d2f4f85',
    'flashinfo.bin': '1aafb2b9ebe8770307251065248746785cb940619ecef8cc78d6da486e71ac0b',
}
LAYOUT = 'cc733cd7ff51f759f8cd767a8a950485cde1b69656865369a6fbcf3f6f88a075'


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique_keys(pairs):
    require(len(dict(pairs)) == len(pairs), 'Duplicate JSON key')
    return dict(pairs)


def validate(data, digest):
    require(sha(data) == digest.lower(), 'ZIP SHA-256 mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [name.lower() for name in z.namelist()]
        require(len(names) == len(set(names)) and all(re.fullmatch(r'[\w.-]+', n) for n in names),
                'Duplicate or invalid ZIP entry')
        require(sum(i.file_size for i in z.infolist()) < 32 << 20 and not z.testzip(), 'Bad ZIP')
        for name, known in HELPERS.items():
            require(sha(z.read(name)) == known, 'Wrong V7 helper: '+name)
        app = z.read('app.bin')
        part = z.read('partition.bin')
        require(0 < len(app) <= 0x80000 and len(part) == 2188
                and sha(part[:952]+part[956:-4]) == LAYOUT
                and int.from_bytes(part[952:956], 'little') == len(app)
                and int.from_bytes(part[-4:], 'little') == zlib.crc32(part[:-4]),
                'Not the V7 4 MiB app layout or inconsistent app size/CRC')
        weight = 0x80000 + ((len(app)+4095)//4096)*4096
        expected = [
            dict(command='require', group='0', name='product', value='arom-tiny'),
            dict(command='require', group='0', name='version', value='0.6'),
            dict(command='require', group='0', name='version-bootrom', value='2022.11.06'),
            dict(command='progress', group='0', name='weight', value=weight),
            dict(command='call', group='0', image='preboot.img'),
            dict(command='call', group='0', image='flasher.img'),
            dict(command='partition', group='0', image='flashinfo.bin'),
            dict(command='partition', group='0', image='partition.bin'),
            dict(command='flash', group='7', partition='app', image='app.bin', weight=weight),
        ]
        require(json.loads(z.read('download.json'), object_pairs_hook=unique_keys) == expected,
                'Rejected: only the V7 APP_ONLY command list is allowed')
    return app


ATF = {'upgrade.fw', 'fonts.bin', 'acttest.ap', 'atttest.bin', 'att_adfu.bin',
       'config.txt', 'config.xml', 'resource.zip', 'SutPatch.bin'}
CRC_OFFSETS = {0x1000, 0x4000, 0x24000, 0x1db000, 0x1eb000, 0x200000, 0x400000, 0xa40000}


def verify_atf(data):
    require(data[:8] == b'ACTTEST0' and len(data) >= 512 and data[12] == len(ATF)
            and struct.unpack_from('<I', data, 20)[0] == len(data), 'Unexpected ATS firmware format')
    for offset, block in ((8, data[12:512]), (24, data[512:])):
        require(struct.unpack_from('<I', data, offset)[0] == zlib.crc32(block), 'Bad ATF CRC')
    remaining = ATF.copy()
    end = 512
    for i in range(len(ATF)):
        raw, start, size, crc = struct.unpack_from('<12s4xII4xI', data, 32+i*32)
        name = raw.rstrip(b'\0').decode('ascii')
        require(name in remaining and start >= end and start % 512 == 0 and size > 0
                and start+size <= len(data) and zlib.crc32(data[start:start+size]) == crc,
                'Unexpected ATF member or CRC: '+name)
        remaining.remove(name)
        end = start+size


