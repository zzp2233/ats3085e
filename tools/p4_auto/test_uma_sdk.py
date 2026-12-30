import unittest
import uma_sdk as sdk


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
