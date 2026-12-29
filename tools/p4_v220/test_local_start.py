"""No board access. Check short local-only DL16 captures and fault evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import local_start
from test_quiet_scope import fixture,TRACE
import quiet_scope
from spi_scope import capture


class StartTests(unittest.TestCase):
    def test_geometry(self):
        for config in ({'duration':20000}, {'duration':100,'keyless_diagnostic':True}):
            with self.assertRaises(ValueError):
                capture(None,None,25000000,local_start=True,**config)

    def test_local_frame(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            path = fixture(folder)
            info = json.loads(path.read_text())
            info['bin'] = [c for c in info['bin'] if c['channel']!=4]
            path.write_text(json.dumps(info))
            tx = quiet_scope.uart_pair(quiet_scope.serial_log(TRACE,4),b'QT')[b'TX',1]
            result = local_start.analyze(folder,{(1,'head'):tx[:16],(1,'tail'):tx[-16:]})
            first = next(r for r in result['windows'] if r['edges']==4096)
            self.assertTrue(first['crc'])
            self.assertEqual(first['slots'][1]['head_diff_bits'],0)
            self.assertEqual(first['slots'][1]['tail_diff_bits'],0)
            self.assertEqual(first['slots'][1]['witness'],first['slots'][1]['expected'])

    def test_fault_fields(self):
        self.assertTrue(local_start.FAULT.fullmatch(
            b'SPI RX FAULT slot=1 tail=00000000/00000000/a35ce719/00000000'))
        self.assertIsNone(local_start.FAULT.search(b'SPI PROBE RX slot=0 off=000 le32=0000'))
        for text in (b'SPI PROBE FIRST reason=-217 slot=1 blocks=8 rxrecover=0 resync=0',
                     b'SPI RESYNC required tid=1 peer RX boundary reset',
                     b'SPI RESYNC end tid=1 ret=0 count=2'):
            self.assertEqual(local_start.STATUS.search(text)[0],text)


if __name__=='__main__':
    unittest.main()
