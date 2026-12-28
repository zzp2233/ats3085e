"""Execute W52 state machine and both ARM frame codecs. No socket or device."""
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE.parent/'p4_v212'), str(UMA/'tools/p4_v217')]
from peer import deny_network
sys.addaudithook(deny_network)
import offline as ats
import model217 as m
from offline import BASE, pack, R, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP
import runpy

sys.path.insert(0, str(HERE.parent/'p4_v206'))
fixture = runpy.run_path(str(HERE.parent/'p4_v206/emulate.py'))['fixture']
fixture.__globals__['OPENSSL'] = Path('C:/Actions/ZEPHYR_SDK/1.10/Git/mingw64/bin/openssl.exe')
PROFILE, KEY, IO, WORK = [BASE+i for i in (0x200, 0x300, 0x400, 0x5000)]
SHA = lambda data: hashlib.sha256(data).hexdigest()
HEADERS = {'Content-Type': 'audio/mp4', 'X-Test': 'Aa %2B  z', 'x-meta-part': '001'}
ORIGIN = 'https://offline.invalid:8443'
TARGET = '/A%2fb%2F+z?partNumber={}&x-test=ZX%2B%3D&k=a+b&k=%20'
ID = 'local217'
DATA = (ats.REF * 36)[:ats.TOTAL]
LOST_REPLY = ('lost', 'lost_pending', 'lost_init', 'reconcile_nonce', 'nonce_hard', 'nonce_busy')


class Endpoint:
    def __init__(self, ctx, number, body, case):
        self.rx, self.tx = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.sni = []
        ctx.set_servername_callback(lambda peer, name, context: self.sni.append(name))
        self.sock = ctx.wrap_bio(self.rx, self.tx, server_side=True)
        self.body, self.case = body, case
        self.header = ('PUT '+TARGET.format(number)+' HTTP/1.1\r\nHost: offline.invalid'+\
                       {'implicit':'', 'explicit':':443'}.get(case, ':8443')+'\r\n'
                       'Content-Length: '+str(len(body))+'\r\nConnection: close\r\n'+
                       ''.join(k+': '+v+'\r\n' for k,v in HEADERS.items())+'\r\n').encode()
        self.pos = self.count = 0
        self.ready = self.sent = False

    def feed(self, raw):
        self.rx.write(raw)
        try:
            if not self.ready:
                self.sock.do_handshake()
                assert self.sock.version() == 'TLSv1.2' and not self.sock.session_reused
                assert self.sni == ['offline.invalid']
                self.ready = True
            while True:
                data = self.sock.read(16384)
                if not data:
                    break
                take = min(len(data), len(self.header)-self.pos)
                assert data[:take] == self.header[self.pos:self.pos+take]
                self.pos += take
                data = data[take:]
                assert data == self.body[self.count:self.count+len(data)]
                self.count += len(data)
                if self.count == len(self.body) and not self.sent:
                    status = b'503 Busy' if self.case == 'busy' else b'201 Created'
                    # Make the response span SPI pages so TCP EOF can be
                    # observed while the last authenticated bytes are buffered.
                    body = b'x'*1024 if self.case == 'reply_eof' else b'ok'
                    length = str(len(body)).encode()
                    if self.case == 'truncated_eof':
                        body = body[:1]
                    self.sock.write(b'HTTP/1.1 '+status+b'\r\nContent-Length: '+length+b'\r\n\r\n'+body)
                    self.sent = True
        except ssl.SSLWantReadError:
            pass
        except ssl.SSLError:
            assert self.case in ('wrong_ca', 'expired', 'wrong_name')
        packet = self.tx.read()
        if self.sent and self.case in LOST_REPLY:
            return b''
        return packet


