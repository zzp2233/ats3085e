"""Synthetic markers on historical bytes for parser tests only."""
from analyze import sample,ORDER,Path
src=Path(__file__).resolve().parents[2]/'.local/board_test/V2/P4_V2_0_R13/V2.0.5/L01/20261226-1545'
base,p=[(src/f'COM{port}_capture.log').read_bytes() for port in (4,6)]
for mode in ORDER:
    n=15 if mode=='A' else 0
    h=base.replace(b'1.00_2612261518',b'1.00_2612261619').replace(b'mode=ready ms=',b'mode=ready-'+(b'1s' if n else b'off')+b' ms=')
    def state(tag,ms,m):
        return f'P4R14 {tag} default=off active=0 focus=1 req=100 cb={m} work={m} paint={m} layout=1 blocked=1 invalid=0 fault=0 ms={ms}\n'.encode()
    h=state('BOOT',0,0)+state('STATUS',10100,0)+state('WAKE',15000,0)+state('STATUS',16100,0)+state('PRE',17000,0)+h
    h+=state('OFF',32482,n)+state('STATUS',44000,n)
    h+=f'\nP4R14 RUN tid=551894027 mode={mode} period={1000 if n else 0} effective={int(bool(n))} rtc=unused setup=0 clean=0 cb={n} work={n} paint={n} invalid=0\nP4R14 TIME tid=551894027 enter=1 transfer=15480 exit=1 total=15482\n'.encode()
    assert sample(h,p,mode)['local_ms']==15482
    for bad in (h.replace(b'clean=0',b'clean=-5'),h.replace(b'ms=44000',b'ms=33000'),h.replace(b'paint='+str(n).encode(),b'paint=2')):
        try:sample(bad,p,mode)
        except AssertionError:pass
        else:raise AssertionError('invalid sample accepted')
print('Synthetic A/B parser and rejection checks PASS, no new board data')
