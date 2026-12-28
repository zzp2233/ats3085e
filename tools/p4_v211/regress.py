"""L27 synthetic evidence and capture tests. No serial module or device needed."""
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
import recovery
bench.board=Mock(ATS_USB=bench.USB)
bench.board.ats.MASS_STORAGE_USB_PREFIX="storage"
bench.board.ats.ADFU_USB_PREFIX="adfu"

RUN = 1001
PORTS = {'A': ('COM4', 2000000), 'U': ('COM6', 115200)}
START = b'app p4pipebench all\r'


@lru_cache(maxsize=None)
def crc(size, seed):
    if size == 3393986:
        return 0x4d12f801
    return zlib.crc32(bytes((seed+j % 48000) & 255 for j in range(size)))


def streams(times=None,ready=1800000):
    # Independent transcript in host.c / slave211.inc print order.
    times = dict({'raw1':7100000,'raw2':7757682,'tls1':9050629,'tls2':8650000},**(times or {}))
    logs = {s: [] for s in 'AU'}

    def emit(side, tag, body):
        logs[side].append(f'P4V211 {tag} {side} {body} !\r\n')

    for s in 'AU':
        emit(s, 'BOOT', analyze.identity(s))
        if s == 'U':
            emit(s, 'RESOURCE', 'heap=90000 low=89000 rx=30 tx=29 tasks=1')
            logs[s].append('SPI DMA READY L27 SSP2 RX30 TX29\r\nSPI BOOT SYNC V2 ready L27\r\n')
        emit(s, 'READY', analyze.identity(s))
        if s=='A':
            logs[s].append('app p4pipebench all\r\nSPI11 DMA open rx_reload=1 ring=1024 tx_finite=512 rxch=4 txch=3 rev=11c-r5\r\n')
        emit(s, 'BEGIN', f'r={RUN} i=0 count=20 generation=317')

    blocks=11
    for c in analyze.M['cases']:
        i, name, fault = c['id'], c['name'], c['fault']
        mode, tls = c['mode'], c['tls']
        cancel = name == 'expire'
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
        on=int(name in ('tls1','tls2'))
        limit=int(name in ('limit','expire'))
        zero=limit*4
        eaten=257 if cancel else 14403*limit
        short=1 if cancel else 55*limit
        polls=zero+(0 if cancel else short)
        pairs=2*(3+arms+int(name=='stale')+polls)+drop
        sink=f'eat={eaten} sc={crc(eaten,17*i)} shortN={short} zero={zero} age={16 if cancel else 8*limit}'
        bus = 5120*batch+1024*pairs
        blocks+=bus//512+4
        hit = int(fault != 'NONE')
        rc = -21 if cancel else 0
        proof = times.get(name, 0 if cancel else 8000000 if tls else 550000 if limit else 150000)
        ms = proof//1000+(4600 if tls else 150 if cancel else 25)
        body_wait = 0 if cancel else ready if full else 15000
        body_spi = 0 if cancel else batch*5200+(pairs-4)*2110
        wait = body_wait+10000
        dma = batch*5200+pairs*2110
        tail = n % 480 or (480 if n else 0)
        emit('A', 'CASE', key+f'name={name} mode={mode} hz=186666666')
        if ms >= 7000:
            emit('A', 'TICK', f'r={RUN} i={i} ms=7000 tx=1000000 rx=0')
        emit('A', 'FLOW', flow+f'hit={hit} tail={tail}')
        emit('A', 'TIME', key+f'proof={proof} open={1900000*tls} close={400*tls} ms={ms} lo=186666666 hi=186666666')
        emit('A', 'BUS', key+f'bus={bus} batch={batch} seal={seal} pairs={pairs} rate={2*arms} retry={retry} again={drop}')
        emit('A', 'SPI', key+f'dma={dma} ready={wait} bodySpi={body_spi} bodyWait={body_wait} ctrl=4000 credit={80000*limit}')
        emit('A', 'WAIT', key+f'ctrl=5000 arm=0 data={body_wait} seal=0 fetch=5000')
        emit('A', 'DIST', key+f'n={batch+seal+pairs} p50=1024 p95=8192 max=9000 pre=125 post=89')
        emit('A', 'WORK', key+f'fill=0 pack=400 check=400 gap=500 lease={500*tls} write={5000000*tls}')
        emit('A','PIPE',key+f'on={on} start={2975*on} join={2975*on} seen={2970*on} samples={16000*on} moved={1200000*on} high={8190*on}')
        emit('A','SPAN',key+f'span={1200000*on} overlap={1100000*on} block={400000*on} stall={2600000*on} neg={1585000*tls} prep={800000*tls}')
        emit('A','SINK',key+sink+f' polls={polls}')
        if tls:
            emits = turns+1+on*3349
            emit('A', 'LEASE', key+f'park={emits} restore={emits} rx=16 tx=8 mask=9 grant=8454 free=8454 err=0')
            emit('A', 'TLS', key+'plain=3393986 wire=3418027 records=829 tail=2498 aes=4144 bulk=3314 reject=1')
            emit('A', 'MEM', key+'cp=29776 pp=43544 cf=19024 pf=4488 worker=6212 shell=1372')
        else:
            emit('A', 'LEASE', key+'park=0 restore=0 rx=0 tx=0 mask=0 grant=0 free=0 err=0')
            emit('A', 'TLS', key+'plain=0 wire=0 records=0 tail=0 aes=0 bulk=0 reject=0')
            emit('A', 'MEM', key+'cp=0 pp=0 cf=49144 pf=49144 worker=7372 shell=1372')
        emit('A', 'RESULT', key+f'rc={rc} total={ms+44}')
        emit('U', 'CASE', key+f'name={name} mode={mode}')
        emit('U', 'FLOW', flow+f'hits={hit-drop}')
        emit('U', 'BUS', key+f'arms={arms} batch={batch} seal={seal} retry={int(fault in ("ORDER","CRC"))} pairs={pairs}')
        emit('U', 'RING', key+'hz=200 arm=0 resume=0 wait=12')
        emit('U', 'WORK', key+'unpack=0 check=2 copy=0 consume=0')
        emit('U', 'CTRL', key+'ctrl=1 pub=0 wake=2 fallback=0')
        emit('U','SINK',key+sink+f' high={9600*limit} expire={int(cancel)}')
        emit('U', 'MEM', key+f'heap=88900 low=78000 ss=6032 alloc={9600 if mode == 20 else 0} live=0')
        emit('U', 'RESULT', key+f'rc={rc} ticks={ms//5}')

    for s in 'AU':
        if s == 'A':
            logs[s].append(f'SPI11 DMA close blocks={blocks} stop=0/0 rx_starts=1\r\n')
        emit(s, 'END', f'r={RUN} i=0 pass=20 rc=0'+(' ms=92000' if s == 'A' else ''))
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
            self.assertEqual(len(rows), 20)
            self.assertIn('慢值 raw2', report)
            self.assertIn('慢值 tls1', report)
            self.assertIn('5 Mbps', report)
            with (d/'cases.csv').open(encoding='utf-8-sig', newline='') as f:
                saved = list(csv.DictReader(f))
            self.assertEqual(len(saved), 20)
            self.assertEqual(saved[12]['U_RESULT_rc'], '-21')
            self.assertEqual(saved[15]['A_FLOW_crc'], str(0x4d12f801))
            self.assertEqual(saved[15]['physical_slots'], '7460')
            self.assertEqual(saved[14]['U_RING_hz'], '200')
            self.assertEqual(rows[17]['margin_us'], 0)
            self.assertEqual(rows[14]['margin5_us'], 5430377-9050629)
            self.assertTrue(all(0 <= r['padding_B'] < 9600 for r in rows))

    def test_pick_and_limits(self):
        for options, expected in [
                (dict(times={'serial':7900000}), 'PASS'),
                (dict(ready=2000001), 'PASS'), (dict(times={'raw1': 7757683}), 'PARTIAL'),
                (dict(times={'tls2': 9050630}), 'PARTIAL')]:
            with self.subTest(options=options):
                self.assertEqual(analyze.analyze(streams(**options))[0], expected)

    def test_acceleration(self):
        for serial,second,faster in [(7809477,7809476,True),(7809476,7809476,False),
                                     (7900000,7809477,False),(7809477,7809478,False)]:
            with tempfile.TemporaryDirectory() as tmp:
                data=streams(times=dict(tls1=7200000,tls2=second,serial=serial))
                self.assertEqual(analyze.analyze(data,tmp)[0],'PASS')
                self.assertEqual('观察到加速' in (Path(tmp)/'RESULT.md').read_text('utf8'),faster)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(tmp)
            for side in 'AU':
                (folder/analyze.FILES[side]).write_bytes(self.raw[side])
            for status, code in [('INCOMPLETE', 1)]:
                if code:
                    (folder/analyze.FILES['U']).write_bytes(self.raw['U'][:-4])
                with patch.object(sys, 'argv', [analyze.__file__, tmp]), self.assertRaises(SystemExit) as exit_:
                    runpy.run_path(analyze.__file__, run_name='__main__')
                self.assertEqual(exit_.exception.code, code)
                self.assertFalse((folder/'RESULT.md').exists())

    def test_invalid(self):
        for side, old, new in [
                ('A', b'v=211', b'v=210'), ('A', b'join=2975', b'join=2974'),
                ('A', b'seen=2970', b'seen=0'), ('A', b'high=8190', b'high=8193'),
                ('A', b'overlap=1100000', b'overlap=0'), ('U', b'expire=1', b'expire=0'),
                ('U', b'shortN=55', b'shortN=0'), ('A', b'age=16', b'age=15'),
                ('A', b'eat=257', b'eat=256'), ('U', b'zero=4', b'zero=0'),
                ('A', b'neg=1585000', b'neg=0'), ('A', b'prep=800000', b'prep=0'), ('U', b'build=', b'build=0'),
                ('U', b'r=1001', b'r=1003'), ('A', b'g=', b'g=1'),
                ('A', b'count=20', b'count=41'), ('A', b'generation=317', b'generation=319'),
                ('U', b'name=limit', b'name=stale'), ('A', b'CASE A', b'CASE U'),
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
                ('A', b'hz=186666666', b'hz=200000000'), ('U', b'pass=20', b'pass=41'),
                ('A', b'stop=0/0', b'stop=1/0'), ('A', b'fatal=0', b'fatal=1'),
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
                    a+a.splitlines(True)[0], a+b'P4V211 CASE A', a+b'P4V209 READY A !',
                    a+b'HardFault', a+b'SPI11 FAIL', a+b'P4V211 FAULT A r=1001 i=0 !']:
            self.assertIn(analyze.analyze({**self.raw, 'A': buf})[0], ('FAIL', 'INCOMPLETE'))
        self.assertEqual(analyze.analyze({})[0], 'INCOMPLETE')
        self.assertEqual(analyze.analyze(self.raw, extra='stop')[0], 'INCOMPLETE')


