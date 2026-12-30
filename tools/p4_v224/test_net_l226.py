import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net_l226 as l226
from net_l226_refs import guard, r3_ref, write_spans
import net_l226_readback as readback
import net_l226_ordered as ordered


class L226(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = r3_ref()

    def test_r3_registration(self):
        self.assertEqual(len(self.ref['spans']), 26)
        self.assertEqual(self.ref['pair'], l226.PAIR)
        bad = dict(self.ref['plan'], commands=[*self.ref['plan']['commands'],
                                               ['serase', '0x1ee000', '512', '0']])
        with self.assertRaisesRegex(ValueError, 'protected storage'):
            write_spans(bad, 6254912)

    def test_raw_protection_rejects_changed_page_or_second_nvram(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for address, expected in readback.reference_pages(self.ref['fw']).items():
                (out / f'{address:06x}.bin').write_bytes(expected.ljust(512, b'\0'))
            (out / 'user.bin').write_bytes(bytes(8192))
            second = out / 'user-second.bin'
            second.write_bytes(bytes(8192))
            raw = bytes(160)
            (out / 'journal.bin').write_bytes(raw)
            (out / 'readback.json').write_text(json.dumps(dict(journal_sha256=guard.sha(raw), network_capacity_bytes=160)))
            readback.verify(out, self.ref['fw'], 0)
            second.write_bytes(bytes(8191) + b'!')
            with self.assertRaisesRegex(ValueError, 'matching raw NVRAM'):
                readback.verify(out, self.ref['fw'], 0)
            (out / '001000.bin').write_bytes(bytes(512))
            with self.assertRaisesRegex(ValueError, 'parameter mismatch'):
                readback.verify(out, self.ref['fw'], 0)

    def test_release_binds_snapshot_and_requires_first_transfer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / 'stage'
            work.mkdir()
            admission = root / 'admission.json'
            admission.write_text('{}')
            approval = dict(writes=['ats', 'uma'], initial_pair='restore', packages=list(l226.PAIR),
                            attempt='test', pre_install_tid=42, remaining_samples=0)
            policy = dict(approval, task='L226', owner='SolC2', action='write-r3', workspace=str(work),
                          admission_sha256=guard.digest(admission))
            release = root / 'release.json'
            release.write_text(json.dumps(policy))
            sha = approval['operator_release_sha256'] = guard.digest(release)
            l226.authorize(release, sha, approval, 'ats', root, work)
            admission.write_text('{ }')
            with self.assertRaisesRegex(ValueError, 'release binding'):
                l226.authorize(release, sha, approval, 'ats', root, work)
            (work / 'ats-intent.json').write_text(json.dumps(dict(admission_sha256=policy['admission_sha256'])))
            with self.assertRaisesRegex(ValueError, 'previous write'):
                l226.authorize(release, sha, approval, 'uma', root, work)
            (work / 'ats-post-local-verified.json').write_text('{}')
            l226.authorize(release, sha, approval, 'uma', root, work)

    def test_ordered_failure_stops_before_uma_and_blocks_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = MagicMock()
            capture = MagicMock()
            capture.return_value.__enter__.return_value = cap
            receipt = MagicMock(side_effect=ValueError('readiness rejected'))
            adapters = (capture, None, None, None, None, None)
            clock = MagicMock(return_value=10)
            with patch.object(ordered, 'confirm_ats'), patch.object(ordered, 'save_uart'):
                with self.assertRaisesRegex(ValueError, 'readiness rejected'):
                    ordered.ordered(adapters, self.ref, self.ref, Path(tmp), 'ats', 0, (), receipt, clock)
                cap.authorized_send.assert_not_called()
                with self.assertRaisesRegex(ValueError, 'existing ordered acceptance'):
                    ordered.ordered(adapters, self.ref, self.ref, Path(tmp), 'ats', 0, (), receipt, clock)

    def test_ordered_receipts_gate_each_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = MagicMock()
            cap.wait.return_value = None, MagicMock(data=b'W52 LOCAL ret=0 PASS'), None
            capture = MagicMock()
            capture.return_value.__enter__.return_value = cap
            usb = MagicMock(return_value=set())
            clock = MagicMock(return_value=10)
            events = []
            cap.authorized_send.side_effect = lambda port, command: events.append(command) or 0
            adapters = (capture, None, None, None, usb, None)
            with patch.object(ordered, 'confirm_ats', side_effect=lambda *a: events.append(b'dbg reboot') or {}), \
                 patch.object(ordered, 'runtime'), patch.object(ordered.readback, 'capture'), \
                 patch.object(ordered, 'save_uart', side_effect=lambda path, *a: path.touch()), \
                 patch.object(ordered.board.audit, 'local_uart'), patch.object(ordered.time, 'sleep'):
                ordered.ordered(adapters, self.ref, self.ref, Path(tmp), 'uma', 0, (),
                                lambda folder, name: events.append(name), clock)
            self.assertEqual(events, [b'dbg reboot', 'uma-post-ats-ready', b'AT+CFUN=1,1',
                                      'uma-post-uma-ready', 'uma-post-local-intent', b'app p4local',
                                      'uma-post-local-verified'])


if __name__ == '__main__':
    unittest.main()
