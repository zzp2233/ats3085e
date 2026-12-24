"""用同一份预览校验固件列序，旧工具默认行为由阶段 9 的回归脚本另测。"""
from pathlib import Path
import sys
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from epd_reader_pack import DEFAULT_PANEL, PANELS, pack_fpc_down


class GeometryTest(unittest.TestCase):
    def test_profiles(self):
        self.assertEqual(DEFAULT_PANEL.model, "SE0390NQZ02")
        for model, width, height, size in (("SE0390NQZ02", 540, 800, 54000),
                                           ("SE0368NQW52", 528, 792, 52272)):
            p = PANELS[model]
            self.assertEqual((p.width, p.height, p.page_bytes), (width, height, size))
            page = Image.new("1", (width, height), 255)
            expected = bytearray([255]) * size
            # 首尾列、跨字节边界、最后一个点。逐位对照，不能只看图像尺寸。
            for x, y in [(0, 0), (0, 7), (0, 8), (1, 7), (width-1, 0),
                         (width-1, height-1), (width-2, height-9)]:
                page.putpixel((x, y), 0)
                bit = x * height + height - 1 - y
                expected[bit // 8] &= ~(128 >> (bit % 8))
            self.assertEqual(pack_fpc_down(page, p), bytes(expected))

    def test_wrong_image(self):
        for p in PANELS.values():
            for im in (Image.new("1", (p.height, p.width)), Image.new("L", (p.width, p.height))):
                with self.assertRaises(ValueError):
                    pack_fpc_down(im, p)
        with self.assertRaises(ValueError):
            pack_fpc_down(Image.new("1", (528, 792)))


if __name__ == "__main__":
    unittest.main()