class FakePort(contextlib.AbstractContextManager):
    def __init__(self, data, sent, side):
        self.sent, self.side = sent, side
        self.start, sep, suffix = data.partition(b'app p4pipebench all' if side=='A' else b'P4V211 BEGIN')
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
        self.assertEqual(writes, [START, b'app p4pipebench status\r', b'app p4pipebench stop\r'])

    def test_refuse_start(self):
        raw = streams()
        resource = raw['U'].splitlines(True)[1]
        for old, new in [(resource, resource*2), (resource, b''), (b'rx=30', b'rx=29'),
                         (b'v=211', b'v=209'), (b' !', b''), (b'BOOT U', b'BOOT A'),
                         (b'P4V211 BOOT', b'P4V209 BOOT')]:
            with self.subTest(old=old):
                self.assertEqual(self.simulate(replace(raw, 'U', old, new)), ('INCOMPLETE', []))
        self.assertEqual(self.simulate({**raw, 'U': b''}), ('INCOMPLETE', []))
        self.assertEqual(self.simulate({**raw, 'A': b'Authorization: SECRET\r\n'+raw['A']}, no_zip=True),
                         ('INCOMPLETE', []))


class Launcher(unittest.TestCase):
    def fixture(self, base):
        # Only test data are copied. No real launcher, UART or device API in these tests.
        for row in Path(recovery.__file__).with_name('recovery.sha256').read_text().splitlines():
            _,name=row.split('  ',1)
            p=base/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes((bench.ROOT/name).read_bytes())
        out=base/bench.OUT.relative_to(bench.ROOT)
        return out,base/'.local/bench-capture'/recovery.TRACE

    def test_receipt_and_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            out,trace=self.fixture(base)
            first=out/'logs/L27_01'
            self.assertEqual(recovery.verify(base,out),trace)
            with contextlib.redirect_stdout(io.StringIO()):
                bench.receipt(None,trace)
            for p,old,new,check in [
                (trace/'ATS3085E/COM4.log',b'calculate crc b717',b'calculate crc 0717',
                 lambda: recovery.readback(trace,bench.VERSION)),
                (trace/'UMA503/adownload.log',b'SUCCEEDED',b'FAILED',lambda: recovery.readback(trace,bench.VERSION)),
                (trace/'UMA503/adownload.log',b'flash app',b'flash boot',lambda: recovery.readback(trace,bench.VERSION)),
                (trace/'session.log',bench.PIN[bench.A].encode(),b'wrong',lambda:bench.receipt(None,trace)),
                (first/'control.log',b'STOP RuntimeError',b'COM4 sent all',lambda:recovery.prior(first)),
                (first/analyze.FILES['U'],b'SW_RESET',b'P4V211 BEGIN U !',lambda:recovery.prior(first)),
                (first/'pre_A.log',b'run=0',b'run=1',lambda:recovery.prior(first))]:
                with self.subTest(file=p.name,old=old):
                    original=p.read_bytes()
                    self.assertIn(old,original)
                    p.write_bytes(original.replace(old,new))
                    with self.assertRaises(RuntimeError):check()
                    with self.assertRaises(RuntimeError):recovery.verify(base,out)
                    p.write_bytes(original)
            for p in (first/'start.reserved',out/'logs/L27_02',out/'logs/other',trace.parent/'FLASH_20261228_000000'):
                p.touch()
                with self.assertRaises(RuntimeError):recovery.verify(base,out)
                p.unlink()
            (out/'logs/L27.install').unlink()
            with self.assertRaises(RuntimeError):recovery.verify(base,out)

    def test_recover_once_mock_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            out,trace=self.fixture(base)
            (out/'evidence').mkdir()
            (out/'evidence/launch.sha256').write_text('')
            for name in (bench.A,bench.U):(out/name).write_bytes(b'fixture')
            board=Mock()
            mod=board.load_uma.return_value
            mod.validate.return_value=('P4V211 BOOT U '+analyze.identity('U')+' !').encode()
            mod.uart.return_value=contextlib.nullcontext(None)
            def simulate(dest,ports,key,gate):
                self.assertEqual(dest,out/'logs/L27_02')
                self.assertEqual(gate.guard(),trace)
                (dest/'start.reserved').write_text('1')
                with self.assertRaises(RuntimeError):gate.guard()
                return 'PASS'
            with patch.multiple(bench,ROOT=base,OUT=out,DEST=out/'logs/L27_01',board=None), \
                    patch.object(bench,'offline'),patch.object(bench,'flash') as flash, \
                    patch.object(bench,'preflight') as preflight,patch.dict(sys.modules,flash_boards=board), \
                    patch.object(capture,'capture',side_effect=simulate) as run, \
                    patch.object(sys,'argv',['L27','--recover']),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bench.main(),0)
                board.verify_ats_log.assert_called_once()
                mod.check_receipt.assert_called_once()
                for flag in ('--recover','--install-run','--run','--check'):
                    sys.argv[-1]=flag
                    with self.assertRaises(RuntimeError):bench.main()
                preflight.assert_called_once()
                run.assert_called_once()
                flash.assert_not_called()

    def test_install_once_mock_only(self):
        for fail in ('','receipt','check','preflight','download'):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as name:
                base=Path(name)
                out=base/'archive'
                out.mkdir()
                (out/'evidence').mkdir()
                (out/'evidence/launch.sha256').write_text('')
                for filename in (bench.A,bench.U):(out/filename).write_bytes(b'fixture')
                trace=base/'.local/bench-capture/FLASH_test'
                trace.mkdir(parents=True)
                board=Mock()
                mod=board.load_uma.return_value
                mod.validate.return_value=('P4V211 BOOT U '+analyze.identity('U')+' !').encode()
                mod.uart.return_value=contextlib.nullcontext(None)
                events=[]
                def step(action):
                    events.append(action)
                    if action==fail:raise RuntimeError(fail)
                def flash(mode):step(mode.lstrip('-') or 'download')
                old=bench.board
                self.addCleanup(setattr,bench,'board',old)
                with contextlib.ExitStack() as stack:
                    for key,value in dict(OUT=out,ROOT=base,DEST=out/'logs/L27_01',
                                          offline=lambda:None,flash=flash,
                                          preflight=lambda m:step('preflight'),
                                          receipt=lambda m,path:step('receipt')).items():
                        stack.enter_context(patch.object(bench,key,value))
                    stack.enter_context(patch.dict(sys.modules,flash_boards=board))
                    stack.enter_context(patch.object(sys,'argv',['L27','--install-run']))
                    stack.enter_context(patch.object(capture,'capture',lambda *args,**kw:step('capture') or 'PASS'))
                    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                    if fail:
                        with self.assertRaises(RuntimeError):bench.main()
                        self.assertNotIn('capture',events)
                        self.assertEqual(events[-1],fail)
                    else:
                        self.assertEqual(bench.main(),0)
                        self.assertEqual(events,['offline','preflight','check','preflight','download','receipt','preflight','capture'])
                    if 'download' in events:
                        with self.assertRaises(RuntimeError):bench.main()
                        self.assertEqual(events.count('download'),1)
                bench.board=old

