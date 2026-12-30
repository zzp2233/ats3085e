"""Exercise L185 locally without loading hardware clients."""

import contextlib
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

if __package__:
    from . import local_accept as local
    from .model import ARCHIVE
else:
    import local_accept as local
    from model import ARCHIVE

STAGE = ARCHIVE / 'V2.0.29'
TMP = STAGE / 'L185/tmp'
ATS_SHA = 'ff24049d35ec67f4f4fc60e9f48b0d93e9af0032625ad1d68d7eba78f564ae46'
UMA_SHA = '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b'
VERSION = '1.00_2612291336'


def fixture():
    return dict(mode='simulation', authorized=True, stages=list(local.STEPS), evidence_sha256='a' * 64)


def invoke(*args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = local.main(args)
    return code, json.loads(output.getvalue())


def archived(pen, verb='replay'):
    return invoke(verb, '--archive', str(STAGE / pen), '--ats-version', VERSION,
                  '--ats-sha', ATS_SHA, '--uma-sha', UMA_SHA)


class HistoricalReplay(unittest.TestCase):
    def test_l175(self):
        code, report = archived('L175')
        self.assertEqual((code, report['decision']), (0, 'accepted-historical'))
        self.assertEqual(report['ats']['actual_operations'], 26)
        self.assertEqual(report['ats']['crc_pairs'], 8)
        self.assertEqual(report['protection']['records'], 192)
        self.assertEqual(report['protection']['stages']['after-uma']['fat_entries'], 92)
        self.assertIsNone(report['protection']['stages']['post-local']['fat_entries'])
        self.assertEqual(report['local']['tid'], 2990821935)
        self.assertEqual(report['local']['bytes'], local.SIZE)
        self.assertEqual(report['local']['uart_echo_to_pass_ns'], 19469812100)
        self.assertEqual((code, report), archived('L175'))

    def test_l182(self):
        code, report = archived('L182')
        self.assertEqual((code, report['decision']), (0, 'freeze'))
        self.assertEqual(report['uma']['write'], 'app-only-complete')
        self.assertEqual(report['uma']['boot'], 'pending')
        self.assertEqual(report['uma']['observed_usb'], 'rom-only')
        self.assertEqual(report['local'], 'pending')
        self.assertEqual(report['protection']['records'], 199)
        self.assertEqual(report['protection']['stages']['after-ats']['fat_entries'], 96)
        self.assertEqual((3, report), archived('L182', 'status'))

    def test_missing_and_changed_evidence(self):
        evidence = local.Evidence(STAGE / 'L175')
        name = 'tmp/ats-flash/COM4.log'
        evidence.pins[name] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'evidence digest changed'):
            local.archived_status(evidence, VERSION, ATS_SHA, UMA_SHA)
        del evidence.pins[name]
        with self.assertRaisesRegex(ValueError, 'missing pinned evidence'):
            local.archived_status(evidence, VERSION, ATS_SHA, UMA_SHA)

    def test_missing_or_invalid_local_terminal(self):
        raw = local.Evidence(STAGE / 'L175').read('tmp/local-uart.tsv')
        for original, altered in ((b'W52 LOCAL ret=0 PASS', b'W52 LOCAL ret=-1 FAIL'),
                                  (b'SPI BOOT SYNC PASS tid=2990821935;', b'SPI BOOT SYNC PASS tid=1;'),
                                  (b'SPI11 DMA close blocks=7793 stop=0/0', b'SPI11 DMA close blocks=7793 stop=1/0'),
                                  (b'app p4local', b'P4 STAGE PUT'),
                                  (b'resent=0 crc32=6abe20cd', b'resent=1 crc32=6abe20cd')):
            with self.subTest(marker=original), self.assertRaises(ValueError):
                local.local_uart(raw.replace(original, altered))

    def test_chain_anchor_mismatch(self):
        evidence = local.Evidence(STAGE / 'L175')
        stage = 'protection/after-ats/'
        values = local.effective_values(evidence.read(stage + 'user.bin'))
        log = evidence.read(stage + 'journal.bin')
        for bad in (log[:-1], bytes(1) + log[1:], log[:-1] + bytes((log[-1] ^ 1,))):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                local.journal_state(bad, values)

    def test_uart_lf_crlf_and_embedded_cr(self):
        raw = local.Evidence(STAGE / 'L175').read('tmp/local-uart.tsv')
        first, rest = raw.split(b'\n', 1)
        augmented = first + b'\n' + first.split(b'\t', 2)[0] + b'\t6\tbackground\rtext\n' + rest
        self.assertEqual(local.local_uart(augmented), local.local_uart(raw))
        self.assertEqual(local.local_uart(augmented.replace(b'\n', b'\r\n')), local.local_uart(raw))
        for malformed in (b'broken', b'', b'   ', b'1\tbad\tdata'):
            with self.subTest(malformed=malformed), self.assertRaisesRegex(ValueError, 'invalid UART TSV row 2'):
                local.local_uart(first + b'\n' + malformed + b'\n' + rest)


class Simulation(unittest.TestCase):
    def test_default_plan_and_live_block(self):
        self.assertEqual(invoke()[1]['mode'], 'plan')
        self.assertEqual(invoke('live')[0], 3)

    def test_fail_closed_on_gate(self):
        with tempfile.TemporaryDirectory(dir=TMP) as tmp:
            workspace = Path(tmp)
            for override in (dict(mode='live'), dict(authorized=False), dict(stages=list(reversed(local.STEPS))),
                             dict(stages=list(local.STEPS[:-1])), dict(evidence_sha256='')):
                with self.subTest(override=override), self.assertRaises(ValueError):
                    local.simulate_once(workspace, dict(fixture(), **override), self.fail)
            self.assertEqual(list(workspace.iterdir()), [])

    def test_interruption_leaves_original_intent(self):
        with tempfile.TemporaryDirectory(dir=TMP) as tmp:
            workspace = Path(tmp)
            calls = []

            def interrupt(command):
                self.assertTrue((workspace / 'simulated-local.once.json').is_file())
                calls.append(command)
                raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                local.simulate_once(workspace, fixture(), interrupt)
            intent = workspace / 'simulated-local.once.json'
            original = intent.read_bytes()
            self.assertFalse((workspace / 'simulated-local.result.json').exists())
            with self.assertRaisesRegex(ValueError, 'reconcile original'):
                local.simulate_once(workspace, fixture(), self.fail)
            self.assertEqual(intent.read_bytes(), original)
            self.assertEqual(calls, ['app p4local'])

    def test_concurrent_same_workspace(self):
        with tempfile.TemporaryDirectory(dir=TMP) as tmp:
            workspace = Path(tmp)
            ready = Barrier(2, timeout=5)
            calls = []

            def worker():
                ready.wait()
                try:
                    return local.simulate_once(workspace, fixture(), calls.append)['decision']
                except ValueError as exc:
                    self.assertIn('existing local intent', str(exc))
                    return 'blocked'

            with ThreadPoolExecutor(2) as pool:
                outcomes = list(pool.map(lambda _: worker(), range(2)))
            self.assertCountEqual(outcomes, ['simulated-once', 'blocked'])
            self.assertEqual(calls, ['app p4local'])

    def test_archive_is_not_simulation_output(self):
        with self.assertRaisesRegex(ValueError, 'dedicated simulation'):
            local.simulate_once(STAGE / 'L175', fixture(), self.fail)


if __name__ == '__main__':
    unittest.main()
