"""Join a single approved C session with independent receiver timestamps."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import zlib
from receiver import REMOTE, M, data, N, generation
from analyze import analyze, FILES


def join(rows, receipts):
    if len(receipts) != len(REMOTE) or len(rows) != len(M['cases']):
        raise ValueError('incomplete remote session')
    run = int(rows[0]['A_CASE_r'])
    result = []
    for c, row, r in zip(REMOTE, rows[M['local']:], receipts):
        i = c['id']
        body = data(c['up'], 0 if c['up'] == N else 17*i)
        expected = dict(case=c['name'], id=i, gen=generation(run, i),
                        run31=run & 0x7fffffff, pair=M['pair'], bytes=len(body),
                        down=c['down'], sha256=hashlib.sha256(body).hexdigest(),
                        crc=zlib.crc32(body))
        if any(r[k] != v for k, v in expected.items()):
            raise ValueError('wrong receiver record '+c['name'])
        if (row['name'] != c['name'] or int(row['U_IO_tx']) != r['bytes']
                or int(row['U_FLOW_recv']) != r['bytes'] or int(row['A_FLOW_crc']) != r['crc']
                or int(row['A_RESULT_state']) not in (0, 2)):
            raise ValueError('unconfirmed stream '+c['name'])
        ns = int(r['first_to_full_ns'])
        ack = ((int(row['U_NET_reply']) - int(row['U_NET_first'])) & 0xffffffff)*5000
        if ns <= 0 or ns > c['seconds']*10**9 or not ack:
            raise ValueError('invalid duration')
        result.append(dict(**expected, send_us=int(row['send_us']),
                           blocked_us=int(row['U_BLOCK_ticks'])*5000,
                           send_to_ack_us=ack, receiver_ns=ns,
                           receiver_Mbps=8000*len(body)/ns, check_ns=r['check_ns'],
                           ack_ns=r['ack_ns'], wall_us=int(row['proof_us']),
                           goal3=int(len(body)*8 >= 3*int(row['proof_us'])) if len(body)==N else '',
                           goal5=int(len(body)*8 >= 5*int(row['proof_us'])) if len(body)==N else ''))
    return result


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('folder', type=Path)
    ap.add_argument('receiver', type=Path)
    args = ap.parse_args()
    d = args.folder
    out = d/'comparison'
    out.mkdir()
    verdict, _ = analyze({s:(d/n).read_bytes() for s,n in FILES.items()},out)
    if verdict not in ('PASS','PARTIAL'):
        raise SystemExit(verdict)
    with (out/'cases.csv').open(encoding='utf-8-sig',newline='') as f:
        rows = list(csv.DictReader(f))
    results = join(rows, [json.loads(l) for l in args.receiver.read_text().splitlines()])
    with (out/'remote.csv').open('x',encoding='utf-8-sig',newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    print('wanForward - wanDirect (us)',results[2]['wall_us']-results[1]['wall_us'])
