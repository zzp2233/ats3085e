"""Offline-only execution of shell -> upload -> SPI in the linked W52 ELF.

Requires the local SHA MMIO and FILE10 peer fixtures. No serial, sockets, or
business manifest. Only synthetic protocol responses enter the virtual board.
"""
import ast
from binascii import crc32, crc_hqx
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / 'artifacts'
REC = ROOT / '.local/p4_large_20261203/p4large35.m4a'
data = REC.read_bytes()
digest = hashlib.sha256(data).hexdigest()
assert digest == '60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631'
assert len(data) == 3393986 and crc32(data) == 0x6abe20cd
manifest = json.dumps(dict(localFileId='0'*14, originalFileName=REC.name, fileSize=len(data),
                           recordedAt='2000-01-01T00:00:00Z', durationMs=1000,
                           sha256=digest, fileMd5='0'*32, partSize=4194304)).encode()
sys.path.insert(0, str(ART/'p4_file10_packed_xip_20261205'))
import verify as packed

model, Host = packed.make_host_fixture()
a = model.arm
cmu = 0x40001028


def peer_class():
    # The archive's module-level rebuild and delivery code is intentionally
    # excluded. Reuse the framing, memory, FS, and paired READY model only.
    path = ART/'board_test/V2/P4_V2_0_R3/V2.0.5/arm_check.py'
    tree = ast.parse(path.read_text('utf8'))
    tree.body = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
                 and n.name in ('frame', 'ack', 'ok', 'Peer')]
    exec(compile(tree, str(path), 'exec'), globals())
    return globals()['Peer']


class W52(peer_class()):
    def __init__(self, case):
        self.case = case
        self.depth = self.boot = self.groups = self.repairs = 0
        self.posted = []
        self.requests_seen = []
        self.command = 0
        self.alloc_sizes = []
        self.probes = 0
        super().__init__()
        self.cpu.mem_write(self.symbols['sfile_pair_mode'][0], b'\0')
        self.initial = 1
        self.timeout = case == 'timeout'

    def hook(self, name, handler):
        if name in ('p4_spi_first_device', 'p4_spi_device'):
            return  # Execute both real DEVICE_INFO callbacks.
        if name == 'swap_ready_boot_probe':
            handler = self.probe
        super().hook(name, handler)

    def probe(self, *_):
        self.probes += 1
        return int(not self.boot and not self.case.endswith('unplugged'))

    def lock(self, ptr, *args):
        if ptr == self.symbols['status_lock'][0]:
            assert not self.depth
            self.depth += 1
            return 0
        return super().lock(ptr, *args)

    def unlock(self, ptr, *args):
        if ptr == self.symbols['status_lock'][0]:
            assert self.depth == 1
            self.depth -= 1
            return 0
        return super().unlock(ptr, *args)

    def open_file(self, handle, path, flags, _):
        assert flags == 1  # FS_O_READ
        name = self.string(path).split('/')[-1]
        assert name in (REC.name, 'offline.jsn')
        self.files[handle] = [data if name == REC.name else manifest, 0]
        return 0

    def alloc_buffer(self, heap, n, *rest):
        self.alloc_sizes.append(n)
        if self.case == 'oom' or (self.case == 'control-oom' and n == 480):
            return 0
        return super().alloc_buffer(heap, n, *rest)

    def message(self, sh, color, fmt, *rest):
        template = self.c_string(fmt).decode()
        if template.startswith(('W52 ', 'SPI BOOT SYNC', 'P4 FILE10 PUT')):
            values = []
            for i, t in enumerate(re.findall(r'%\d*([dusx])', template)):
                v = self.args(3+i, 1)[0]
                values.append(self.string(v) if t == 's' else v-2**32 if t == 'd' and v >= 2**31 else v)
            self.lines.append((template % tuple(values)).strip())
        return 0

    def ready(self, *args):
        if self.case == 'ready-fail' and len(self.payload) >= 10:
            self.timeout = True
        return super().ready(*args)

    def transfer(self, *args):
        if self.case == 'dma-fail' and len(self.payload) == 12:
            self.left = 0  # aborted grant
            return -5
        return super().transfer(*args)

    def consume(self, *_):
        super().consume()
        if self.boot < 3:
            self.left = 1

    def pair_reply(self, cmd, tid, idx, req, body):
        if self.boot < 3:
            assert cmd == (19 if not self.boot else 4)
            if not self.boot:
                self.cookie = body
                self.challenge = tid, idx, req
            self.boot += 1
            assert self.challenge == (tid, idx, req)
            if self.boot < 3:
                return frame(19, payload=self.cookie)
            reply = ack(19, tid, idx, req, 0, self.cookie)
            return reply[:-1]+bytes([reply[-1]^1]) if self.case == 'bad-boot' else reply
        if cmd in (21, 22, 2, 0):
            return super().pair_reply(cmd, tid, idx, req, body)
        if cmd == 3 and getattr(self, 'current', None) == (cmd, tid, idx, req):
            # A missing/invalid ACK allows reissue of the very same request.
            # The peer must not create a second group or reset response state.
            self.reissued = True
            cmd = 4
        if cmd != 4:
            self.current = cmd, tid, idx, req
            if cmd in (13, 23):
                self.command = cmd
                self.isput = int.from_bytes(body[:4], 'little') == len(data)
                if self.isput:
                    self.putid = tid
                else:
                    self.post += 1
                if cmd == 23:
                    assert body == struct.pack('<III', len(data), 0, 0x53503130)
            if cmd == 14:
                self.requests_seen.append(body.split(b'\n')[0])
            if cmd == 5 and self.isput:
                assert int.from_bytes(body, 'little') == crc32(data)
            self.replies = [None, 0]
            if cmd == 3 and tid == self.putid:
                self.groups += 1
                if self.case != 'quiet':
                    self.replies = [None, 2, 0]
                if self.case == 'repeat':
                    self.replies.insert(2, 2)
                if self.case == 'repair' and self.groups == 1:
                    self.replies[-1] = 1
                if self.case in ('bad-crc', 'lost-ack') and self.groups == 1:
                    self.replies = [None, 0, 2, 0]
        else:
            assert not body and self.current[1:] == (tid, idx, req)
        if self.left:
            return frame(0)
        status = self.replies.pop(0)
        if status is None:
            return frame(0)
        c = self.current[0]
        if c == 3 and tid == self.putid and self.groups == 1 and len(self.replies) == 2:
            if self.case == 'lost-ack':
                return frame(0)
            if self.case == 'bad-crc':
                reply = ack(c, tid, idx, req)
                return reply[:-1]+bytes([reply[-1]^1])
        if status == 1:
            self.repairs += 1
            return ack(c, tid, idx, req, status, bitmap=b'\xff\xff\xfd'+b'\xff'*10)
        extra = b''
        if c == 16:
            extra = b'\1'+a.le(1796256000)+b'123456789012345'
        if c == 5 and self.command == 13:
            sent = 0 if self.post == 1 else len(data)
            pending = [] if sent else [dict(partNumber=1, offset=0, length=len(data),
                                             url='https://test.invalid/body')]
            result = dict(syncStatus='SYNC_SUCCESS' if self.post == 3 else 'SYNCING',
                          syncSessionId='session', multipartUploadId='multipart',
                          uploadedBytes=sent, contiguousUploadedBytes=sent, pendingParts=pending)
            self.response = b'' if self.isput else json.dumps(dict(status='00000', result=result)).encode()
            extra = struct.pack('<HH', 200, len(self.response))
        if c == 15:
            extra = self.response[idx:idx+400]
        return ack(c, tid, idx, req, status, extra)

    def execute(self, local=False, opts=()):
        argv = a.RAM + 0x6000
        args = ['p4local'] if local else ['p4uploadfile', '/NOR:/'+REC.name, '/NOR:/offline.jsn']
        args.extend(opts)
        self.cpu.mem_write(argv, a.le(*(self.string_arg(s) for s in args)))
        rc = self.run('shell_'+args[0], 1, len(args), argv)
        self.clean()
        assert not self.depth and not self.cpu.mem_read(self.symbols['transfer_active'][0], 1)[0]
        print(self.case, rc, sorted(set(self.alloc_sizes)), len(self.payload), len(self.sleeps),
              self.lines[-3:], flush=True)
        return rc