class Controlled(unittest.TestCase):
    def test_adapters(self):
        mod=Mock()
        def port(name,vid,pid,channel,serial):
            return Mock(device=name,vid=vid,pid=pid,description=channel,serial_number=serial)
        a=port('COM4',0x403,0x6001,'A','ats')
        at=port('COM5',0x1a86,0x55d2,'SERIAL-B','uma')
        log=port('COM6',0x1a86,0x55d2,'SERIAL-A','uma')
        mod.list_ports.comports.return_value=[a,at,log]
        with patch.object(bench,'digest',side_effect=lambda data:{
                b'ats':'9f4eedb6f1d8391b13681ce16a494fef7b5f9ea20e830e1013d2d1d5e17457a6',
                b'uma':'4698818b5024cc0f9809f605dfd0495541173a0823beb70a9166127671dde964'
                }.get(data,'unknown')):
            bench.adapters(mod)
            for obj,key,bad in ((at,'description','SERIAL-A'),(log,'serial_number','other'),(a,'pid',0)):
                with patch.object(obj,key,bad),self.assertRaises(RuntimeError):bench.adapters(mod)
            mod.list_ports.comports.return_value.append(log)
            with self.assertRaises(RuntimeError):bench.adapters(mod)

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
        success=('', 'rom', 'flap', 'direct_rom')
        for fault in success+('model','busy','veto','wrong_boot','no_drop','changed','active','firmware',
                             'moved','foreign_rom','two_rom','two_normal','both','stuck','unstable',
                             'lost','wrong_model','prior_all','fault_before','late_fault','extra_status',
                             'no_ready','no_marker','bad_guard'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()):
                d = Path(tmp)
                raw = streams()
                if fault=='rom':
                    # Replay the real interrupted boot prefixes, then continue with synthetic logs.
                    for s in 'AU':
                        raw[s]=(bench.DEST/analyze.FILES[s]).read_bytes()+raw[s]
                if fault == 'wrong_boot':
                    raw = replace(raw, 'U', b'build=', b'build=x')
                if fault == 'firmware':
                    raw = replace(raw, 'A', b'P4V211 CASE', b'P4V211 FAULT')
                if fault=='no_ready':raw=replace(raw,'U',b'P4V211 READY',b'missing')
                if fault=='no_marker':raw=replace(raw,'U',b'SPI DMA READY',b'missing')
                clock, events = [0.0], []
                def advance(dt):
                    clock[0] += max(.05, dt)

                class Port(contextlib.AbstractContextManager):
                    def __init__(self, side):
                        self.side = side
                        self.buf = b''
                        self.start, token, rest = raw[side].partition(b'app p4pipebench all' if side=='A' else b'P4V211 BEGIN')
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
                if fault=='prior_all':a.buf=b'app p4pipebench all\r\n'
                ports = {PORTS['A']: a, PORTS['U']: u}
                def send(p, data):
                    self.assertIs(p, a)
                    events.append(data)
                    if data == bench.STATUS:
                        busy = fault == ('active' if events.count(data) == 2 else 'busy')
                        if fault=='rom' and events.count(data)==1:
                            a.buf+=(bench.DEST/'pre_A.log').read_bytes()
                            u.buf+=(bench.DEST/'pre_U.log').read_bytes()
                        else:
                            a.buf += (b'L27 active=1' if busy else bench.IDLE)+b'\r\n'
                        if events.count(data)==2:
                            if fault=='late_fault':u.buf+=b'P4V211 FAULT U !'
                            if fault=='extra_status':a.buf+=bench.IDLE+b'\r\n'
                    elif data == b'dbg reboot\r':
                        nodes.add('test')
                        a.buf += a.start
                        if fault=='fault_before':a.buf+=b'HardFault'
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
                if fault=='wrong_model':mod.query.side_effect=[True,False]
                mod.single_location.return_value = bench.LOCATION
                def usb(prefix):
                    elapsed=clock[0]-getattr(gate,'reboot_time',clock[0])
                    transient=(fault in ('rom','direct_rom') and elapsed<2 or
                               fault=='flap' and 14<elapsed<15 or fault=='stuck')
                    if prefix==mod.ROM:
                        if not at.write.called:return {}
                        if fault=='direct_rom' or b'dbg reboot\r' in events:
                            if fault=='foreign_rom':return {'rom':'wrong'}
                            if fault=='two_rom':return {'r':bench.LOCATION,'s':bench.LOCATION}
                            if transient or fault=='both':return {'rom':bench.LOCATION}
                        return {}
                    if at.write.called and b'dbg reboot\r' not in events and fault!='no_drop':return {}
                    if at.write.called and fault=='changed':return {'other':bench.LOCATION}
                    if at.write.called:
                        if fault=='moved':return {'pinned':'wrong'}
                        if fault=='two_normal':return {'pinned':bench.LOCATION,'more':bench.LOCATION}
                        if transient or fault in ('two_rom','foreign_rom') or fault=='unstable' and int(elapsed)%2:return {}
                        if fault=='lost' and gate.stable:return {}
                    return {'pinned':bench.LOCATION}
                mod.usb.side_effect=usb
                def guard():
                    if fault=='bad_guard':raise RuntimeError('guard')
                gate = bench.Gate(mod, at, d,guard)
                nodes = {'test'}
                def eject(_):
                    if fault == 'veto':
                        raise RuntimeError()
                    nodes.clear()
                with patch.object(bench,'adapters'), patch.object(bench, 'storage', lambda: set(nodes)), \
                        patch.object(bench.board.ats, 'eject_mass_storage', eject), \
                        patch.object(bench.board.ats, 'send_line', send), \
                        patch.object(bench.time, 'monotonic', lambda: clock[0]), \
                        patch.object(bench.time, 'monotonic_ns', lambda: int(clock[0]*1e9)), \
                        patch.object(bench.time, 'sleep', advance):
                    gate.note('receipts '+recovery.TRACE)
                    gate.note('L27_02 recovery L27_01 '+recovery.INDEX)
                    result = capture.capture(d, PORTS, lambda *args: ports[args], lambda: clock[0],
                                             advance, lambda: '', gate)
                if fault in success:
                    logs={s:(d/analyze.FILES[s]).read_bytes() for s in 'AU'}
                    analyze.inventory(d)
                    analyze.acquisition(d,logs)
                    control=d/'control.log'
                    text=control.read_text()
                    if fault=='flap':self.assertGreaterEqual(gate.last_sample-gate.reboot_time,18)
                    for before,after in [('stable_ms=','stable_ms=0 '),(recovery.INDEX,'wrong'),
                                         ('V7 USB disconnected','missing'),('single all reserved','missing')]:
                        control.write_text(text.replace(before,after))
                        with self.assertRaises(analyze.Incomplete):analyze.acquisition(d,logs)
                    control.write_text(text)
                    with patch.object(sys,'argv',[analyze.__file__,tmp]), self.assertRaises(SystemExit) as status:
                        runpy.run_path(analyze.__file__,run_name='__main__')
                    self.assertEqual(status.exception.code,0)
                    self.assertEqual(analyze.analyze(logs,d,controlled=True)[0],'PASS')
                    marks=(d/'timing.csv').read_text().splitlines(True)
                    (d/'timing.csv').write_text(''.join(marks[:-1]))
                    with self.assertRaises(analyze.Incomplete):analyze.inventory(d)
                    self.assertEqual(analyze.analyze(logs,d,controlled=True)[0],'INCOMPLETE')
                if fault!='prior_all':mod.query.assert_called_with(at, b'AT+CGMM', b'UMA503-V7')
                self.assertEqual(result, 'PASS' if fault in success else 'INCOMPLETE')
                self.assertEqual(events.count(START), int(fault in success+('firmware',)))
                if fault in ('model', 'busy', 'veto','prior_all'):
                    at.write.assert_not_called()
                    self.assertNotIn(b'dbg reboot\r', events)
                else:
                    at.write.assert_called_once_with(b'AT+CFUN=1,1\r\n')
                    self.assertEqual(events.count(b'dbg reboot\r'), int(fault not in ('no_drop','wrong_boot')))
                if fault in success:
                    self.assertEqual(events, [bench.STATUS, b'AT+CFUN=1,1\r\n', b'dbg reboot\r',
                                              bench.STATUS, START])
                    with self.assertRaises(RuntimeError):
                        gate.send(a, START)


if __name__ == '__main__':
    unittest.main(verbosity=2)
