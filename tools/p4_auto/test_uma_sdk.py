import unittest
import json
from pathlib import Path
import tempfile
import uma_sdk as sdk


class GroupAdmission(unittest.TestCase):
    def test_strict_group_and_standalone_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            phase = Path(directory)
            for group in ('L0', 'L0196', 'l196', 'L196 ', 'L194', 'L195', 'L１９６', '../L196'):
                with self.subTest(group=group), self.assertRaises(ValueError):
                    sdk.registered_group(phase, group)
            archive = phase / 'L196'
            archive.mkdir()
            plan = archive / 'plan.txt'
            plan.write_text('example P4-UMA-ONECLICK L196', encoding='utf-8')
            with self.assertRaises(ValueError):
                sdk.registered_group(phase, 'L196')
            plan.write_text('example\nP4-UMA-ONECLICK L196\n', encoding='utf-8-sig')
            self.assertEqual(sdk.registered_group(phase, 'L196'), archive.resolve())

    def test_sdk_intent_group_and_one_shot(self):
        with tempfile.TemporaryDirectory() as directory:
            phase = Path(directory)
            archive = phase / 'L197'
            folder = archive / 'tmp/R1'
            out = folder / 'uma-flash'
            out.mkdir(parents=True)
            (archive / 'plan.txt').write_text('P4-UMA-ONECLICK L197', encoding='utf-8')
            (folder / 'preflash.pass.json').touch()
            (folder / 'uma-install.once.json').write_text(json.dumps(dict(mode='APP_ONLY', sha256=sdk.board.UMA_SHA)))
            launch = folder.parent / 'oneclick.once.json'
            launch.write_text(json.dumps(dict(archive='L196', mode='run')))
            with self.assertRaisesRegex(ValueError, 'matching SDK intent'):
                sdk.round_intent(out, 'L197', phase)
            launch.write_text(json.dumps(dict(archive='L197', mode='run')))
            self.assertEqual(sdk.round_intent(out, 'L197', phase), folder.resolve())
            (folder / 'sdk-enable.once.json').touch()
            with self.assertRaisesRegex(ValueError, 'already enabled'):
                sdk.round_intent(out, 'L197', phase)


class AbootSafety(unittest.TestCase):
    def test_device(self):
        event = dict(path='COM7',locationInfo=sdk.board.UMA_USB,vendorId=0x2ecc,productId=0x3004)
        sdk.verify_device(event)
        for k in event:
            with self.assertRaises(ValueError):
                sdk.verify_device(dict(event, **{k: None}))
        self.assertTrue(sdk.OPTIONS['enableOnce'])
        self.assertFalse(sdk.OPTIONS['usbAutoEnable'])

    def test_only_one_app(self):
        commands = [dict(command=c) for c in 'require require require progress call call partition partition flash'.split()]
        commands[-1].update(partition='app', image='app.bin', imageSize=264128)
        sdk.verify_package(dict(commands=commands))
        for wrong in (commands[:-1], commands+commands[-1:], commands[:-1]+[dict(commands[-1],partition='data')]):
            with self.assertRaises(ValueError):
                sdk.verify_package(dict(commands=wrong))
