import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cli
from evidence import analyze, receipt_state, report
from model import ARCHIVE, canonical, load, plan
from state import State, stage_clock


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.config = plan(load(cli.TEMPLATE))

    def command(self, *argv):
        return subprocess.run([sys.executable,'-B',str(cli.HERE/'cli.py'),*map(str,argv)],
                              capture_output=True,text=True,timeout=30)

    def test_archives_and_idempotent_report(self):
        one, two = self.command('report'), self.command('replay')
        self.assertEqual((one.returncode,two.returncode),(0,0))
        self.assertEqual(one.stdout,two.stdout)
        rows = json.loads(one.stdout)['slots']
        self.assertEqual([x['status'] for x in rows],
                         ['complete'] + ['failed-no-body']*3 + ['written-boot-pending'])
        self.assertEqual([x['spi_first_fault'] for x in rows[:4]], [None,-216,-217,-217])
        self.assertEqual([x['first_handshake'] for x in rows[:4]], ['ready','failed','ready','ready'])
        self.assertTrue(rows[1]['ats_wait_timeout'])
        self.assertTrue(all(x['resync'] for x in rows[2:4]))
        self.assertEqual([x['phase_rows'] for x in rows[:4]], [0]*4)

    def test_pending_restore_and_disabled_commands(self):
        self.assertEqual(self.command('restore-accept','--slot',5).returncode,4)
        for mode in ('live','upload','query-live','flash','reboot','build'):
            result = self.command(mode)
            self.assertEqual(result.returncode,3)
            self.assertIn('action disabled',result.stderr)
        self.assertEqual(self.command().stdout,self.command('plan').stdout)
        self.assertEqual(self.command('live','--confirm','yes').returncode,3)

    def test_replay_under_no_transport_guard(self):
        source = """
import sys
def guard(event, args):
    if event.startswith(('socket.', 'subprocess.')) or event in ('os.system', 'os.startfile'):
        raise RuntimeError('transport forbidden: ' + event)
    if event == 'open':
        path, mode, flags = args
        if flags & 3 or str(path).startswith(chr(92)*2 + '.' + chr(92)):
            raise RuntimeError('write or device open forbidden')
sys.addaudithook(guard)
import cli
sys.exit(cli.main(['replay']))
"""
        result = subprocess.run([sys.executable,'-B','-c',source],cwd=cli.HERE,
                                capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['counts']['complete'],1)

    def test_evidence_missing_and_changed(self):
        with tempfile.TemporaryDirectory(dir=cli.L184_TMP) as folder:
            folder = Path(folder)
            self.assertEqual(analyze(folder,self.config,1)['status'],'evidence-incomplete')
            (folder/'SHA256SUMS.txt').write_text('0'*64+'  ledger.json'+chr(10))
            (folder/'ledger.json').write_text('{}')
            self.assertIn('digest mismatch',analyze(folder,self.config,1)['reason'])
            r = self.command('report','--archive',folder)
            self.assertEqual(r.returncode,2)
            self.assertEqual(json.loads(r.stdout)['counts']['evidence-incomplete'],5)

    def test_receipt_states(self):
        self.assertEqual(receipt_state(None,3393986),'missing-or-unknown')
        self.assertEqual(receipt_state(load(ARCHIVE/'V2.0.24/L178/ledger.json'),3393986),'complete')
        self.assertEqual(receipt_state(load(ARCHIVE/'V2.0.24/L179/ledger.json'),3393986),'absent')
        self.assertEqual(receipt_state({'method':'GET','uploaded':1},3393986),'partial-or-unknown')

    def test_scheduler_concurrency_and_review(self):
        with tempfile.TemporaryDirectory(dir=cli.L184_TMP) as folder:
            state = State(Path(folder),self.config)
            with state.transaction():
                busy = self.command('claim','--workspace',folder,'--slot',1)
                self.assertEqual(busy.returncode,2)
                self.assertIn('another executor',busy.stderr)
            for slot, expected in ((2,2),(1,0),(1,2),(2,2)):
                self.assertEqual(self.command('claim','--workspace',folder,'--slot',slot).returncode,expected)
            self.assertEqual(self.command('ack','--workspace',folder,'--slot',1).returncode,2)
            self.assertEqual(self.command('ack','--workspace',folder,'--slot',1,'--a-review').returncode,0)
            self.assertEqual(self.command('claim','--workspace',folder,'--slot',2).returncode,0)
            changed = copy.deepcopy(self.config)
            changed['timeout_s'] += 1
            with self.assertRaisesRegex(ValueError,'plan content changed'):
                State(Path(folder),changed).snapshot()

    def test_workspace_and_pending_boot(self):
        for path in (cli.L184_TMP, ARCHIVE/'V2.0.29/L182/tmp/review'):
            with self.assertRaises(ValueError):
                cli.workspace(path)
        with tempfile.TemporaryDirectory(dir=cli.L184_TMP) as folder:
            state = State(cli.workspace(Path(folder)),self.config)
            for slot in range(1,5):
                state.claim(slot)
                state.review(slot,'a'*64)
            state.claim(5)
            self.assertEqual(self.command('ack','--workspace',folder,'--slot',5,'--a-review').returncode,2)
            self.assertIsNone(state.snapshot()['slots'][-1]['reviewed'])

    def test_process_exit_keeps_intent(self):
        with tempfile.TemporaryDirectory(dir=cli.L184_TMP) as folder:
            state = State(Path(folder),self.config)
            state.claim(1)
            source = ('import os,sys; from pathlib import Path; from state import State; '
                      'from model import load; s=State(Path(sys.argv[1]),load(Path(sys.argv[2]))); '
                      's.intent(1,"upload","fixture-only"); os._exit(77)')
            child = subprocess.run([sys.executable,'-B','-c',source,folder,str(cli.TEMPLATE)],cwd=cli.HERE)
            self.assertEqual(child.returncode,77)
            self.assertEqual(state.snapshot()['state'],'review-only')
            self.assertEqual(self.command('ack','--workspace',folder,'--slot',1,'--a-review').returncode,2)
            with self.assertRaisesRegex(ValueError,'existing intent'):
                state.intent(1,'upload','different-fixture')
            self.assertEqual(state.snapshot()['intents'][0]['original_id'],'fixture-only')

    def test_clock_and_config(self):
        self.assertEqual(stage_clock(110,170),60)
        with self.assertRaisesRegex(ValueError,'backward'):
            stage_clock(170,110)
        config = copy.deepcopy(self.config)
        config['endpoint_alias']='https://bad'
        with self.assertRaisesRegex(ValueError,'alias'):
            plan(config)

    def test_delayed_local_interface(self):
        import types
        module = types.ModuleType('local_accept')
        received = []
        def stub(argv):
            received.extend(argv)
            return 17
        module.main = stub
        with patch.dict(sys.modules,{'local_accept':module}):
            self.assertEqual(cli.main(['local','status','--example']),17)
        self.assertEqual(received,['status','--example'])


if __name__ == '__main__':
    unittest.main()
