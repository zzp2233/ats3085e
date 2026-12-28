"""No launcher tests or capture writes. Negative field cases only change in-memory inputs."""
import importlib.util
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import analyze as a
import review as v
from regress import Capture, Evidence


class Field(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw=v.originals()

    def test_frozen_first_error(self):
        spec=importlib.util.spec_from_file_location('capture_analyzer',v.OLD/'analyze.py')
        before=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(before)
        before.inventory(v.FIELD)
        self.assertEqual(before.ANSI.sub(b'',self.raw['A']).count(b'app p4pipebench all'),0)
        with self.assertRaisesRegex(ValueError,'subsection not found'):
            before.acquisition(v.FIELD,self.raw)
        with self.assertRaisesRegex(before.Incomplete,'单次命令'):
            before.audit(self.raw,[],[])
        self.assertEqual((v.FIELD/'RESULT.md').read_text('utf8').splitlines()[0],
                         '# P4_V2_0_V2.0.11_L27 INCOMPLETE')

    def test_real_index_and_pass(self):
        evidence=a.acquisition(v.FIELD,self.raw)
        self.assertEqual((evidence['echo_offset'],evidence['echo_size'],evidence['echo_ns']),
                         (39679,57,[196124218000000]))
        self.assertEqual(evidence['tail_ns'],10000000000)
        self.assertEqual(v.index_times(self.raw)['tail_ns'],evidence['tail_ns'])
        verdict,rows=a.analyze(self.raw,controlled=True,source=v.FIELD)
        self.assertEqual((verdict,len(rows)),('PASS',20))
        metrics=v.independent(self.raw,rows)
        self.assertEqual((metrics['delta_serial_us'],metrics['delta_L26_us']),(1344229,1373123))
        self.assertEqual(a.analyze(self.raw)[0],'INCOMPLETE')

    def test_reject_ambiguous_echo(self):
        data=self.raw['A']
        echo=data[39679:39736]
        for bad in (b'',echo[:-1],echo.replace(b'all',b'stop'),echo+b'X',echo+b'\r\n'+echo,
                    echo+b'\r\napp p4pipebench all',echo+b'\r\napp p4pipebench stop',
                    echo.replace(b'[122]',b'[123]'),echo.replace(b'71ma',b'FAIL'),
                    echo.replace(b'\r\n',b'\r\njunk\r\n'),echo.replace(b'\r\n',b'\n'),
                    echo.replace(b'current avg',b'P4V211 FAULT'),echo.replace(b'71ma',b'71ma\r\nall')):
            with self.subTest(change=bad):
                with self.assertRaises(a.Incomplete):
                    a.command_echo(a.ANSI.sub(b'',data.replace(echo,bad)))
        for old,new in [(b'sta[BTC]',b'sta[XXX]'),(b'run=0 case=',b'run=1 case=')]:
            with self.assertRaises(a.Incomplete):a.command_echo(a.ANSI.sub(b'',data.replace(old,new)))

    def test_reject_index_and_control(self):
        original=Path.open
        for name,old,new in [
            ('timing.csv','196184343000000,END','196184342999999,END'),
            ('timing.csv','196184343000000,END,0,0',''),
            ('timing.csv','196124218000000,A','196124202000000,A'),
            ('timing.csv',',A,39679,57',',A,39680,57'),
            ('timing.csv',',U,7972,114',',U,7972,113'),
            ('control.log','COM4 sent all','COM4 sent status'),
            ('control.log','COM4 sent all','COM4 sent all\n196124203000000 COM4 sent all'),
            ('control.log','stable_ms=14109','stable_ms=2999'),
            ('start.reserved','196123890000000','196124203000000')]:
            path=v.FIELD/name
            text=path.read_text('utf8')
            self.assertIn(old,text)
            def altered(p,*args,**kw):
                if p==path:return io.StringIO(text.replace(old,new))
                return original(p,*args,**kw)
            with self.subTest(change=old),patch.object(Path,'open',altered):
                with self.assertRaises(a.Incomplete):a.acquisition(v.FIELD,self.raw)

    def test_reject_corrupt_field_records(self):
        for side,old,new in [('U',b'crc=3076042422',b'crc=3076042423'),('U',b'zero=14',b'zero=13'),
                             ('A',b'seen=2975',b'seen=0000'),('A',b'overlap=1287798',b'overlap=9999999'),
                             ('A',b'free=8898',b'free=8896'),('U',b'live=0',b'live=1'),
                             ('U',b'fatal=0 stop=0',b'fatal=1 stop=0')]:
            with self.subTest(change=old):
                self.assertIn(old,self.raw[side])
                altered={**self.raw,side:self.raw[side].replace(old,new,1)}
                self.assertEqual(a.analyze(altered,controlled=True,source=v.FIELD)[0],'FAIL')


if __name__=='__main__':
    unittest.main(verbosity=2)
