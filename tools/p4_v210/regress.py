"""L26 synthetic evidence and capture tests. No serial module or device needed."""
import contextlib
import csv
import hashlib
import io
import runpy
import sys
import tempfile
import unittest
import zipfile
import zlib
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch, Mock

import analyze
import capture
import bench

RUN = 1001
PORTS = {'A': ('COM4', 2000000), 'U': ('COM6', 115200)}
START = b'app p4spibench all\r'


@lru_cache(maxsize=None)
def crc(size, seed):
    if size == 3393986:
        return 0x4d12f801
    return zlib.crc32(bytes((seed+j % 48000) & 255 for j in range(size)))


def streams(pick=19, tie=False, times=None, ready=1800000):
    # Independent transcript in host.c / slave210.inc print order.
    times = dict({'rawRef': 12677437, 'tlsRef': 13649209, 'raw1': 7100000, 'raw2': 7757682,
                  'tls1': 9050629, 'tls2': 8650000, 'sample9': 450000,
                  'sample19': 450000 if tie else 400000 if pick == 19 else 500000}, **(times or {}))
    logs = {s: [] for s in 'AU'}

    def emit(side, tag, body):
        logs[side].append(f'P4V210 {tag} {side} {body} !\r\n')

    for s in 'AU':
        emit(s, 'BOOT', analyze.identity(s))
        if s == 'U':
            emit(s, 'RESOURCE', 'heap=90000 low=89000 rx=30 tx=29 tasks=1')
            logs[s].append('SPI DMA READY L26 SSP2 RX30 TX29\r\nSPI BOOT SYNC V2 ready L26\r\n')
        emit(s, 'READY', analyze.identity(s))
        emit(s, 'BEGIN', f'r={RUN} i=0 count=42 generation=317')

    for c in analyze.M['cases']:
        i, name, fault = c['id'], c['name'], c['fault']
        mode, tls = c['mode'] or pick, c['tls']
        cancel = name == 'cancel'
        n, down = (9600 if cancel else c['up']), c['down']
        full = n > 3000000
        gen = (RUN ^ (i*2654435769 % 2**32)) | 2**31
        key = f'r={RUN} i={i} g={gen} '
        checksum = 987654321+i if tls else crc(n, 17*i)
        flow = key+f'take={n} crc={checksum} down={down} dc={crc(down, 93+29*i)} '
        retry = int(name in ('dup', 'conflict', 'order', 'crc', 'bad9', 'bad19'))
        drop = int(name == 'drop')
        arms = batch = seal = turns = 0
        remaining = n
        while remaining:
            size = min(remaining, mode*480)
            turns += 1
            repeat = 1+retry if turns == 1 else 1
            if mode == 20:
                batch += (1 if size <= 4800 else 2)*repeat
                arms += repeat
            else:
                arms = 1
                seal += repeat
                batch += repeat*(1 if mode == 9 else 2)
            remaining -= size
        # The first 17 cases drain one 360 B page per request plus the ACK.
        if i <= 17:
            pairs = [6, 8, 8, 8, 8, 8, 8, 8, 26, 26, 26, 30, 30, 30, 56, 56, 56][i-1]
        elif i <= 24:
            pairs = [12, 12, 12, 12, 12, 11, 8][i-18]
        else:
            pairs = {'rawRef': 714, 'tlsRef': 720}.get(name, 8)
        bus = 5120*batch+1024*pairs
        hit = int(fault != 'NONE')
        rc = -21 if cancel else 0
        proof = times.get(name, 0 if cancel else 150000)
        ms = proof//1000+(2050 if tls else 25)
        body_wait = 0 if cancel else ready if full else 15000
        body_spi = 0 if cancel else batch*5200+(pairs-4)*2100
        wait = body_wait+10000
        dma = batch*5200+pairs*2100
        tail = n % 480 or (480 if n else 0)
        emit('A', 'CASE', key+f'name={name} mode={mode} hz=186666666')
        if ms >= 7000:
            emit('A', 'TICK', f'r={RUN} i={i} ms=7000 tx=1000000 rx=0')
        emit('A', 'FLOW', flow+f'hit={hit} tail={tail}')
        emit('A', 'TIME', key+f'proof={proof} open={1900000*tls} close={400*tls} ms={ms} lo=186666666 hi=186666666')
        emit('A', 'BUS', key+f'bus={bus} batch={batch} seal={seal} pairs={pairs} rate={2*arms} retry={retry} again={drop}')
        emit('A', 'SPI', key+f'dma={dma} ready={wait} bodySpi={body_spi} bodyWait={body_wait} ctrl=4000 credit=0')
        emit('A', 'WAIT', key+f'ctrl=5000 arm=0 data={body_wait} seal=0 fetch=5000')
        emit('A', 'DIST', key+f'n={batch+seal+pairs} p50=1024 p95=8192 max=9000 pre=125 post=89')
        emit('A', 'WORK', key+f'fill=0 pack=400 check=400 gap=500 lease={500*tls} write={5000000*tls}')
        if tls:
            emits = turns+1
            emit('A', 'LEASE', key+f'park={emits} restore={emits} rx=16 tx=8 mask=9 grant=8454 free=8454 err=0')
            emit('A', 'TLS', key+'plain=3393986 wire=3418027 records=829 tail=2498 aes=4144 bulk=3314 reject=1')
            emit('A', 'MEM', key+'cp=29776 pp=43544 cf=19024 pf=4488 worker=6212 shell=1372')
        else:
            emit('A', 'LEASE', key+'park=0 restore=0 rx=0 tx=0 mask=0 grant=0 free=0 err=0')
            emit('A', 'TLS', key+'plain=0 wire=0 records=0 tail=0 aes=0 bulk=0 reject=0')
            emit('A', 'MEM', key+'cp=0 pp=0 cf=49144 pf=49144 worker=7372 shell=1372')
        emit('A', 'RESULT', key+f'rc={rc}')
        emit('U', 'CASE', key+f'name={name} mode={mode}')
        emit('U', 'FLOW', flow+f'hits={hit-drop}')
        emit('U', 'BUS', key+f'arms={arms} batch={batch} seal={seal} retry={int(fault in ("ORDER","CRC"))} pairs={pairs}')
        emit('U', 'RING', key+'hz=200 arm=0 resume=0 wait=12')
        emit('U', 'WORK', key+'unpack=0 check=2 copy=0 consume=0')
        emit('U', 'CTRL', key+'ctrl=1 pub=0 wake=2 fallback=0')
        emit('U', 'MEM', key+f'heap=88900 low=78000 ss=6032 alloc={9600 if mode == 20 else 0} live=0')
        emit('U', 'RESULT', key+f'rc={rc} ticks={ms//5}')

    for s in 'AU':
        if s == 'U':
            logs[s].append('SPI11 DMA close blocks=62343 stop=0/0 rx_starts=1\r\n')
        emit(s, 'END', f'r={RUN} i=0 pass=42 rc=0'+(' ms=92000' if s == 'A' else ''))
        emit(s, 'IDLE', f'r={RUN} i=0 fatal=0 stop=0')
    return {s: ''.join(v).encode() for s, v in logs.items()}


