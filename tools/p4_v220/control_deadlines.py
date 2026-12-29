"""Read-only L53/L67 deadline replay and L71/L72 local endurance accounting."""
from pathlib import Path
from types import SimpleNamespace
import io
import json
import re

from init_spi_replay import b, ROOT, digest

ARC = ROOT/'artifacts/board_test/V2/P4_V2_0'
X = b.BASE+0x1000


class Control(b.ats.Device):
    """Run the actual control, exchange and ready wrappers. Model GPIO wait and SPI."""
    def __init__(self, elf):
        super().__init__(elf, SimpleNamespace(stdout=io.BytesIO(bytes(8))))
        with elf.open('rb') as stream:
            image = b.ats.ELFFile(stream)
            symbols = image.get_section_by_name('.symtab')
            for name in ('k_uptime_get_32','swap_ready_wait_timeout','spi_acts_spi2_circular_transfer'):
                for entry in symbols.get_symbol_by_name(name):
                    pc = entry['st_value'] & ~1
                    self.u.hook_add(b.ats.UC_HOOK_CODE,self.io,name,begin=pc,end=pc)
            assert symbols.get_symbol_by_name('shell_at2tx')
            assert symbols.get_symbol_by_name('uart2_acts_irq_config')

    def io(self,u,pc,size,name):
        a,tx,rx,_ = (u.reg_read(reg) for reg in b.R)
        rc = 0
        if name == 'k_uptime_get_32':
            rc = self.millis
        elif name == 'swap_ready_wait_timeout':
            self.waits.append(tx)
            elapsed = 0
            if len(self.waits) == 2:
                elapsed = tx
                rc = -110
            self.millis += elapsed
            u.mem_write(a,b.pack(elapsed*1000))
        else:
            data = bytes(u.mem_read(tx,512))
            self.frames.append(data[2])
            u.mem_write(rx,b.m.frame(7,0x1234,0,0,bytes(15),direction=0xca))
            self.millis += 2
        u.reg_write(b.R[0],rc & 0xffffffff)
        u.reg_write(b.UC_ARM_REG_PC,u.reg_read(b.UC_ARM_REG_LR))

    def deadline(self, command):
        self.waits,self.frames,self.millis = [],[],0
        self.u.mem_write(X,bytes(512))
        # W52 offsets from DWARF for final4k and dvfs4k.
        self.u.mem_write(X+68,b.pack(X+512))
        self.u.mem_write(X+100,b.pack(1234))
        self.u.mem_write(X+202,bytes([13,0,0,1,0]))
        result = self.call('sfile_control',X,command,0,0,0)
        assert result == -110 and self.frames == [command,4], (result,self.frames)
        assert self.u.mem_read(X+203,1) == b'\1'
        assert self.waits == [2000,self.millis-4]
        return self.millis


def read(path):
    events = {}
    for f in ('events.tsv','diagnostic.tsv'):
        for line in (path/f).read_text('utf8').splitlines():
            if not line[:1].isdigit():
                continue
            ns, port, message = line.split('\t',2)
            events[int(ns),int(port),message] = None
    return sorted(events)


def stage(pen,version,build,profile,planned):
    folder = ARC/f'V2.0.{version}'
    path = folder/f'L{pen}'
    manifest = json.loads((folder/build/'build.json').read_bytes())
    assert manifest['sha256'] in (path/'once.lock').read_text()
    assert digest(folder/build/manifest['package']) == manifest['sha256']
    elf = ROOT/'.local/v219'/profile/'base/w52/zephyr/zephyr.elf'
    assert digest(elf) == manifest['elf']
    board = Control(elf)
    limits = {op:board.deadline(op) for op in (3,5)}
    assert limits == {3:35000,5:120000},limits
    rows = read(path)
    def one(port, expr):
        (event,) = [(ns,m) for ns,p,data in rows if p==port and (m:=re.search(expr,data))]
        return event
    start,_ = one(4,'P4 FILE begin')
    device,_ = one(4,'SPI PAIR HOST pairs=4 blocks=8')
    rearm,_ = one(6,'SPI QUIET REARM ret=0')
    rejected,match = one(6,r'partial_pair ret=-216 rx_rem=(\d+) tx_rem=(\d+)')
    halted,_ = one(6,'SPI DMA task suspended ret=-216')
    host,_ = one(4,f'SPI PAIR HOST pairs={planned} blocks={2*planned}')
    init,_ = one(4,'P4 STAGE INIT code=-1002 value=0')
    end,_ = one(4,'P4 FILE result .* ret=-1002 FAIL')
    assert start < device < rearm < rejected < halted < host < init < end
    assert not any(re.search(r'P4 STAGE (PUT|COMPLETE)',msg) for _,_,msg in rows)
    if pen==53:
        origin,_ = one(6,'SPI HTTPS QUIET begin')
        assert device < origin < rearm
        assert abs((host-origin)/1e6 - limits[3]) < 100
    else:
        origin = rearm
        assert abs((host-origin)/1e6 - limits[5]) < 100
    print(f'L{pen} version={manifest["version"]} ELF={manifest["elf"]} '
          f'GROUP_END={limits[3]}ms FINISH={limits[5]}ms UART2 symbols present')
    print(f'  total={(end-start)/1e9:.6f}s pairs={planned} RX/TX={match[1]}/{match[2]} '
          f'rearm_to_reject={(rejected-rearm)/1e6:.3f}ms '
          f'origin_to_host={(host-origin)/1e9:.6f}s halted_to_host={(host-halted)/1e9:.6f}s')


