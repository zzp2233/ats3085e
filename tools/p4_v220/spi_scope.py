"""DL16 CS, SCLK and READY capture only. Never opens UARTs or sends bench commands."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / 'artifacts/board_test/V2/P4_V2_0/V2.0.20'
BIN = ROOT / '.local/L43-atk-cache/atk-logic-cli.exe'
DLL = Path('C:/Program Files/ATK-Logic')


def emit(**event):
    print(json.dumps(event), flush=True)


def transitions(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


def cs_edges(path, count):
    with path.open('rb') as f:
        prev = None
        for start in range(0, count, 524288):
            n = min(524288, count - start)
            data = int.from_bytes(f.read((n + 7) // 8), 'little')
            if prev is None:
                prev = data & 1
            changes = (data ^ (data << 1 | prev)) & ((1 << n) - 1)
            for bit in transitions(changes):
                yield start + bit, (data >> bit) & 1
            prev = data >> (n - 1) & 1


def span(path, start, end):
    base = start // 8
    with path.open('rb') as f:
        f.seek(base)
        data = int.from_bytes(f.read((end + 7) // 8 - base), 'little')
    return (data >> (start % 8)) & ((1 << (end - start)) - 1)


def analyze(meta, min_quiet=3):
    m = json.loads(meta.read_text(encoding='utf-8-sig'))
    if m['status'] != 'complete' or m.get('actualStopMode', 'natural') != 'natural':
        raise ValueError('incomplete capture')
    rate = m['frequencyHz']
    channels = {d['channel']: d for d in m['bin']}
    files = {i: meta.parent / f'channel_{i}.bin' for i in (2, 3, 5)}
    for i, path in files.items():
        size = path.stat().st_size
        if size != channels[i]['bytes'] or size != (channels[i]['validBits'] + 7) // 8:
            raise ValueError('invalid bin size')
    n = min(channels[i]['validBits'] for i in files)
    rows = []
    quiet = prev = start = None
    for pos, high in cs_edges(files[2], n):
        if not high:
            start = pos
            if quiet is None and prev is not None and pos - prev >= min_quiet * rate:
                quiet = (pos - prev) / rate
            continue
        prev = pos
        if quiet is None or start is None:
            continue
        if pos - start > rate // 100:
            raise ValueError('CS low for more than 10 ms')
        bits = span(files[3], start - 1, pos)
        rises = list(transitions((bits >> 1) & ~bits))
        falls = list(transitions(bits & ~(bits >> 1) & ((1 << (pos - start)) - 1)))
        hz = round(rate * (len(rises) - 1) / (rises[-1] - rises[0])) if len(rises) > 1 else 0
        rows.append(dict(window=len(rows)+1, cs_low=start, cs_high=pos, rising=len(rises),
                         falling=len(falls), hz=hz, ready=span(files[5], start, start+1)))
        if len(rows) == 6:
            break
    complete = len(rows) == 6 and all(x['rising'] == x['falling'] == 4096 for x in rows)
    return dict(sample_hz=rate, samples=n, quiet_seconds=quiet, frames=rows, clocks_complete=complete)


def capture(dest, device, frequency, duration, *, keyless_diagnostic=False, local_start=False):
    # Network transactions use CS/SCLK/READY only. The local-only probe
    # samples MOSI briefly. Both data wires are reserved for synthetic POST.
    if local_start:
        if keyless_diagnostic or duration != 100 or frequency != 25000000:
            raise ValueError('invalid local start geometry')
        channels = (1, 2, 3, 5)
    else:
        channels = (1, 2, 3, 4, 5) if keyless_diagnostic is True else (2, 3, 5)
    cfg = dict(deviceId=device, mode='buffer', frequencyHz=frequency, durationMs=duration,
               thresholdVolts=0.9, triggerPositionPercent=10, format='bin',
               channels=[dict(id=i, trigger='falling' if i == 2 else 'none') for i in channels],
               outputDirectory=str(dest))
    env = dict(os.environ, PATH=str(DLL) + os.pathsep + os.environ['PATH'])
    cli = BIN if BIN.exists() else DLL / BIN.name
    events = Queue()
    dest.mkdir(parents=True, exist_ok=False)
    with (dest/'stderr.log').open('xb') as err:
        proc = subprocess.Popen([str(cli), 'session', '--stdio', '--mode', 'ai'],
                                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)

        def reader():
            try:
                for line in proc.stdout:
                    msg = json.loads(line.decode('utf-8-sig'))
                    if msg.get('event') not in ('output.progress', 'capture.progress'):
                        events.put(msg)
            except (ValueError, UnicodeError):
                events.put(dict(error=dict(code='invalid JSON from CLI')))
            finally:
                events.put(None)

        def send(method, params):
            msg = dict(id=method, method=method, params=params)
            proc.stdin.write((json.dumps(msg)+'\n').encode())
            proc.stdin.flush()

        def wait(key, seconds):
            deadline = time.monotonic() + seconds
            while True:
                try:
                    evt = events.get(timeout=max(0, deadline - time.monotonic()))
                except Empty:
                    raise TimeoutError(key)
                if evt is None:
                    raise RuntimeError('CLI exited')
                if evt.get('ok') is False or evt.get('error') or evt.get('event') == 'error':
                    raise RuntimeError((evt.get('error') or {}).get('code', 'cli error'))
                if key in (evt.get('id'), evt.get('event')):
                    return evt

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            send('device.connect', {'deviceId': device})
            connected = wait('device.connect', 15)['device']
            if connected['deviceId'] != device or connected['model'] != 'DL16' or connected['bootloader']:
                raise RuntimeError('unexpected device')
            send('capture.validate', cfg)
            check = wait('capture.validate', 10)
            if any(check.get(k) != cfg[k] for k in ('frequencyHz', 'durationMs', 'format', 'channels')):
                raise RuntimeError('capture parameters changed')
            send('capture.run', cfg)
            started = wait('capture.started', 15)
            # The controller may now send its own command after pre-trigger fill.
            try:
                wait('capture.finished', duration / 10000 + .15)
            except TimeoutError:
                pass
            else:
                raise RuntimeError('scope already finished before arming')
            emit(event='armed', utc=datetime.now(timezone.utc).isoformat(), raw=str(dest))
            result = wait('capture.finished', 120 + duration / 1000)
            if result['captureId'] != started['captureId']:
                raise ValueError('wrong capture ID')
        finally:
            if proc.poll() is None:
                send('session.close', {})
                proc.wait(timeout=60)
            thread.join(timeout=3)
    meta, = dest.glob('*/capture.json')
    return meta


def main():
    parser = argparse.ArgumentParser()
    cmds = parser.add_subparsers(dest='command', required=True)
    run = cmds.add_parser('capture')
    run.add_argument('round')
    run.add_argument('--device', default='dl16:2127672634')
    run.add_argument('--mhz', type=int, default=25)
    run.add_argument('--duration-ms', type=int, default=20000)
    read = cmds.add_parser('analyze')
    read.add_argument('meta', type=Path)
    args = parser.parse_args()
    if args.command == 'capture':
        if not re.fullmatch(r'L\d{2,4}(?:_\d{2})?', args.round):
            parser.error('expected Lxx or Lxx_yy')
        if args.mhz < 25 or args.duration_ms < 5000:
            parser.error('at least 25 MS/s and 5000 ms required')
        stamp = datetime.now().strftime('scope_%Y%m%d_%H%M%S_%f')
        out = ARCHIVE / args.round / stamp
        raw = ROOT / '.local/spi_scope' / args.round / stamp
        meta = capture(raw, args.device, args.mhz * 1000000, args.duration_ms)
        report = analyze(meta)
        out.mkdir(parents=True, exist_ok=False)
        (out/'summary.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
        report.update(summary=str(out/'summary.json'), meta=str(meta))
    else:
        report = analyze(args.meta)
    emit(event='analyzed', **report)
    return 0 if report['clocks_complete'] else 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        emit(event='error', reason=str(exc))
        raise SystemExit(1)
