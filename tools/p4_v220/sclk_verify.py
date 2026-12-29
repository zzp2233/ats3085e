"""Run linked signed POST dispatch with emulated GPIO and bounded transfer calls."""
from argparse import ArgumentParser
from pathlib import Path
from struct import unpack

from l45_spi_review import Host, b, PAD, legacy_put, digest, FieldReceiver, ROOT, capture, rx

SCLK = PAD-8


def replay_events():
    """Exercise the R10 classifier. L53 retained counts only, not descriptor addresses."""
    archive = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.18'
    for pen, code in ((53,-1002),(56,-1001)):
        stats = (archive/f'L{pen}/diagnostic.tsv').read_text(encoding='utf8')
        events = (archive/f'L{pen}/events.tsv').read_text(encoding='utf8')
        assert f'INIT code={code} value=0' in events
        assert 'P4 STAGE PUT' not in events and 'P4 STAGE COMPLETE' not in events
        start, rearm = [int(row.split()[0]) for row in stats.splitlines() if 'QUIET' in row]
        if pen == 53:
            assert 'partial_pair ret=-216 rx_rem=2 tx_rem=480' in stats
            assert 'SPI DMA task suspended ret=-216' in stats
        else:
            assert '-216' not in stats and 'SPI PAIR SLAVE' in events
        print(f'L{pen} quiet={(rearm-start)/1e9:.6f}s INIT={code} no PUT or COMPLETE')
    elf = b.UMA/'.local/v218/timing/image/app.elf'
    assert digest(elf) == 'e8c9b9047b37450a4864be6dd27573437adffa3538ae87568ff4c84015e035c3'
    fields = dict(map60=0x9e,map61=0x9d)
    clean = capture('http-post_20261228_215320_503098', False)
    assert FieldReceiver(elf,fields).receive(clean) == 0
    board = FieldReceiver(elf,fields,partial=True)
    # L45 supplies a plausible descriptor order. L53 only specifies residual counts.
    trace = list(unpack('<17I',board.trace))
    trace[2] = 0x60014000+2
    trace[3] = 0x90014000+480
    trace[10] = board.sym['ld_rx']+64+510
    trace[11] = board.sym['lc_tx1']+64+32
    trace[16] = board.sym['lc_tx_desc']
    board.trace = b.pack(*trace)
    edges = board.edges
    assert board.receive(clean[:1022]+bytes(2)) == -216
    assert board.snapshots == 20 and board.rebuilds == 0 and board.edges == edges
    assert board.cpu.mem_read(board.word(rx.TRACE + 256),13) == b'partial_pair\0'
    print('PASS R10 timing simulated RX rem=2 TX rem=480 partial_pair -216,',
          '20 snapshots, READY delta=0, no rebuild. Full pair returns 0.')


class PadHost(Host):
    def __init__(self, elf, rc, original=0x3103):
        super().__init__(elf, rc)
        self.u.mem_write(SCLK, b.pack(original))
        self.clocks = []

    def boundary(self, u, pc, size, name):
        if name == 'sfile_run_context':
            self.clocks.append(self.words_at(SCLK, 1)[0])
        super().boundary(u, pc, size, name)


def verify(elf):
    for explicit in (False, True):
        for clock, mosi in ((0x3103,0x3103),(0x3100,0x3103),(0x3103,0x3100),(0x2103,0x2103)):
            for rc in (0, -77, -110):
                dev = PadHost(elf,rc,clock)
                blocked = (clock & 15)!=3 or (mosi & 15)!=3
                assert dev.post(explicit,mosi) == (-1002 if blocked or rc else 0)
                assert dev.clocks == ([] if blocked else [0x2103])
                assert dev.calls == ([] if blocked else [(2300000,0x1103)])
                assert dev.words_at(SCLK,1) == (clock,)
        print('PASS POST', 'ATS_TLS' if explicit else 'LEGACY',
              '12 cases SCLK=2103 MOSI=1103 2300000Hz, restore both, no resend')
    for rc in (0,-77,-110):
        dev = PadHost(elf,rc)
        assert legacy_put(dev) == (-1002 if rc else 0)
        assert dev.clocks == [0x3103] and dev.words_at(SCLK,1) == (0x3103,)
    print('PASS PUT LEGACY 3 cases SCLK=MOSI=3103 4000000Hz, no resend',digest(elf))


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('elf', type=Path)
    if not __debug__:
        parser.error('assertions required')
    args = parser.parse_args()
    replay_events()
    verify(args.elf.resolve())
