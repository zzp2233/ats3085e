"""Audit L50/L51 physical counters and V219 compound-ARM synthetic budgets."""
import csv
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2] / 'artifacts/board_test/V2/P4_V2_0'
SYNTH = ROOT / 'V2.0.19/guarded_cmp'
PAYLOAD = 3393986
LIMIT_US = PAYLOAD * 8 // 3


def read(path):
    data = path.read_bytes()
    return data.decode('utf16' if data.startswith(b'\xff\xfe') else 'utf-8-sig')


def audit_board(label):
    path = ROOT / 'V2.0.18' / label
    gate, = path.glob('gate_*.log')
    p0, n0 = map(int, re.search(r'same BOOT/PAIR .*?pairs=(\d+) blocks=(\d+)', read(gate)).groups())
    p1, n1 = map(int, re.findall(r'SPI PAIR SLAVE pairs=(\d+) blocks=(\d+)', read(path/'events.tsv'))[-1])
    arms, remainder = divmod(n1 - n0 - 2*(p1 - p0), 10)
    assert not remainder and arms == 834
    sample, = csv.DictReader(read(path/'sample.csv').splitlines())
    assert sample['route'] == 'B' and sample['result'] == 'OK' and int(sample['body_B']) == PAYLOAD
    body = 1000*(int(sample['body1_ms']) - int(sample['body0_ms']))
    # Includes pre- and post-PUT control exchanges, so an upper bound on
    # body clocking, not a decomposition of the time spent waiting for READY.
    shift = 2048*(p1 - p0) + 5120*arms
    print(label, 'gate', p0, n0, 'end', p1, n1, 'ARM', arms,
          'body_us', body, 'all_shift_us', shift, 'outside_shift_at_least_us', body-shift)


def audit_trial(name):
    log = read(SYNTH / ('dual_' + name + '.log'))
    assert log.rstrip().endswith("['dual'] synthetic only")
    row, = [json.loads(line[5:]) for line in log.splitlines() if line.startswith('dual {')]
    pairs, arms = row['pairs'], row['arms']
    assert row['compound'] == arms and row['fetch'] == arms + row['polls']
    assert row['frames'] == 2*pairs + 10*arms
    assert row['decrypted'] == PAYLOAD and row['tx_peak'] <= 9600
    assert row['shift_us'] == 2048*pairs + 5120*arms
    print(name, 'shift_us', row['shift_us'], '3Mbps_remaining_us', LIMIT_US-row['shift_us'],
          'SPI_only_Mbps', round(PAYLOAD*8/row['shift_us'], 5))
    return row


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    for label in ('L50','L51'):
        audit_board(label)
    full, eof, short = map(audit_trial, ('full','eof','checked'))
    assert full['digest'] == eof['digest'] == short['digest']
    assert full['arms'] == 835 and eof['arms'] == 834
    assert full['arm_sizes'] == eof['arm_sizes'] + [[31, 1]]
    assert full['tls_up'] - eof['tls_up'] == 31
    print('PASS model EOF removes only the 31-byte close_notify, no evidence of small-window splitting')
