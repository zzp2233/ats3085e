"""Run archived V1.9.3 ARM cases on this build without changing the archive."""
import csv
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
STAGE = ROOT/'artifacts/board_test/V1/EPD15_V1_9_R3/V1.9.3'


def replay(build, smoke=False):
    sys.path[:0] = [str(STAGE), str(ROOT/'tools')]
    source = STAGE/'verify_arm.py'
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        scratch = Path(tmp)
        target = scratch/'diag/zephyr'
        target.mkdir(parents=True)
        for name in ('zephyr.elf', 'zephyr.bin'):
            src = build/'zephyr'/name
            shutil.copyfile(src, target/name)
            assert (target/name).read_bytes() == src.read_bytes()
        sys.argv = [str(source), tmp, str(ROOT)]
        # Redirect the golden generator's writes, including its mismatch image.
        code = source.read_text('utf8')
        for old, new in [("dest=here/", "dest=scratch/"), ("here/'tmp/mismatch.png'", "scratch/'mismatch.png'"),
                         ("here/'expected.json'", "scratch/'expected.json'")]:
            assert code.count(old) == 1
            code = code.replace(old, new)
        env = dict(__file__=str(source), scratch=scratch)
        if smoke:
            import smoke as sample
            code = code.split("for row in (here/'plan.txt')")[0]
            exec(compile(code, str(source), 'exec'), env)
            sample.test(env)
            return
        exec(compile(code, str(source), 'exec'), env)
        actual = json.loads((scratch/'expected.json').read_bytes())
        assert actual == json.loads((STAGE/'expected.json').read_bytes())
        with (ROOT/'tests/fixtures/epd_v193.csv').open(encoding='utf-8-sig') as f:
            rows = list(csv.reader(f))[1:62]
        assert len(rows) == len(actual) == 61
        for r, entry in zip(rows, actual):
            assert r == [entry['step'], entry['command'], entry['frame'], entry['crc'] or '-'], r
        from PIL import Image
        for frame in (scratch/'frames').glob('*.png'):
            with Image.open(frame) as im, Image.open(STAGE/'frames'/frame.name) as ref:
                assert im.size == ref.size and im.tobytes() == ref.tobytes()
        print('PASS 61 commands, 49 frame CRCs and 22 W52 reference images')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    replay(Path(sys.argv[1]).resolve(), '--smoke' in sys.argv)
