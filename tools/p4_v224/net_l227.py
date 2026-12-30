"""L227 R04 same-image P0 after a verified local pairing in the same boot."""
import json
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import sys
import threading
import time

import net_l226 as parent
import net_l226_ordered as ordered
import spi_scope
from model import require
from uma_oneclick import bench_lease

ROOT = parent.ARCHIVE.with_name('L227')
ROUND = ROOT / 'L227_R04'
DEVICE = 'dl16:2127672634'
COMMAND = b'p4l225 p0'
persist = parent.persist
ATS_TERMINAL = rb'L225 ATS run=(\d+) open=(-?\d+) close=(-?\d+) released=(\d+)'


def check_ats(match):
    run, opened, closed, released = map(int, match.groups())
    require(run > 0 and (opened, closed, released) == (0, 0, 1),
            f'ATS terminal run={run} open={opened} close={closed} released={released}')


def terminal(raw):
    ats = list(re.finditer(ATS_TERMINAL, raw))
    require(len(ats) == 1, 'missing or ambiguous ATS terminal')
    check_ats(ats[0])
    uma = re.findall(rb'L225 UMA run=(\d+) rc=(-?\d+) P0=(\d+) applied=(\d+) final=(\d+) restore=(-?\d+) overwritten=(\d+)', raw)
    require(len(uma) == 1, 'missing or ambiguous UMA terminal')
    a, u = tuple(map(int, ats[0].groups())), tuple(map(int, uma[0]))
    require(a[0] > 0 and a[0] == u[0], 'ATS/UMA run mismatch')
    require(a[1:] == (0, 0, 1) and u[1:6] == (0, 80, 80, 80, 0), 'OPEN, CLOSE, release or P0 restoration failed')
    return dict(run=a[0], p0=u[2], applied=u[3], final=u[4], overwritten=u[6])


def radio(cap):
    cap.at(b'AT+CEREG?', rb'^\+CEREG:\s*\d+\s*,\s*[15](?:,|\s*$)')
    cap.at(b'AT+CGATT?', rb'^\+CGATT:\s*1\s*$')


def pairing_preflight(cap, adapters, refs, dest, fat, expected, clock, prior_tid):
    _, storage, _, uma, usb, _ = adapters
    cap.guard()
    command = b'app p4local'
    persist(dest / 'local.once.json', dict(command=command.decode(), event_ns=clock()))
    cursor = cap.authorized_send(4, command)
    try:
        _, end, _ = cap.wait(4, cursor, rb'W52 LOCAL ret=-?[0-9]+ (?:PASS|FAIL)', 95)
        require(end.data == b'W52 LOCAL ret=0 PASS', 'local pairing preflight failed')
        time.sleep(12)
        cap.guard()
    finally:
        ordered.save_uart(dest / 'local-uart.tsv', cap.lines[cursor:], clock)
    local = ordered.board.audit.local_uart((dest / 'local-uart.tsv').read_bytes())
    require(local['tid'] > 0 and local['tid'] != prior_tid, 'stale local BOOT/PAIR tid')
    proof = dest / 'local-protection'
    proof.mkdir()
    parent.readback.capture(cap, storage, refs['fw'], proof, fat, 9, expected=expected)
    ordered.runtime(cap, uma)
    require(not usb(None), 'ATS USB changed during local pairing')
    cap.guard()
    persist(dest / 'local-pass.json', dict(event_ns=clock(), local=local,
            uart_sha256=parent.guard.digest(dest / 'local-uart.tsv')))
    return local


def sample(cap, dest, clock):
    paired = parent.install.read_json(dest / 'local-pass.json')
    events = Queue()
    with (dest / 'scope-events.log').open('xb') as archive, (dest / 'scope-launch-stderr.log').open('xb') as err:
        proc = subprocess.Popen([sys.executable, '-B', '-u', str(Path(__file__).resolve()), 'scope'],
                                stdout=subprocess.PIPE, stderr=err)

        def collect():
            for line in proc.stdout:
                archive.write(line)
                archive.flush()
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                events.put(event)
            events.put(None)

        reader = threading.Thread(target=collect)
        reader.start()
        try:
            try:
                event = events.get(timeout=45)
            except Empty:
                raise TimeoutError('scope did not arm in 45 s')
            require(event is not None and event.get('event') == 'armed' and proc.poll() is None,
                    'DL16 not armed')
            cap.guard()
            persist(dest / 'open.once.json', dict(command=COMMAND.decode(), event_ns=clock(), scope=event,
                    local_tid=paired['local']['tid'], local_receipt_sha256=parent.guard.digest(dest / 'local-pass.json')))
            cursor = cap.authorized_send(4, COMMAND)
            match, _, _ = cap.wait(4, cursor, ATS_TERMINAL, 25)
            check_ats(match)
            cap.wait(6, cursor, rb'L225 UMA run=\d+ rc=-?\d+ P0=\d+ applied=\d+ final=\d+ restore=-?\d+', 8)
            time.sleep(2)
            cap.guard()
            ordered.save_uart(dest / 'open-uart.tsv', cap.lines[cursor:], clock)
            result = terminal((dest / 'open-uart.tsv').read_bytes())
            require(proc.wait(timeout=60) == 0, 'scope capture failed')
            meta, = (dest / 'scope').glob('*/capture.json')
            metadata = json.loads(meta.read_text(encoding='utf-8-sig'))
            require(metadata['status'] == 'complete' and metadata['frequencyHz'] == 25000000,
                    'scope metadata incomplete')
            for item in metadata['bin']:
                require(item['validBits'] > 0 and
                        (meta.parent / Path(item['file']).name).stat().st_size == item['bytes'], 'scope bin length')
            result['scope_metadata'] = str(meta.relative_to(dest))
            return result
        finally:
            # Permit the trigger timeout or natural completion and normal session close.
            if proc.poll() is None:
                proc.wait(timeout=170)
            reader.join()


