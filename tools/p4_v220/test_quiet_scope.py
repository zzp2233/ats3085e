"""No hardware. Reconstruct a five-channel capture from the synthetic L42 traces."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import quiet_scope as q

TRACE = q.scope.ARCHIVE/'L42/single-shot'


def fixture(dest, damaged=False):
    host = q.uart_pair(q.serial_log(TRACE,4), b'QT')
    # Move the traced pair to windows 3 and 4 to test content-based alignment.
    slots = (1,1,0,1,1,1)
    count = 225000200 + 6*50000
    channels = []
    for ch in (1,2,3,4,5):
        raw = bytearray([255 if ch==2 else 0]) * ((count+7)//8)
        def flip(pos):
            raw[pos//8] ^= 1<<(pos%8)
        if ch==2:
            for k in range(40,200):
                flip(k)
        for i, slot in enumerate(slots):
            start = 225000200+i*50000
            data = host[b'TX' if ch==1 else b'RX',slot]
            if ch==2:
                for k in range(start,start+45070):
                    flip(k)
            elif ch==5 and i%4<2:
                for k in range(start-80,start+45070):
                    flip(k)
            elif ch in (1,3,4):
                for k in range(4095 if damaged and i==5 else 4096):
                    edge = start+5+11*k
                    if ch==3:
                        for s in range(edge,edge+5):
                            flip(s)
                    elif data[k//8] & (128>>(k%8)):
                        flip(edge)
                if damaged and i==2 and ch==4:
                    flip(start+5)
        (dest/f'channel_{ch}.bin').write_bytes(raw)
        channels.append(dict(channel=ch, bytes=len(raw), validBits=count))
    path = dest/'capture.json'
    path.write_text(json.dumps(dict(status='complete', frequencyHz=25000000, bin=channels)))
    return path


class QuietTests(unittest.TestCase):
    def test_gate(self):
        with patch.object(q.scope, 'capture') as run:
            with self.assertRaises(ValueError):
                q.capture('L88')
            with self.assertRaises(ValueError):
                q.capture('../L88', keyless_diagnostic=True)
            run.assert_not_called()
            with patch.object(q.scope,'emit'):
                q.capture('L88', keyless_diagnostic=True)
            run.assert_called_once_with(q.scope.ROOT/'.local/spi_scope/L88/quiet',
                                        'dl16:2127672634',25000000,20000,keyless_diagnostic=True)

    def test_real_pair_moved(self):
        with tempfile.TemporaryDirectory() as root:
            r = q.analyze(fixture(Path(root)), TRACE)
            self.assertTrue(r['ok'])
            self.assertEqual(r['quiet_seconds'],9)
            self.assertEqual(r['trace']['matched_windows'],[3])
            self.assertEqual(r['frames'][2]['mosi']['command'],5)
            self.assertTrue(all(f['rising']==4096 for f in r['frames']))

    def test_corruption(self):
        with tempfile.TemporaryDirectory() as root:
            r = q.analyze(fixture(Path(root),True), TRACE)
            self.assertFalse(r['ok'])
            self.assertFalse(r['frames'][2]['miso']['crc'])
            self.assertEqual(r['trace']['differing_bytes'][1]['tx_to_wire'],1)
            self.assertEqual(r['frames'][5]['rising'],4095)
            self.assertIsNone(r['frames'][5]['mosi']['crc'])


if __name__=='__main__':
    unittest.main()