class W52(ats.Device):
    def __init__(self, elf, ctx, ca, case, size, uma_elf):
        super().__init__(elf, SimpleNamespace(stdout=io.BytesIO(bytes(8))))
        self.board = m.Board(uma_elf, approve=case != 'no_target')
        self.ctx, self.case, self.fail = ctx, case, case
        self.data = DATA[:size]
        self.now = int(time.time())
        if case == 'expired':
            self.now += 259200
        self.key = os.urandom(32)
        self.tick = self.waits = self.bulk = self.max_req = self.fragment = 0
        self.calls = set()
        self.bus = self.park = False
        self.hz = self.grants = self.blocks = self.puts = self.legacy = 0
        self.remaining = self.devices = self.inits = self.completes = 0
        self.nonce_failures = 0
        self.parts = [0, 37, 4097, size] if case == 'multi' else [0, size]
        self.index = 1 if case == 'offset' else 0
        if case == 'offset':
            self.parts = [0, 37, size]
        if case in ('done', 'uploaded', 'reconcile_done', 'reconcile_full', 'reconcile_gap'):
            self.index = len(self.parts)-1
        self.events, self.flow, self.proofs = [], [], []
        self.reply = self.arm = self.peer = None
        self.clock_reads = self.heap = 0
        self.spare = 10240
        for i, key in enumerate('device first random legacy event sleep now'.split()):
            self.s[key] = BASE+64+8*i
            self.u.mem_write(self.s[key], b'\x70\x47')
        for key in ('device first random legacy event sleep now printk k_heap_alloc memchr strcpy '
                    'p4_v217_profile p4_v217_bus_begin p4_v217_bus_end p4_v217_rate '
                    'p4_v217_grant p4_v217_block p4_v217_lease p4_tls_request').split():
            pc = self.s[key]
            self.u.hook_add(ats.UC_HOOK_CODE, self.hook, key, begin=pc, end=pc)
        self.u.mem_write(KEY, self.key)
        self.u.mem_write(ats.ROOT_CA, ca)
        self.u.mem_write(BASE+0x180, b'offline.invalid\0')
        self.u.mem_write(PROFILE, pack(KEY, 32, ats.ROOT_CA, len(ca), BASE+0x180,
                                       443 if case in ('implicit', 'explicit') else 8443))
        self.table = pack(123, *(self.s[k] | 1 for k in
                               'device first random legacy event sleep now'.split()), 0, int(case != 'legacy'),
                          int(case in ('reconcile_done', 'reconcile_full', 'reconcile_gap', 'reconcile_pending')))
        self.u.mem_write(IO, self.table)
        at, ptrs = BASE+0x3500, []
        for x in [ID, 'test.m4a', '2026-01-01T01:02:03Z', '0'*32, SHA(self.data)]:
            self.u.mem_write(at, x.encode()+b'\0')
            ptrs.append(at)
            at += 128
        self.u.mem_write(ats.RECORD, pack(0, self.s['source']|1, size, 1000, *ptrs, 0))

    def string(self, addr, limit=3073):
        return bytes(self.u.mem_read(addr, limit)).split(b'\0')[0].decode()

    def post(self, spec, body):
        method, url, head = spec.split('\n', 2)
        assert method == 'POST'
        path = '/voice-card/'+url.split('/voice-card/')[1]
        headers = dict(line.split(': ', 1) for line in head.splitlines())
        fields = [method, path, '0'*15, str(self.now)+'000', headers['X-Device-Nonce'], SHA(body)]
        assert hmac.compare_digest(hmac.new(self.key, '\n'.join(fields).encode(), 'sha256').hexdigest(),
                                   headers['X-Device-Signature'])
        data = json.loads(body)
        complete = path.endswith('/complete')
        if complete:
            assert data == dict(syncSessionId='session', multipartUploadId='upload')
            assert self.index == len(self.parts)-1
            self.completes += 1
            self.flow.append('complete')
            if self.case == 'complete_lost':
                return None
        else:
            assert path.endswith('/init') and data['localFileId'] == ID and data['fileSize'] == len(self.data)
            self.inits += 1
            self.flow.append('init')
            if self.case == 'lost_init' and self.inits > 1:
                return None
        pending = []
        for i in range(self.index, len(self.parts)-1):
            origin = 'https://offline.invalid.bad:8443' if self.case == 'destination' else ORIGIN
            if self.case in ('port', 'implicit', 'explicit'):
                origin = 'https://offline.invalid'+dict(port=':444', implicit='', explicit=':443')[self.case]
            pending.append(dict(partNumber=i+1, offset=self.parts[i], length=self.parts[i+1]-self.parts[i],
                                url=origin+TARGET.format(i+1), headers=HEADERS))
        done = complete or self.case in ('done', 'reconcile_done') or (self.case == 'complete_lost' and self.completes)
        result = dict(syncSessionId='session', multipartUploadId='upload',
                      syncStatus='SYNC_SUCCESS' if done else 'SYNCING', pendingParts=pending,
                      uploadedBytes=self.parts[self.index], contiguousUploadedBytes=self.parts[self.index])
        if self.case == 'changed' and self.inits > 1:
            result['syncSessionId'] = 'other'
        if self.case == 'reconcile_gap':
            result['contiguousUploadedBytes'] -= 1
        return json.dumps(dict(status='00000', result=result)).encode()

    def begin(self):
        assert not self.bus and not self.board.live and self.peer is None
        self.bus = True
        self.park = False
        self.hz = 4000000
        self.board.reset()
        self.board.fault = {'close_error':'close', 'connect':'connect'}.get(self.case, '')
        self.board.waits = 2
        self.puts += 1
        self.flow.append('tls')
        i = self.index
        self.peer = Endpoint(self.ctx, i+1, self.data[self.parts[i]:self.parts[i+1]], self.case)

    def finish(self, failed):
        assert self.bus
        self.bus = False
        peer = self.peer
        self.proofs.append((self.parts[self.index], peer.count, SHA(peer.body[:peer.count])))
        if peer.sent and self.case not in ('lost_pending', 'stale', 'busy', 'truncated_eof'):
            self.index += 1
        self.peer = None
        if failed:
            self.board.call('stop217')
        else:
            assert not self.remaining and self.reply is None and self.arm is None
            assert self.park and self.hz == 4000000
        assert not self.board.live and not self.board.scratch
        self.flow.append('bus_release' if not failed else 'fault')

    def dispatch(self, pair, slots=None):
        b = self.board
        before = len(b.sink)
        rc, self.reply = b.pair(*pair, slots=slots)
        assert rc == 0
        if len(b.sink) > before:
            b.source += self.peer.feed(bytes(b.sink[before:]))
            if self.peer.sent and self.case in (*LOST_REPLY, 'reply_eof', 'truncated_eof'):
                b.eof = True
            if self.peer.sent and self.case == 'reply_eof':
                b.fault = 'send'  # TCP peer no longer accepts writes after its response
        if self.case == 'bad_crc' and self.peer.count:
            self.reply = self.reply[:510]+bytes([self.reply[510]^1])+self.reply[511:]
        return b.token

    def block(self, raw):
        assert self.bus and self.remaining and not self.park
        self.blocks += 1
        self.group.append(raw)
        self.remaining -= 1
        if self.remaining:
            return bytes(512)
        if self.arm:
            assert self.hz == 8000000 and len(self.group) == 10
            token = self.dispatch(self.arm, b''.join(self.group))
            self.arm = None
            if self.case == 'bad_token' and self.peer.count:
                return bytes(512)
            return token
        assert self.hz == 4000000 and self.group[0] == self.group[1]
        if raw[2] == m.IDLE:
            assert self.reply
            rc, idle = self.board.pair(*self.group)
            assert not rc and idle[2] == m.IDLE
            reply, self.reply = self.reply, None
            return reply
        assert self.reply is None
        if raw[2] == m.ARM:
            self.arm = self.group
        else:
            self.dispatch(self.group)
        return bytes(512)

    def hook(self, u, pc, size, op):
        a,b,n,d = [u.reg_read(r) for r in R]
        rc = 0
        if op == 'strcpy':
            u.mem_write(a, self.string(b, 256).encode()+b'\0')
            rc = a
        elif op == 'memchr':
            i = bytes(u.mem_read(a, min(n, 8192))).find(bytes([b & 255]))
            rc = a+i if i >= 0 else 0
        elif op == 'p4_v217_profile':
            rc = 0 if self.case == 'disabled' else PROFILE
        elif op == 'p4_tls_request':
            self.client = a
            if self.case == 'no_time':
                self.tick += 180000
            return
        elif op == 'p4_v217_bus_begin':
            self.begin()
        elif op == 'p4_v217_bus_end':
            self.finish(a)
            rc = a
        elif op == 'p4_v217_grant':
            assert not self.remaining and not self.park and self.bus
            self.remaining = 10 if self.arm else 2
            self.group = []
            self.grants += 1
        elif op == 'p4_v217_lease':
            assert self.bus and bool(a) != self.park and not self.remaining
            self.park = bool(a)
            rc = 4
        elif op == 'p4_v217_rate':
            assert self.bus and not self.park and a in (4000000, 8000000)
            self.hz = a
        elif op == 'p4_v217_block':
            u.mem_write(b, self.block(bytes(u.mem_read(a, 512))))
        elif op in ('device', 'first'):
            assert not self.bus and a == 123 and (op == 'first') == (self.devices == 0)
            self.devices += 1
            u.mem_write(b, b'0'*15+b'\0')
            u.mem_write(n, pack(self.now))
        elif op == 'random':
            if self.devices == 2 and (self.case in ('nonce_hard', 'nonce_busy') or
                                      (self.case == 'reconcile_nonce' and not self.nonce_failures)):
                self.nonce_failures += 1
                rc = -5 if self.case == 'nonce_hard' else -16
            else:
                u.mem_write(b, os.urandom(n))
        elif op == 'legacy':
            assert not self.bus and not self.board.live and a == 123
            length, dst, cap, got, http = self.words_at(u.reg_read(UC_ARM_REG_SP), 5)
            if d:
                assert self.case == 'legacy' and not n and self.string(b).startswith('PUT\n')
                self.index += 1
                self.legacy += 1
                self.flow.append('legacy')
                response = b''
            else:
                response = self.post(self.string(b), bytes(u.mem_read(n, length)))
            if response is None:
                rc = -1001 if self.case == 'complete_lost' else -1002
            else:
                assert len(response) <= cap
                u.mem_write(dst, response+b'\0')
                u.mem_write(got, pack(len(response)))
                u.mem_write(http, pack(200))
        elif op == 'source':
            assert b+d <= len(self.data)
            u.mem_write(n, self.data[b:b+d])
        elif op == 'event':
            stage = self.string(b, 48)
            self.events.append((stage, n if n<2**31 else n-2**32, d))
            if stage == 'PUT_HTTP':
                peak, headers = self.words_at(self.client+40, 2)
                self.heap = max(self.heap, peak+32*(headers+1))
                self.min_spare = min(getattr(self, 'min_spare', self.spare), self.spare)
        elif op == 'now':
            rc = self.tick
            if self.bus and self.case == 'lost_time':
                rc += 180000
        elif op == 'sleep':
            self.tick += b
        elif op == 'k_heap_alloc':
            assert b == 768  # exercise the actual W52 software SHA fallback
        elif op != 'printk':
            return super().hook(u, pc, size, op)
        u.reg_write(R[0], rc & 0xffffffff)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def run(self, expected):
        rc = self.call('p4_v217_upload', WORK, ats.SPEC, ats.RECORD, IO)
        assert self.u.mem_read(IO, len(self.table)) == self.table
        assert not self.bus and not self.board.live
        assert self.board.allocs == self.board.frees
        assert self.devices == self.inits+self.completes+int(self.case in ('nonce_hard', 'nonce_busy'))
        assert self.legacy == int(self.case == 'legacy')
        assert (rc == 0) == any(x[0]=='SYNC_SUCCESS' for x in self.events)
        assert self.board.sockets == self.board.closes == self.puts-int(self.case == 'no_target')
        if self.case in ('wrong_name', 'wrong_ca', 'expired', 'lost_time', 'no_time'):
            assert not any(n for _, n, _ in self.proofs)
        if self.case in (*LOST_REPLY, 'busy', 'truncated_eof'):
            assert self.proofs == [(0, len(self.data), SHA(self.data))]
            assert sum(x[0] == 'PUT_RECONCILE' for x in self.events) == 1
        if self.case == 'full':
            assert self.proofs == [(0, 3393986, '51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869')]
        if self.case in ('good', 'multi', 'offset', 'full', 'complete_lost'):
            assert all(x[1] == 201 for x in self.events if x[0] == 'PUT_HTTP')
            assert self.flow[:1+3*self.puts] == ['init']+['tls','bus_release','init']*self.puts
        print(json.dumps(dict(case=self.case, rc=rc, flow=self.flow, body=self.proofs, inits=self.inits,
                  completes=self.completes, puts=self.puts,
                  diagnostics=[x for x in self.events if x[0] in (
                      'PUT_REPLY', 'PUT_READ', 'PUT_IO', 'PUT_CLOSE_NOTIFY', 'PUT_RELEASE',
                      'POST_RANDOM', 'POST_PREP', 'SYNC_SUCCESS')],
                  http=[x[1:] for x in self.events if x[0]=='PUT_HTTP'], sockets=self.board.sockets,
                  closes=self.board.closes, legacy_puts=self.legacy, devices=self.devices,
                  reconcile=sum(x[0]=='PUT_RECONCILE' for x in self.events),
                  leases=self.grants, blocks=self.blocks, bursts=self.board.bursts,
                  heap_bound=self.heap, stack_spare=getattr(self, 'min_spare', None), uma_peak=self.board.high,
                  uma_stack=self.board.stack())), flush=True)
        assert (rc,self.puts,self.inits,self.completes) == expected, self.events
        if self.case == 'reply_eof':
            assert ('PUT_HTTP', 201, len(self.data)) in self.events
            assert self.flow == ['init','tls','bus_release','init','complete']
            assert ('PUT_RELEASE', 0, 1) in self.events
        if self.case == 'close_error':
            assert ('PUT_REPLY', 201, 2) in self.events and ('PUT_RELEASE', -5, 0) in self.events
        if self.case == 'truncated_eof':
            assert ('PUT_REPLY', 0, 0) in self.events
        if self.case == 'reconcile_nonce':
            assert self.nonce_failures == 1 and ('POST_RANDOM', 0, 2) in self.events
        if self.case in ('nonce_hard', 'nonce_busy'):
            assert self.nonce_failures == (1 if self.case == 'nonce_hard' else 2)
            assert ('POST_PREP', -1, 1) in self.events
        if not rc and self.puts:
            assert all(n for _,n,_ in self.proofs)
        if rc == -1010:
            assert self.call('p4_v217_upload', WORK, ats.SPEC, ats.RECORD, IO) == -1010