def endurance():
    folder = ARC/'V2.0.21'
    a,c = folder/'L71',folder/'L72'
    previous = (ARC/'V2.0.20/L70/verified.pass').read_text().strip()
    assert all((p/'start.lock').read_text().strip().endswith(previous) for p in (a,c))
    tid = int(re.search(r'paired (\d+)',previous)[1])
    old = (a/'events.tsv').read_text()
    assert f'W52 LOCAL tid={tid+1} bytes=3393986 groups=0 credits=0 resent=0 crc32=00000000' in old
    assert 'SPI PAIR HOST pairs=4 blocks=8' in old and 'SPI PAIR SLAVE pairs=364 blocks=7801' in old
    assert old.index('SPI RX RECOVERY begin') < old.index('SPI RX RECOVERY end') < old.index('ret=-77 FAIL')
    assert 'SPI DMA task suspended' not in old and 'SPI STREAM DONE' not in old
    print(f'L71 previous={tid} tid={tid+1} RECOVERY begin/end local=-77 groups=0 credits=0 4 pairs/8 blocks')
    rows = [line.split('\t',3) for line in (c/'events.tsv').read_text().splitlines()]
    assert {int(n) for n,*_ in rows} == set(range(1,13))
    tids = []
    total = blocks = pairs = 0
    for i in range(1,13):
        msgs = [msg for n,_,_,msg in rows if int(n)==i]
        marker, = [s for s in msgs if s.startswith('W52 LOCAL tid=')]
        match = re.fullmatch(r'W52 LOCAL tid=(\d+) bytes=(3393986) groups=71 credits=707 resent=0 crc32=6abe20cd',marker)
        assert match
        tid = int(match[1])
        tids.append(tid)
        total += int(match[2])
        blocks += 7793 if i==1 else 7790
        pairs += 360
        assert f'SPI PAIR HOST pairs=360 blocks={7793 if i==1 else 7790}' in msgs
        assert f'SPI PAIR SLAVE pairs={pairs} blocks={blocks}' in msgs
        assert msgs.count(f'SPI STREAM DONE tid={tid} bytes=3393986 crc32=6abe20cd') == 1
        assert msgs.count('W52 LOCAL ret=0 PASS') == 1
        assert 'P4 STACK local unused=2740' in msgs
        assert not any(re.search('RECOVERY|RESYNC|FAIL|suspended|reject=',s) for s in msgs)
    assert tids == list(range(tids[0],tids[0]+12))
    assert [int(port) for _,_,port,msg in rows if msg==f'SPI BOOT SYNC PASS tid={tids[0]}'] == [6,4]
    before = (c/'before.txt').read_text().splitlines()
    assert before[0].endswith('unused 3052')
    for n in (1,6,12):
        after = (c/f'after-{n}.txt').read_text().splitlines()
        assert after[0].endswith('unused 2740') and after[1:] == before[1:]
    assert 'recovery log and head unchanged' in (c/'passed.txt').read_text()
    print(f'L72 tid={tids[0]}..{tids[-1]} PASS 12/12 {total} B {pairs} pairs {blocks} blocks '
          'no resends, matched CRC, identical heap checkpoints, stack unused 3052 -> 2740 then stable')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    stage(53,18,'L49/R2','final4k',8)
    stage(67,19,'L66','dvfs4k',9)
    endurance()
