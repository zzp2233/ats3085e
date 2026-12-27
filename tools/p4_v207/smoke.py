"""Make L23's small offline NOR inputs. Reuse existing FP32 glyphs verbatim."""
from hashlib import sha256
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT/'artifacts/board_test'
INPUTS = ARCHIVE/'V2/P4_V2_0/V2.0.7/L23'
FONT = ARCHIVE/'V1/EPD14_V1_8/01/NOR/EPD8'
TITLE = '小船夜航'
BOOK = ''.join(f'# {i} {name}\n' + (text+'\n')*7 for i, (name, text) in enumerate([
    ('渡口', '天色静了，小船从渡口向前。'),
    ('夜航', '月光在水上，河灯在岸边。'),
    ('清晨', '太阳升起，远山下是村庄。'),
], 1))
UI = '书架续读从头短按选择长按确认上一页目录字号存书签回书签返回书架返回正文阅读菜单> '


def subset(size):
    buf = (FONT/f'F{size}.BIN').read_bytes()
    count = int.from_bytes(buf[4:6], 'little')
    assert buf[:4] == b'FP32' and len(buf) == 8+168*count
    chars = set(BOOK+TITLE+UI)-{'\n'}
    entries, bits = [], []
    for i in range(count):
        entry = buf[8+i*8:16+i*8]
        ch = chr(int.from_bytes(entry[:4], 'little'))
        if ch in chars:
            entries.append(entry)
            pos = 8+8*count+160*i
            bits.append(buf[pos:pos+160])
            chars.remove(ch)
    assert not chars, chars
    return buf[:4]+struct.pack('<H', len(entries))+buf[6:8]+b''.join(entries+bits)


def files():
    txt = BOOK.encode()
    catalog = f'20723|TXT|{TITLE}|L23.TXT|{sha256(txt).hexdigest()}\n'
    return {'EPD15/BOOKS.TXT': catalog.encode(), 'EPD8/L23.TXT': txt,
            'EPD8/F24.BIN': subset(24), 'EPD8/F32.BIN': subset(32)}


def test(env):
    media = env['media']
    media.clear()
    for name, data in files().items():
        assert (INPUTS/name).read_bytes() == data
        media['/NOR:/'+name] = data
    env['env']['hook']('system_request_fast_standby', lambda *_: 0)
    env['env']['hook']('system_clear_fast_standby', lambda *_: 0)
    env['start']()
    crc = []
    for cmd in ['ui shelf', 'ui move', 'ui select', 'ui move', 'ui standby', 'wake',
                'lock', 'flow prev', 'reader close', 'flow resume 1']:
        if cmd == 'wake':
            assert env['op'](43, 0, lambda: (env['call']('epd_ui_woke', 0), 0)[1]) == 'busy-release'
        elif cmd == 'lock':
            assert env['call']('epd_transfer_begin') == 0
            assert env['call']('epd_submit', 0) == -16
            env['call']('epd_transfer_end')
            continue
        else:
            env['command'](cmd)
        if cmd not in ('ui standby', 'reader close'):
            value, length = env['env']['crc_events'].pop(0)
            assert length == 52272
            crc.append(value)
            print(cmd, '%08x' % value)
        assert not env['env']['handles']
    assert len(set(crc[:4])) == 4 and crc[4:] == [crc[3], crc[2], crc[2]]
    print('PASS simulated standby callback, EPD busy, return to page, close and resume')


if __name__ == '__main__':
    for name, data in files().items():
        target = INPUTS/name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            assert target.read_bytes() == data
        else:
            target.write_bytes(data)
        print(name, len(data), sha256(data).hexdigest())