def replace(raw, side, old, new):
    assert old in raw[side]
    return {**raw, side: raw[side].replace(old, new, 1)}


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = streams()

    def test_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            verdict, rows = analyze.analyze(self.raw, d)
            report = (d/'RESULT.md').read_text(encoding='utf8')
            self.assertEqual(verdict, 'PASS', report)
            self.assertEqual(len(rows), 42)
            self.assertIn('慢值 raw2', report)
            self.assertIn('慢值 tls1', report)
            self.assertIn('5 Mbps', report)
            with (d/'cases.csv').open(encoding='utf-8-sig', newline='') as f:
                saved = list(csv.DictReader(f))
            self.assertEqual(len(saved), 42)
            self.assertEqual(saved[23]['U_RESULT_rc'], '-21')
            self.assertEqual(saved[35]['A_FLOW_crc'], str(0x4d12f801))
            self.assertEqual(saved[35]['physical_slots'], '7080')
            self.assertEqual(saved[36]['U_RING_hz'], '200')
            self.assertEqual(rows[39]['margin_us'], 0)
            self.assertEqual(rows[36]['margin5_us'], 5430377-9050629)
            self.assertTrue(all(0 <= r['padding_B'] < 9600 for r in rows))

    def test_pick_and_limits(self):
        for options, expected in [
                (dict(pick=9), 'PASS'), (dict(pick=9, tie=True), 'PASS'), (dict(tie=True), 'FAIL'),
                (dict(ready=2000001), 'PASS'), (dict(times={'raw1': 7757683}), 'PARTIAL'),
                (dict(times={'tls2': 9050630}), 'PARTIAL')]:
            with self.subTest(options=options):
                self.assertEqual(analyze.analyze(streams(**options))[0], expected)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(tmp)
            for side in 'AU':
                (folder/analyze.FILES[side]).write_bytes(self.raw[side])
            for status, code in [('PASS', 0), ('INCOMPLETE', 1)]:
                if code:
                    (folder/analyze.FILES['U']).write_bytes(self.raw['U'][:-4])
                with patch.object(sys, 'argv', [analyze.__file__, tmp]), self.assertRaises(SystemExit) as exit_:
                    runpy.run_path(analyze.__file__, run_name='__main__')
                self.assertEqual(exit_.exception.code, code)
                self.assertIn(status, (folder/'RESULT.md').read_text(encoding='utf8'))
                self.assertEqual(len((folder/'cases.csv').read_bytes().splitlines()), 1 if code else 43)

    def test_invalid(self):
        for side, old, new in [
                ('A', b'v=210', b'v=209'), ('U', b'build=', b'build=0'),
                ('U', b'r=1001', b'r=1003'), ('A', b'g=', b'g=1'),
                ('A', b'count=42', b'count=41'), ('A', b'generation=317', b'generation=319'),
                ('U', b'name=dup', b'name=stale'), ('A', b'CASE A', b'CASE U'),
                ('U', b'mode=19', b'mode=9'), ('A', b'hit=1', b'hit=0'), ('U', b'hits=1', b'hits=0'),
                ('A', b'tail=1 ', b'tail=0 '), ('U', b'rc=-21', b'rc=0'),
                ('U', b'dc=0 ', b'dc=1 '), ('A', b'crc=0 ', b'crc=1 '),
                ('A', b'retry=1', b'retry=0'), ('U', b'retry=1', b'retry=0'),
                ('A', b'again=1', b'again=0'), ('U', b'arms=1', b'arms=2'),
                ('A', b'bus=6144', b'bus=6145'), ('U', b'pairs=6', b'pairs=8'),
                ('A', b'seal=1 ', b'seal=0 '), ('A', b'rate=2 ', b'rate=1 '),
                ('A', b'ctrl=5000', b'ctrl=0'), ('A', b'credit=0', b'credit=1'),
                ('A', b'max=9000', b'max=3100'), ('A', b'proof=150000', b'proof=0'),
                ('A', b'bodyWait=15000', b'bodyWait=30000'), ('A', b'ms=7000 ', b'ms=0 '),
                ('A', b'reject=1', b'reject=0'), ('A', b'aes=4144', b'aes=4143'),
                ('A', b'bulk=3314', b'bulk=3313'), ('A', b'records=829', b'records=828'),
                ('A', b'wire=3418027', b'wire=3418026'), ('A', b'mask=9', b'mask=16'),
                ('A', b'free=8454', b'free=8452'), ('A', b'park=376', b'park=375'),
                ('A', b'grant=8454 free=8454', b'grant=2 free=2'), ('A', b'write=5000000', b'write=0'),
                ('A', b'ms=92000', b'ms=1'), ('A', b'ms=175 ', b'ms=0 '),
                ('A', b'worker=7372', b'worker=0'), ('U', b'ss=6032', b'ss=0'),
                ('U', b'live=0', b'live=1'), ('U', b'rx=30', b'rx=29'),
                ('A', b'hz=186666666', b'hz=200000000'), ('U', b'pass=42', b'pass=41'),
                ('U', b'stop=0/0', b'stop=1/0'), ('A', b'fatal=0', b'fatal=1'),
                ('A', b' !', b''), ('U', b'low=89000 ', b''), ('A', b'rc=0 ', b'rc=0 rc=0 ')]:
            with self.subTest(side=side, old=old):
                self.assertIn(analyze.analyze(replace(self.raw, side, old, new))[0], ('INCOMPLETE', 'FAIL'))

    def test_bad_both(self):
        raw = self.raw
        for s in 'AU':
            raw = replace(raw, s, b'crc=0 ', b'crc=1 ')
        self.assertEqual(analyze.analyze(raw)[0], 'FAIL')

    def test_missing_repeated_aborted(self):
        a = self.raw['A']
        line = a.splitlines(True)[4]
        for buf in [a[:-4], a+line, a.replace(line, b''), a.replace(line, line*2),
                    a+a.splitlines(True)[0], a+b'P4V210 CASE A', a+b'P4V209 READY A !',
                    a+b'HardFault', a+b'SPI11 FAIL', a+b'P4V210 FAULT A r=1001 i=0 !']:
            self.assertIn(analyze.analyze({**self.raw, 'A': buf})[0], ('FAIL', 'INCOMPLETE'))
        self.assertEqual(analyze.analyze({})[0], 'INCOMPLETE')
        self.assertEqual(analyze.analyze(self.raw, extra='stop')[0], 'INCOMPLETE')


