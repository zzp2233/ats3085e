import re
import unittest

import net_l227 as l227


class TerminalTest(unittest.TestCase):
    def test_original_failure_is_reported_before_missing_peer(self):
        raw = b'L225 ATS run=0 open=-5 close=0 released=0'
        with self.assertRaisesRegex(ValueError, re.escape('run=0 open=-5 close=0 released=0')):
            l227.terminal(raw)

    def test_matching_p0_terminals(self):
        raw = (b'L225 ATS run=7 open=0 close=0 released=1\n'
               b'L225 UMA run=7 rc=0 P0=80 applied=80 final=80 restore=0 overwritten=3')
        self.assertEqual(l227.terminal(raw), dict(run=7, p0=80, applied=80, final=80, overwritten=3))
        with self.assertRaisesRegex(ValueError, 'run mismatch'):
            l227.terminal(raw.replace(b'UMA run=7', b'UMA run=8'))