def run():
    require((ROOT / 'BOARD_TEST.md').is_file(), 'L227 operation sheet required')
    refs = parent.r3_ref()
    adapters = ordered.board.adapters(parent.guard.UMA)
    Capture, _, _, uma, usb, _ = adapters
    class DiagnosticCapture(Capture):
        def authorized_send(self, port, command):
            if (port, command) == (4, COMMAND):
                self.guard()
                return super(Capture, self).send(port, command)
            return super().authorized_send(port, command)
    previous = parent.ARCHIVE / 'tmp'
    receipt = parent.install.read_json(previous / 'stages/uma-post-local-verified.json')
    require(receipt['installation_complete'] and receipt['local']['tid'] == 2259417293, 'L226 handoff mismatch')
    expected = parent.install.snapshot(previous / 'admission2')
    r01 = parent.install.read_json(ROOT / 'r01-terminal-review.json')
    require(r01['state'] == 'failed-before-P4-transport' and r01['p4_transport_open_reached'] is False,
            'unreconciled R01 terminal')
    require(not any((ROOT / name).exists() for name in ('L227_R02', 'L227_R03')), 'unexpected intervening rounds')
    clock = ordered.bench_clock()
    start = clock()
    with bench_lease():
        parent.check_writers_idle(uma)
        require(uma.usb_state(ordered.board.UMA_USB) == 'normal' and not usb(None), 'unexpected L226 handoff state')
        ROUND.mkdir(exist_ok=False)
        ats = ROUND / 'ats-ready'
        ats.mkdir()
        status = dict(decision='freeze', stage='ats-ready', start_ns=start)
        with DiagnosticCapture() as cap:
            try:
                cap.fault_start = sys.maxsize
                ordered.board.observe_initial_uart(cap)
                fat = ordered.confirm_ats(cap, adapters, refs, ats, 9, expected, clock)
                status['stage'] = 'uma-restart'
                ordered.runtime(cap, uma)
                cap.guard()
                persist(ROUND / 'uma-boot.once.json', dict(event_ns=clock(), command='AT+CFUN=1,1'))
                cursor = cap.authorized_send(5, b'AT+CFUN=1,1')
                cap.fault_start = cursor
                for marker in refs['markers']:
                    cap.wait(6, cursor, re.escape(marker), 25)
                ordered.runtime(cap, uma)
                status['stage'] = 'local-pairing'
                status['local'] = pairing_preflight(cap, adapters, refs, ROUND, fat, expected, clock,
                                                    receipt['local']['tid'])
                status['stage'] = 'radio-before-open'
                radio(cap)
                cap.guard()
                status['stage'] = 'scope-and-open'
                status.update(sample(cap, ROUND, clock))
                status['stage'] = 'health-after-close'
                ordered.runtime(cap, uma)
                radio(cap)
                cap.guard()
                status.update(decision='p0-pass', stage='complete', p1_eligible=False,
                              p1_reason='No qualified application-range and runtime watchdog/health evidence for priority 79')
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                status['first_error'] = str(exc) or type(exc).__name__
            finally:
                ordered.save_uart(ROUND / 'round-uart.tsv', cap.lines, clock)
                status.update(end_ns=clock(), open_intent=(ROUND / 'open.once.json').is_file())
                persist(ROUND / 'result.json', status)
                print(parent.canonical(status), end='')


if __name__ == '__main__':
    if sys.argv[1:] == ['scope']:
        spi_scope.capture(ROUND / 'scope', DEVICE, 25000000, 20000)
    elif sys.argv[1:] == ['run-r04']:
        run()
    else:
        raise SystemExit('unexpected argument')
