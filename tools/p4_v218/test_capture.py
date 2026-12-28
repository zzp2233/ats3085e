import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from capture import Line, STAGES, clock_check, markers
from live import before_put_failure, verify


def example(route):
    events=[]
    for i,stage in enumerate(STAGES):
        side='H' if stage in ('START','CONFIRM','END') else route
        port=6 if side=='A' else 4
        tick=(0xfffffff0+i*(2 if port==6 else 10)) & 0xffffffff
        events.append(Line(port,10**15+10**7*i,('V218 %s %s t=%d'%(side,stage,tick)).encode()))
    return events


class TestCapture(unittest.TestCase):
    def test_clock_and_wrap(self):
        for route in 'AB':
            times,error=clock_check(markers(example(route),route))
            self.assertEqual(times,list(range(0,80,10)))
            self.assertEqual(error,0)

    def test_invalid(self):
        lines=example('A')
        for bad in [lines[:-1],lines+[lines[2]],example('B'),
                    [Line(4,e.ns,e.data) for e in lines],
                    lines[:3]+[Line(6,lines[1].ns-1,lines[3].data)]+lines[4:],
                    lines+[Line(4,10**16,b'V218 H END t=')]]:
            with self.assertRaises(ValueError):
                markers(bad,'A')

    def test_excess_queueing(self):
        lines=example('A')
        lines[-1]=Line(4,lines[-1].ns+100000000,lines[-1].data)
        stamps,error=clock_check(markers(lines,'A'))
        self.assertEqual((stamps[-1],error),(170,100))

    def test_only_known_initial_failure_can_advance(self):
        rows=('0\t4\tV218 H START t=5\n'
              '1\t4\tP4 FILE begin id=test bytes=3393986 part_size=4194304\n'
              '2\t4\tP4 V217 PUT route=LEGACY\n'
              '3\t4\tP4 STAGE SOURCE code=0 value=3393986\n'
              '4\t4\tP4 STAGE INIT code=-1002 value=0\n'
              '5\t4\tP4 FILE result id=test bytes=3393986 ret=-1002 FAIL\n'
              '6\t4\tV218 H END t=88\n')
        with TemporaryDirectory() as folder:
            path=Path(folder)/'events.tsv'
            path.write_text(rows)
            row = dict(test_id='test', route='A')
            self.assertTrue(before_put_failure(path,row))
            for bad in [rows.replace('ret=-1002', 'ret=-1001'), rows.replace('LEGACY', 'ATS_TLS'),
                        rows.split('\n', 1)[1], rows.replace('V218 H END', 'V218 H START')]:
                path.write_text(bad)
                self.assertFalse(before_put_failure(path,row))
            for earlier in ('P4 STAGE PART_RANGE code=0 value=3393986','V218 A TLS0 t=15',
                            'P4 STAGE PUT code=200 value=0'):
                path.write_text('0\t4\t'+earlier+'\n'+rows)
                self.assertFalse(before_put_failure(path,row))

    def test_business_evidence(self):
        events=[b'P4 FILE begin id=test bytes=3393986 part_size=4194304',
                b'P4 V217 PUT route=LEGACY',b'P4 STAGE INIT code=200 value=600',
                b'P4 FILE PROGRESS uploaded=0 contiguous=0 total=3393986 pending=1 done=0',
                b'P4 STAGE PART_RANGE code=0 value=3393986',b'P4 STAGE PUT code=200 value=0',
                b'P4 STAGE INIT code=200 value=200',
                b'P4 FILE PROGRESS uploaded=3393986 contiguous=3393986 total=3393986 pending=0 done=0',
                b'P4 STAGE COMPLETE code=200 value=180',b'P4 STAGE SYNC_SUCCESS code=0 value=3393986',
                b'P4 FILE result id=test bytes=3393986 ret=0 PASS']
        rows=[(4,e) for e in events]
        self.assertEqual(verify(rows,'A',b'test'),'200')
        for bad in [rows[:-1], rows+[rows[5]],rows+[(4,b'P4 STAGE RETRY_INIT code=1 value=1000')]]:
            with self.assertRaises(ValueError):
                verify(bad,'A',b'test')


if __name__=='__main__':
    unittest.main()
