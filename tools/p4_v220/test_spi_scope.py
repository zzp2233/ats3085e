"""Device-free DL16 smoke tests. The fake CLI has no serial or USB connection."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import spi_scope as scope


def make_fixture(dest, missing=False):
    # The first CS high interval straddles a packed-byte boundary. Then 3.2 s
    # of quiet at 25 MHz, followed by six 4096-edge windows at 4.167 MHz.
    files = []
    count = 80270001
    for channel in (2, 3, 5):
        bits = bytearray([255 if channel == 2 else 0]) * ((count+7)//8)

        def toggle(pos):
            bits[pos//8] ^= 1 << (pos % 8)

        if channel == 2:
            for k in range(5, 17):
                toggle(k)
        for i in range(6):
            start = 80000017 + i * 30000
            if channel == 2:
                for k in range(start, start+24590):
                    toggle(k)
            if channel == 3:
                for k in range(4095 if missing and i == 5 else 4096):
                    for dt in (2, 3, 4):
                        toggle(start + 6*k + dt)
        (dest/f'channel_{channel}.bin').write_bytes(bits)
        files.append(dict(channel=channel, bytes=len(bits), validBits=count))
    meta = dest/'capture.json'
    meta.write_text(json.dumps(dict(status='complete', frequencyHz=25000000, bin=files)))
    return meta


class ScopeTest(unittest.TestCase):
    def test_complete(self):
        with TemporaryDirectory() as temp:
            result = scope.analyze(make_fixture(Path(temp)))
            self.assertEqual(result['quiet_seconds'], 3.2)
            self.assertTrue(result['clocks_complete'])
            self.assertEqual([r['hz'] for r in result['frames']], [4166667]*6)

    def test_missing_edge(self):
        with TemporaryDirectory() as temp:
            result = scope.analyze(make_fixture(Path(temp), True))
            self.assertFalse(result['clocks_complete'])
            self.assertEqual(result['frames'][-1]['rising'], 4095)

    def test_partial(self):
        with TemporaryDirectory() as temp:
            path = make_fixture(Path(temp))
            (path.parent/'channel_3.bin').write_bytes(b'\x00')
            with self.assertRaisesRegex(ValueError, 'invalid bin size'):
                scope.analyze(path)

    def test_short_capture(self):
        with TemporaryDirectory() as temp:
            result = scope.analyze(make_fixture(Path(temp)), 4)
            self.assertFalse(result['clocks_complete'])
            self.assertEqual(result['frames'], [])

    def test_joint_byte(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/'cs.bin'
            path.write_bytes(b'\xff' * 65536 + b'\x1c')
            self.assertEqual(list(scope.cs_edges(path, 524295)),
                             [(524288, 0), (524290, 1), (524293, 0)])

    def test_cli(self):
        device = 'dl16:unit'
        with TemporaryDirectory() as temp, patch.object(scope.subprocess, 'Popen') as popen:
            dest = Path(temp)/'fake'
            proc = popen.return_value
            proc.poll.return_value = None
            proc.stdin = io.BytesIO()
            proc.stdout = [
                json.dumps(dict(id='device.connect', ok=True, device=dict(
                    deviceId=device, model='DL16', bootloader=False))).encode(),
                json.dumps(dict(id='capture.validate', ok=True, frequencyHz=25000000,
                                durationMs=20000, format='bin', channels=[
                                    dict(id=2, trigger='falling'), dict(id=3, trigger='none'),
                                    dict(id=5, trigger='none')])).encode(),
                b'{"event":"capture.started","captureId":"001"}',
                b'{"event":"error","error":{"code":"mock-abort"}}',
            ]
            with patch.object(scope, 'emit') as emit, self.assertRaisesRegex(RuntimeError, 'mock-abort'):
                scope.capture(dest, device, 25000000, 20000)
            emit.assert_not_called()
            sent = [json.loads(s) for s in proc.stdin.getvalue().splitlines()]
            self.assertEqual([m['method'] for m in sent],
                             ['device.connect', 'capture.validate', 'capture.run', 'session.close'])
            self.assertEqual([i['id'] for i in sent[2]['params']['channels']], [2, 3, 5])
            proc.wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
