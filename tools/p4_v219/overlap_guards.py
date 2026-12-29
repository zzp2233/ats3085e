"""Exercise the L89 keyless ARM image's preseal, BIO and READY budget guards."""
import argparse
import io
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'p4_v212'))
from offline import BASE, Device, pack


def verify(out):
    model = out/'model'
    assert not list(model.rglob('p4_local_key.h'))
    assert {'P4_V219_OVERLAP:BOOL=ON', 'P4_V219_COMPACT:BOOL=ON',
            'P4_V219_RING_MODEL:BOOL=ON', 'P4_V217_LIVE:BOOL=OFF'} <= set(
                (model/'CMakeCache.txt').read_text(encoding='utf8').splitlines())
    d = Device(model/'zephyr/zephyr.elf', SimpleNamespace(stdout=io.BytesIO(bytes(8))))
    assert 'p4_local_key' not in d.s
    assert d.sizes['pipe219'] == 4664 and d.sizes['job'] == 0x2744
    assert d.sizes['arena'] == 49160 and d.sizes['put_stack'] == 10240
    d.tick = 100
    record, client, src = BASE+0x1000, BASE+0x2000, BASE+0x3000
    pipe, c = d.s['pipe219'], d.s['batch']
    # Frozen ARM layouts: job.record and the connection's client/timestamps.
    d.u.mem_write(d.s['job']+0x2730, pack(record))
    d.u.mem_write(record+8, pack(9216))
    d.u.mem_write(c+952, pack(client, 100, 100))
    d.u.mem_write(client+24, pack(180000))
    d.u.mem_write(pipe+4648, pack(4608, 4637))
    for n in (0, 1, 360, 4636, 4637, 4638, 4800, 0xffffffff):
        assert d.call('p4_tls_can_preseal219', n) == int(n == 4637)
    d.u.mem_write(pipe+4648, pack(9216, 4637))
    assert not d.call('p4_tls_can_preseal219', 4637)
    # Simulate an ARM accepting only the last suffix of a split record.
    d.u.mem_write(pipe+4648, pack(4608, 123))
    assert d.call('p4_tls_can_preseal219', 123)
    assert not d.call('p4_tls_can_preseal219', 122)
    wire = (bytes(range(256))*19)[:4637]
    d.u.mem_write(src, wire)
    d.u.mem_write(pipe+4640, pack(0, len(wire)))
    for ctx, data, n in ((0, src, 4637), (c, 0, 4637), (c, src, 0),
                         (c, src, 4636), (c, src, 4638), (c, src, 0xffffffff)):
        assert d.call('capture219', ctx, data, n) < 0
    assert d.call('capture219', c, src, len(wire)) == len(wire)
    assert d.u.mem_read(pipe, len(wire)) == wire
    assert d.call('capture219', c, src, len(wire)) < 0
    assert d.call('reject_read219', c, src, 1) < 0
    d.u.mem_write(pipe+4640, pack(0, 2527))
    assert d.call('capture219', c, src, 2527) == 2527
    d.tick = 16000
    d.u.mem_write(pipe+4640, pack(0, 2527))
    assert d.call('capture219', c, src, 2527) < 0
    assert d.words_at(pipe+4640, 1) == (0,)
    # Failure before reaching the GPIO path. Include uptime wraparound.
    for start, tick in ((10, 1509), (10, 9999), (0xfffffff0, 1500)):
        d.tick = tick
        d.call('p4_v219_grant_start', start)
        assert d.call('p4_v217_grant') == -116  # arm-none-eabi newlib ETIMEDOUT
        assert d.u.mem_read(d.s['grant_started219'], 1) == b'\0'
    print('PASS ARM partial credit, tail and full BIO, duplicate/invalid BIO, idle timeout, READY deadline and wrap')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    if not __debug__:
        parser.error('assertions required')
    verify(parser.parse_args().out.resolve())
