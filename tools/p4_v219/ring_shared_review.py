"""Count reads of each CRC16 table during s212_exchange, using synthetic data only."""
from collections import Counter
from pathlib import Path
import tempfile

from ring_live_review import FullPeer, Upload, b, inspect, m, v


def trace(elf, peer, name, root, ctx, ca):
    m.Board = FullPeer
    folder = root/name
    folder.mkdir()
    d = Upload(elf,ctx,ca,'good',peer,folder,8193)
    dev = d.board
    with peer.open('rb') as f:
        syms = v.ELFFile(f).get_section_by_name('.symtab')
        exchange, = syms.get_symbol_by_name('s212_exchange')
        first = exchange['st_value'] & ~1
        last = first+exchange['st_size']
        tables = [s['st_value'] for s in syms.iter_symbols()
                  if s.name.startswith('table.') and s['st_size']==512]
    ram = 0x7e041bfc
    xip = 0x8037dd28
    assert sorted(tables)==([ram,xip] if name=='L76' else [ram])
    if name=='L77':
        assert dev.sym['swap_crc'] == dev.sym['p4_ring_crc219']
    reads = Counter()

    def count(cpu,access,addr,size,value,base):
        pc = cpu.reg_read(v.PC)
        lr = cpu.reg_read(v.LR)
        if first <= pc < last or (base == ram and first <= lr < last):
            assert size==2 and not addr%2
            reads[base] += 1

    for base in tables:
        assert dev.cpu.mem_read(base,512) == dev.cpu.mem_read(ram,512)
        dev.cpu.hook_add(v.unicorn.UC_HOOK_MEM_READ,count,base,begin=base,end=base+511)
    # BOOT has already executed swap_crc before the table hooks were installed.
    dev.cpu.ctl_remove_cache(0x7e041570,0x7e04159c)
    assert d.execute() == (0,1,0,2,1)
    assert d.proofs == [(0,len(d.data),b.SHA(d.data))]
    r = d.report()
    # Each ten-slot ARM validates both the ten-byte FILE10 stamp and the
    # 16-byte frame header, even when the payload in a slot is empty.
    expected = 260*r['arms']+r['tls_up']
    assert reads == {xip if name=='L76' else ram:expected}, (reads,expected)
    print(name,'arms',r['arms'],'TLS bytes',r['tls_up'],'XIP reads',reads[xip],
          'RAM reads',reads[ram],'payload',d.proofs[0],flush=True)
    return r


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    base = Path(__file__).resolve().parents[2]/'.local/v219'
    elf, new = inspect(base/'l77',base/'l76')
    old = base/'l76/release_peer/image/app.elf'
    assert b.SHA(old.read_bytes())=='799724e7221eb65eff5664828aa2c3646f88f6b2054513a2f1f7b3ec6ca9eccf'
    assert b.SHA(new.read_bytes())=='59fe1191565d5ee2a686d336ae7047ad4ff3d1f9aab2bb9962b90031b16f68c5'
    with tempfile.TemporaryDirectory(dir=base/'l77') as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root,'RSA',chain=True)
        old_report = trace(elf,old,'L76',root,ctx,ca)
        new_report = trace(elf,new,'L77',root,ctx,ca)
        assert old_report == new_report
    print('PASS L76/L77 identical frame counts, lengths and TLS plaintext')


if __name__ == '__main__':
    main()
