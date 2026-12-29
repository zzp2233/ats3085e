"""Synthetic DL16 bit streams for the V219 control-pair and ten-slot ring."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ring_scope import analyze, pattern


def fixture(path, mode='1', boot=True, *, fault='', at=11, keep=None, partial=False, compact=False):
    path.mkdir(parents=True)
    expected = pattern(mode,boot,compact)
    windows = expected[:keep]
    # Piecewise constant little-endian bit spans. 25 samples per microsecond.
    size = len(windows)*30000+8192
    channels = {k:bytearray([255])*(size//8) for k in (2,3,5)}
    def low(k, start, end, high=0):
        a = start//8
        b = (end+7)//8
        data = int.from_bytes(channels[k][a:b],'little')
        mask = ((1<<(end-start))-1)<<(start%8)
        data = (data & ~mask) | high<<(start%8)
        channels[k][a:b] = data.to_bytes(b-a,'little')
    now = 413
    level = 1
    high_at = 0
    for i,(_,_,mhz,_,slot) in enumerate(windows,1):
        issue = fault if i==at else ''
        if (i>1 and slot==1 and issue!='missing') or issue=='extra':
            if not level:
                low(5,high_at,now-45)
            high_at = now-45
            level ^= 1
        if issue=='rate':
            mhz = 12-mhz
        unit = sum(1<<j for j in range(25) if j*mhz%25 >= 12)
        periods = 4096//mhz
        bits = unit*((1<<(25*periods))-1)//((1<<25)-1)
        if issue=='edge':
            bits |= 7 if mhz==4 else 3
        end = now+periods*25+6
        low(2,now,end)
        low(3,now+3,end-3,bits)
        if issue=='active':
            assert level
            low(5,now+12,now+15)
        now = end+137
    if not level:
        low(5,high_at,size)
    rows = []
    for channel,data in channels.items():
        name = f'channel_{channel}.bin'
        if partial and channel==5:
            data = data[:(end-30)//8]
            name += '.partial'
        (path/name).write_bytes(data)
        rows.append(dict(channel=channel,bytes=len(data),validBits=len(data)*8))
    (path/'capture.json').write_text(json.dumps(dict(
        frequencyHz=25000000,status='complete',actualStopMode='natural',bin=rows)))


class RingTest(unittest.TestCase):
    def sample(self, mode='1',boot=True,**kw):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'L74'/mode
            fixture(path/'capture',mode,boot,**kw)
            return analyze(path,boot=boot)

    def test_first(self):
        report = self.sample()
        self.assertTrue(report['passed'],report['first_error'])
        self.assertEqual((report['windows'],report['expected_grants']),(27,13))
        self.assertEqual([r['ready'] for r in report['frames'][:7]],[1,0,1,0,0,1,1])
        self.assertEqual(report['gaps']['DATA->DATA']['gap_us']['count'],9)

    def test_sixteen(self):
        report = self.sample('16',False)
        self.assertTrue(report['passed'],report['first_error'])
        self.assertEqual((report['windows'],report['expected_grants']),(234,85))
        self.assertEqual(report['windows_by_rate'],{'4000000':10,'8000000':224})
        self.assertEqual(report['gaps']['FETCH2->NEXT']['gap_us']['count'],15)

    def test_compact_sixteen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'capture'
            fixture(path, '16', False, compact=True)
            report = analyze(path, '16', False, compact=True)
            self.assertTrue(report['passed'], report['first_error'])
            self.assertEqual((report['windows'], report['expected_grants']), (214, 56))
            self.assertEqual(report['batch_period_us']['count'], 16)
            self.assertFalse(analyze(path, '16', False)['passed'])

    def test_early_stop(self):
        result = self.sample(keep=12)
        self.assertFalse(result['passed'])
        self.assertEqual(result['first_error']['window'],13)
        self.assertEqual(result['first_error']['reasons'],['sequence_stopped'])

    def test_partial(self):
        result = self.sample(keep=12,partial=True)
        self.assertFalse(result['capture_complete'])
        self.assertEqual(result['windows'],11)
        self.assertEqual(result['first_error']['reasons'],['truncated_window'])

    def test_faults(self):
        for cause,idx,label in [('edge',11,'clock_edges'),('rate',5,'clock_rate'),
                                ('missing',10,'ready_missing'),('extra',11,'ready_unexpected'),
                                ('active',1,'ready_during_cs')]:
            with self.subTest(cause=cause):
                issue = self.sample(fault=cause,at=idx)['first_error']
                self.assertEqual(issue['window'],idx)
                self.assertIn(label,issue['reasons'])


if __name__ == '__main__':
    unittest.main()
