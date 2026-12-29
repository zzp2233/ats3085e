"""DL16 five-wire capture for synthetic Q217 POST only. Never sends a UART command."""
import argparse
from binascii import crc_hqx
import json
import os
from pathlib import Path
import re
import struct

import spi_scope as scope


def capture(label, *, keyless_diagnostic=False):
    if keyless_diagnostic is not True:
        raise ValueError('requires both diagnostic images, no credentials or network')
    if not re.fullmatch(r'L[0-9]{2,4}(?:_[0-9]{1,3})?', label):
        raise ValueError('expected Lxx or Lxx_yy')
    folder = scope.ROOT/'.local/spi_scope'/label/'quiet'
    meta = scope.capture(folder, 'dl16:2127672634', 25000000, 20000, keyless_diagnostic=True)
    scope.emit(event='captured', meta=str(meta))
    return meta


def serial_log(directory, port):
    for prefix in ('uart', 'COM'):
        path = (directory/f'{prefix}{port}.tsv').resolve()
        if os.name == 'nt' and not str(path).startswith('\\\\?\\'):
            path = Path('\\\\?\\'+str(path))
        if path.is_file():
            return path.read_bytes()
    raise ValueError(f'missing trace for port {port}')


def uart_pair(log, prefix):
    result = {}
    pattern = prefix+rb' (TX|RX) ([01]) (\d+) ((?:[a-fA-F0-9]{8} ){3}[a-fA-F0-9]{8})'
    for direction in (b'TX', b'RX'):
        for slot in range(2):
            parts = {}
            for d, s, pos, words in re.findall(pattern, log):
                if d == direction and int(s) == slot:
                    if int(pos) in parts:
                        raise ValueError('duplicate frame offset in UART trace')
                    parts[int(pos)] = struct.pack('<4I', *(int(w,16) for w in words.split()))
            if sorted(parts) == list(range(0,512,16)):
                result[direction,slot] = b''.join(parts[i] for i in sorted(parts))
    return result


def compare_trace(directory, pairs):
    host, peer = (serial_log(directory, i) for i in (4,6))
    tids = [int(t) for t in re.findall(rb'QT RESULT tid=(\d+)', host)]
    other = [int(t) for t in re.findall(rb'Q217 (?:BEGIN|PARTIAL) tid=(\d+)', peer)]
    same = len(tids) == 1 and other == tids
    a, b = uart_pair(host, b'QT'), uart_pair(peer, b'Q217')
    def diff(x, y):
        if not x or not y:
            return None
        return sum(i!=j for i,j in zip(x,y))
    # Select the captured pair by its actual ATS TX bytes, irrespective of command IDs.
    where = [i for i in range(len(pairs)-1)
             if all(a.get((b'TX',j)) and pairs[i+j][0] == a[b'TX',j] for j in range(2))]
    first = where[0] if len(where)==1 else 0
    checks = []
    for slot in range(2):
        tx, rx = pairs[first+slot] if first+slot < len(pairs) else (None,None)
        for name, signal, src, dst in (
                ('mosi', tx, a.get((b'TX',slot)), b.get((b'RX',slot))),
                ('miso', rx, b.get((b'TX',slot)), a.get((b'RX',slot)))):
            checks.append(dict(slot=slot, direction=name, tx_to_wire=diff(src,signal),
                               wire_to_rx=diff(signal,dst), tx_to_rx=diff(src,dst)))
    matched = len(where)==1 and same and all(row[k]==0 for row in checks
                                             for k in ('tx_to_wire','wire_to_rx','tx_to_rx'))
    return dict(tid_match=same, partial=b'Q217 PARTIAL' in peer,
                matched_windows=[x+1 for x in where], compared_from=first+1,
                differing_bytes=checks, ok=matched)


def sample(path, start, end, edges):
    if len(edges)!=4096:
        return None
    data = scope.span(path,start,end)
    return bytes(sum(((data>>k)&1) << (7-i) for i,k in enumerate(edges[j:j+8]))
                 for j in range(0,4096,8))


def check(signal):
    if not signal:
        return dict(crc=None, command=None, witness=None)
    n = int.from_bytes(signal[14:16], 'little')
    ok = n <= 480 and crc_hqx(signal[:16+n],65535) == int.from_bytes(signal[510:],'little')
    return dict(crc=ok, command=signal[2] if ok else None,
                witness=signal[504:508] == struct.pack('<I',0xa35ce719))