CASES = dict(implicit=(0,1,2,1), explicit=(0,1,2,1), port=(-1005,0,1,0), good=(0,1,2,1), multi=(0,3,4,1), offset=(0,1,2,1),
             reconcile_pending=(-1009,0,1,0), reconcile_gap=(-1009,0,1,0),
             reconcile_full=(0,0,1,1), reconcile_done=(0,0,1,0),
             disabled=(-1007,0,0,0), legacy=(0,0,2,1), done=(0,0,1,0), uploaded=(0,0,1,1),
             destination=(-1005,0,1,0), no_target=(-1002,1,1,0), connect=(-1002,1,1,0),
             wrong_ca=(-1005,1,1,0), expired=(-1005,1,1,0), no_time=(-1005,0,1,0),
             lost_time=(-1005,1,1,0), lost=(0,1,2,1), lost_pending=(-1009,1,2,0),
             lost_init=(-1002,1,2,0), stale=(-1009,1,2,0), changed=(-1004,1,2,0),
             busy=(-1009,1,2,0), close_error=(-1010,1,1,0), bad_crc=(-1010,1,1,0),
             bad_token=(-1010,1,1,0), wrong_name=(-1005,1,1,0), complete_lost=(0,1,3,1),
             full=(0,1,2,1), reply_eof=(0,1,2,1), truncated_eof=(-1009,1,2,0),
             reconcile_nonce=(0,1,2,1), nonce_hard=(-1007,1,1,0), nonce_busy=(-1007,1,1,0))


