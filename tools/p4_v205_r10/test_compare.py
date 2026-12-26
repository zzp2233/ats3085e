from pathlib import Path
from compare import ORDER,TAG,sample,compare
import json
p=Path(__file__).resolve().parent/Path('../../.local/board_test/V2/P4_V2_0_R9/V2.0.5/evidence')
def data(name):return next(p.glob('*_offline_'+name)).read_bytes()
e=json.loads(data('results.jsonl').splitlines()[1])
h=data('COM4.log')[:e['host_offset']]
s=data('COM6.log')[:e['peer_offset']]

a=sample(h,s,'A')
print(a)
assert a[2]==16526
for h1,p1 in ((h,s+b'\nSPI11 STOP'),(h.replace(b'credits=707',b'credits=706'),s),(h,s.replace(b'ror=0',b'ror=1'))):
    try:sample(h1,p1,'A')
    except ValueError:pass
    else:raise AssertionError()
print('R9 log replay and fault rejection PASS')
print('Synthetic B tag only, no B board data')
b=sample(h,s.replace(TAG['A'],TAG['B']),'B')
assert b[1:]==a[1:]
print('Synthetic decision tests')
assert compare([[m,0,100 if m=='A' else 99] for m in ORDER])==[1,1]
assert compare([[m,0,100] for m in ORDER])==[0,0]