def analyze(path, trace=None):
    if path.is_dir():
        path, = path.rglob('capture.json')
    info = json.loads(path.read_text(encoding='utf-8-sig'))
    rate = info['frequencyHz']
    if info['status']!='complete' or info.get('actualStopMode','natural')!='natural':
        raise ValueError('incomplete capture')
    channels = {row['channel']:row for row in info['bin']}
    if sorted(channels)!=[1,2,3,4,5] or len(info['bin'])!=5 or rate!=25000000:
        raise ValueError('expected 25 MS/s Q217 channels 1 to 5')
    files = {i:path.parent/f'channel_{i}.bin' for i in channels}
    for i, row in channels.items():
        if row['bytes']!=files[i].stat().st_size or row['bytes']!=(row['validBits']+7)//8:
            raise ValueError('invalid channel size')
    count = min(row['validBits'] for row in channels.values())
    quiet = previous = start = None
    frames, pairs, initial, boot = [], [], [], []
    for pos,high in scope.cs_edges(files[2],count):
        if not high:
            start = pos
            if quiet is None and previous is not None and pos-previous>=8*rate:
                quiet = (pos-previous)/rate
            continue
        gap = start-previous if start is not None and previous is not None else None
        previous = pos
        if start is None or (quiet is None and len(initial)>=6):
            continue
        if pos-start>rate//100:
            raise ValueError('CS low longer than 10 ms')
        clocks = scope.span(files[3],start-1,pos)
        up = list(scope.transitions((clocks>>1) & ~clocks))
        down = (clocks & ~(clocks>>1)) & ((1<<(pos-start))-1)
        hz = round(rate*(len(up)-1)/(up[-1]-up[0])) if len(up)>1 else 0
        tx,rx = (sample(files[i],start,pos,up) for i in (1,4))
        group = initial if quiet is None else frames
        (boot if quiet is None else pairs).append((tx,rx))
        group.append(dict(window=len(group)+1, cs_low=start, cs_high=pos,
                           gap_us=gap*1e6/rate if gap is not None else None,
                           rising=len(up), falling=bin(down).count('1'), hz=hz,
                           ready=scope.span(files[5],start,start+1),
                           cs_to_first_clock_us=up[0]*1e6/rate if up else None,
                           mosi=check(tx), miso=check(rx)))
        if len(frames)==6:
            break
    complete = len(frames)==6 and all(r['rising']==r['falling']==4096 for r in frames)
    valid = complete and all(r[d]['crc'] for r in frames for d in ('mosi','miso'))
    result = dict(sample_hz=rate, samples=count, quiet_seconds=quiet, frames=frames,
                  initial_frames=initial,
                  clocks_complete=complete, crc_complete=valid, ok=valid)
    if len(boot)>=3 and all(tx and rx for tx,rx in boot[:3]):
        tx,rx = zip(*boot[:3])
        cookie = struct.pack('<I',0x42535431)
        valid_boot = (all(f['mosi']['crc'] and f['miso']['crc'] and
                          f['rising']==f['falling']==4096 for f in initial[:3]) and
                      [p[2] for p in tx]==[19,4,4] and [p[2] for p in rx]==[19,19,7] and
                      all(p[4:14]==tx[0][4:14] for p in (*tx,rx[2])) and
                      all(p[4:14]==bytes(10) and p[14:20]==b'\x04\x00'+cookie for p in rx[:2]) and
                      tx[0][16:20]==cookie and rx[2][14:18]==b'\x13\x00\x13\x00' and
                      rx[2][31:35]==cookie)
        end = initial[2]['cs_high']
        stop = initial[3]['cs_low'] if len(initial)>3 else min(count,end+rate//10)
        changes = scope.span(files[5],end-1,stop)
        toggles = (changes^(changes>>1)) & ((1<<(stop-end))-1)
        result['boot'] = dict(ack_matches=valid_boot,
                              next_ready_us=((toggles&-toggles).bit_length()-1)*1e6/rate if toggles else None)
    if trace is not None:
        result['trace'] = compare_trace(trace,pairs)
        result['ok'] = valid and result['trace']['ok']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('capture')
    run.add_argument('round')
    run.add_argument('--keyless-diagnostic', required=True, action='store_true',
                     help='confirm both boards are running synthetic POST images with network disabled')
    read = commands.add_parser('analyze')
    read.add_argument('path', type=Path)
    read.add_argument('--trace', type=Path)
    read.add_argument('--out', type=Path)
    args = parser.parse_args()
    if args.command == 'capture':
        capture(args.round, keyless_diagnostic=args.keyless_diagnostic)
        return
    result = analyze(args.path, args.trace)
    text = json.dumps(result, indent=2)
    if args.out:
        with args.out.open('x', encoding='utf8') as f:
            print(text, file=f)
    print(text)
    if not result['ok']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