def other_name(tmp):
    # Reissue only the leaf under the same intermediate and trusted root.
    cfg = tmp/'ca.cnf'
    cfg.write_text(cfg.read_text().replace('DNS:offline.invalid', 'DNS:other.invalid'))
    subprocess.run([fixture.__globals__['OPENSSL'], 'x509', '-req', '-in', 'req.tmp',
                    '-CA', 'mid.pem', '-CAkey', 'mid.tmp', '-set_serial', '21', '-days', '1',
                    '-extfile', 'ca.cnf', '-extensions', 'leaf', '-out', 'other.pem'],
                   cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    with (tmp/'other.pem').open('ab') as out:
        out.write((tmp/'mid.pem').read_bytes())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(tmp/'other.pem', tmp/'leaf.tmp')
    return ctx


def main(elf, cases):
    cache = (elf.parents[1]/'CMakeCache.txt').read_text('utf8')
    assert 'P4_V217_LIVE:BOOL=OFF' in cache and not (elf.parents[1]/'src/main/p4_local_key.h').exists()
    for name in ('p4_v209','p4_v216','p4_v217'):
        path = HERE.parent/name/'wire.h'
        assert path.read_bytes() == (UMA/'tools'/name/'wire.h').read_bytes()
    manifest = m.ELF.parents[1]/'inputs.sha256'
    inputs = manifest.read_bytes()
    image = m.ELF.read_bytes()
    for row in inputs.decode('utf8').splitlines():
        h, path = row.split('  ')
        assert h == SHA((UMA/path).read_bytes()), path
    for p in [elf, m.ELF, manifest, Path(m.__file__), HERE/'wire.h']:
        print('SHA256', SHA(p.read_bytes()), p, flush=True)
    assert manifest.read_bytes() == inputs and m.ELF.read_bytes() == image
    # Pin one read-only peer build across all cases while UMA builds concurrently.
    pair = ROOT/'.local/t217'/(SHA(image)+'-'+SHA(inputs)[:16])
    pair.mkdir(exist_ok=True)
    for name, data in [('app.elf', image), ('inputs.sha256', inputs)]:
        target = pair/name
        if not target.exists():
            target.write_bytes(data)
        assert target.read_bytes() == data
    with tempfile.TemporaryDirectory(dir=ROOT/'.local/t217') as tmp:
        ctx, der = fixture(Path(tmp), 'RSA', chain=True)
        mismatch = other_name(Path(tmp))
        _, wrong = fixture(Path(tmp), 'ECDSA', chain=True)
    for case in cases:
        device = W52(elf, mismatch if case == 'wrong_name' else ctx, wrong if case == 'wrong_ca' else der, case,
                     ats.TOTAL if case == 'full' else 8193, pair/'app.elf')
        device.run(CASES[case])
    print('PASS', len(cases), 'W52 dual ARM, SDK/physical model, MemoryBIO only')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    if '--uma-live' in sys.argv:
        sys.argv.remove('--uma-live')
        sys.modules['emulate'] = m.v7
        from pair_live217 import LivePeer, ELF
        m.Board, m.ELF = LivePeer, ELF
        assert (HERE/'live217.h').read_bytes() == (UMA/'tools/p4_v217/live217.h').read_bytes()
    main(Path(sys.argv[1]), sys.argv[2:] or CASES)