def check(case):
    b = W52(case)
    if case == 'invalid':
        for option in ['--packed8-first-ready', '--group200', '--packed12', '--file10-crc']:
            assert b.execute(opts=[option]) < 0
        assert b.execute(True, ['8']) < 0 and not b.probes
        return
    local = case.startswith('local')
    rc = b.execute(local)
    if case in ('unplugged', 'local-unplugged', 'ready-fail', 'dma-fail', 'timeout', 'bad-boot', 'oom', 'control-oom'):
        assert rc and len(b.payload) == {'ready-fail': 10, 'dma-fail': 12}.get(case, 0)
        assert b.run('epd_transfer_begin') == 0
        b.run('epd_transfer_end')
        b.clean()
        return
    assert rc == 0 and b.boot == 3
    blocks = (len(data)+479)//480
    groups = (blocks+99)//100
    expected = [(i, i < blocks//10*10, min(480, len(data)-480*i)) for i in range(blocks)]
    if case == 'repair':
        expected.insert(100, (17, False, 480))
    assert b.payload == expected and b.groups == groups+b.repairs
    if case in ('bad-crc', 'lost-ack'):
        assert b.reissued
        assert any('invalid=%d ' % (case == 'bad-crc') in s for s in b.lines)
    assert b.rates == [8000000, 4000000]*groups
    assert len([s for s in b.logs if s.startswith('P4SHA VERIFY') and 'engine=hw rc=0' in s]) == (1 if local else 3)
    if local:
        assert b.post == 0 and not b.requests_seen and b.lines[-1].endswith('PASS')
        assert all(cmd not in (13, 14, 15, 16) for cmd, *_ in b.commands)
    else:
        assert b.post == 3 and b.requests_seen == [b'POST', b'PUT', b'POST', b'POST'], b.requests_seen
    skip = 0 if local or case == 'quiet' else groups-1
    assert f'W52 FILE10 tid={b.putid} cmd={23 if local else 13} skip={skip} data=8000000 pair=4000000' in b.lines
    sleeps = 0 if case == 'quiet' else groups+b.repairs-skip+(groups if case == 'repeat' else 0)
    assert b.sleeps == [20]*sleeps, b.sleeps
    print('PASS blocks', blocks, 'groups', groups, 'credits', len([1 for _, fast, _ in b.payload if fast])//10,
          'tail', b.payload[-1][2], 'skip', skip, 'repairs', b.repairs)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    build = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        model.OUT = Path(tmp)
        elf = build/'zephyr/zephyr.elf'
        dst = model.OUT/'hw/host/build_keyed/zephyr/zephyr.elf'
        dst.parent.mkdir(parents=True)
        shutil.copyfile(elf, dst)
        assert dst.read_bytes() == elf.read_bytes()
        for test in sys.argv[2:] or ['invalid', 'oom', 'control-oom', 'unplugged', 'timeout', 'bad-boot',
                                    'local-unplugged', 'ready-fail', 'dma-fail',
                                    'put', 'local', 'quiet', 'repeat', 'repair', 'bad-crc', 'lost-ack']:
            check(test)