class FakePort(contextlib.AbstractContextManager):
    def __init__(self, data, sent, side):
        self.sent, self.side = sent, side
        self.start, sep, suffix = data.partition(b'P4V210 BEGIN')
        self.rest = sep+suffix

    def __exit__(self, *args):
        pass

    @property
    def in_waiting(self):
        return 113

    def read(self, n):
        if not self.start and START in self.sent['A']:
            self.start, self.rest = self.rest, b''
        out, self.start = self.start[:n], self.start[n:]
        return out

    def write(self, b):
        self.sent[self.side].append(b)
        return len(b)


class Capture(unittest.TestCase):
    def simulate(self, raw, keys=(), no_zip=False):
        sent = {'A': [], 'U': []}
        ports = {PORTS[s]: FakePort(raw[s], sent, s) for s in 'AU'}
        clock = [0.]
        keys = iter(keys)

        def advance(dt):
            clock[0] += max(dt, .05)

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as stdout:
            d = Path(tmp)
            verdict = capture.capture(d, PORTS, lambda *args: ports[args], lambda: clock[0],
                                      advance, lambda: next(keys, ''))
            self.assertEqual(sent['U'], [])
            self.assertNotIn('SECRET', stdout.getvalue())
            archive = d/(analyze.LABEL+'_LOGS.zip')
            if no_zip:
                self.assertFalse(archive.exists())
            else:
                with zipfile.ZipFile(archive) as z:
                    for line in z.read('SHA256SUMS.txt').decode().splitlines():
                        digest, name = line.split('  ', 1)
                        self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(), digest)
                    if verdict == 'PASS':
                        for s, name in analyze.FILES.items():
                            self.assertEqual(z.read(name), raw[s])
        return verdict, sent['A']

    def test_capture(self):
        raw = replace(streams(), 'A', b'BOOT A', b'\x1b[32mBOOT A\x1b[0m')
        raw = replace(raw, 'U', b'plan=1', b'pl\r\n[12:34:56.7] an=1')
        self.assertEqual(self.simulate(raw), ('PASS', [START]))
        v, writes = self.simulate(raw, ['']*10+['s', 'q'])
        self.assertEqual(v, 'INCOMPLETE')
        self.assertEqual(writes, [START, b'app p4spibench status\r', b'app p4spibench stop\r'])

    def test_refuse_start(self):
        raw = streams()
        resource = raw['U'].splitlines(True)[1]
        for old, new in [(resource, resource*2), (resource, b''), (b'rx=30', b'rx=29'),
                         (b'v=210', b'v=209'), (b' !', b''), (b'BOOT U', b'BOOT A'),
                         (b'P4V210 BOOT', b'P4V209 BOOT')]:
            with self.subTest(old=old):
                self.assertEqual(self.simulate(replace(raw, 'U', old, new)), ('INCOMPLETE', []))
        self.assertEqual(self.simulate({**raw, 'U': b''}), ('INCOMPLETE', []))
        self.assertEqual(self.simulate({**raw, 'A': b'Authorization: SECRET\r\n'+raw['A']}, no_zip=True),
                         ('INCOMPLETE', []))


class Controlled(unittest.TestCase):
    def test_locations(self):
        ats = bench.board.ats
        node = ats.MASS_STORAGE_USB_PREFIX+'\\TEST'
        for devices, pinned in [({node}, set()), ({ats.ADFU_USB_PREFIX+'TEST'}, set()),
                                ({node, node+'2'}, {node})]:
            with patch.object(ats, 'actions_usb_devices', side_effect=[devices, pinned]), \
                    patch.object(ats, 'eject_mass_storage') as eject:
                with self.assertRaises(RuntimeError):
                    bench.storage()
                eject.assert_not_called()

    def test_controlled_capture(self):
        for fault in ('', 'model', 'busy', 'veto', 'wrong_boot', 'active', 'firmware'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()):
                d = Path(tmp)
                raw = streams()
                if fault == 'wrong_boot':
                    raw = replace(raw, 'U', b'build=', b'build=x')
                if fault == 'firmware':
                    raw = replace(raw, 'A', b'P4V210 CASE', b'P4V210 FAULT')
                clock, events = [0.0], []
                def advance(dt):
                    clock[0] += max(.05, dt)

                class Port(contextlib.AbstractContextManager):
                    def __init__(self, side):
                        self.side = side
                        self.buf = b''
                        self.start, token, rest = raw[side].partition(b'P4V210 BEGIN')
                        self.rest = token+rest

                    def __exit__(self, *args):
                        pass

                    @property
                    def in_waiting(self):
                        return len(self.buf)

                    def read(self, n):
                        chunk, self.buf = self.buf[:n], self.buf[n:]
                        return chunk

                    def write(self, data):
                        raise AssertionError('unexpected raw UART write')

                a, u = Port('A'), Port('U')
                ports = {PORTS['A']: a, PORTS['U']: u}
                def send(p, data):
                    self.assertIs(p, a)
                    events.append(data)
                    if data == bench.STATUS:
                        busy = fault == ('active' if events.count(data) == 2 else 'busy')
                        a.buf += (b'L26 active=1' if busy else bench.IDLE)+b'\r\n'
                    elif data == b'dbg reboot\r':
                        a.buf += a.start
                    elif data == START:
                        a.buf += a.rest
                        u.buf += u.rest

                def reset(cmd):
                    events.append(cmd)
                    u.buf += u.start
                    return len(cmd)

                mod, at = Mock(), Mock()
                at.write.side_effect = reset
                mod.query.return_value = fault != 'model'
                mod.single_location.return_value = bench.LOCATION
                gate = bench.Gate(mod, at, d)
                nodes = {'test'}
                def eject(_):
                    if fault == 'veto':
                        raise RuntimeError()
                    nodes.clear()
                with patch.object(bench, 'storage', lambda: set(nodes)), \
                        patch.object(bench.board.ats, 'eject_mass_storage', eject), \
                        patch.object(bench.board.ats, 'send_line', send), \
                        patch.object(bench.time, 'monotonic', lambda: clock[0]), \
                        patch.object(bench.time, 'sleep', advance):
                    result = capture.capture(d, PORTS, lambda *args: ports[args], lambda: clock[0],
                                             advance, lambda: '', gate)
                mod.query.assert_called_once_with(at, b'AT+CGMM', b'UMA503-V7')
                self.assertEqual(result, 'INCOMPLETE' if fault else 'PASS')
                self.assertEqual(events.count(START), int(fault in ('', 'firmware')))
                if fault in ('model', 'busy', 'veto'):
                    at.write.assert_not_called()
                    self.assertNotIn(b'dbg reboot\r', events)
                else:
                    at.write.assert_called_once_with(b'AT+CFUN=1,1\r\n')
                    self.assertEqual(events.count(b'dbg reboot\r'), 1)
                if not fault:
                    self.assertEqual(events, [bench.STATUS, b'dbg reboot\r', b'AT+CFUN=1,1\r\n',
                                              bench.STATUS, START])
                    with self.assertRaises(RuntimeError):
                        gate.send(a, START)


if __name__ == '__main__':
    unittest.main(verbosity=2)
