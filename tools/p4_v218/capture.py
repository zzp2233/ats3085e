"""One host clock. Readers timestamp complete lines before validation or disk I/O."""
from contextlib import ExitStack
from dataclasses import dataclass
import re
import threading
import time

import serial
from serial.tools import list_ports


@dataclass(frozen=True)
class Line:
    port: int
    ns: int
    data: bytes


class Capture:
    def __init__(self):
        self.stack = ExitStack()
        self.stop = threading.Event()
        self.cv = threading.Condition()
        self.lines = []
        self.threads = []
        self.ports = {}
        self.error = None

    def __enter__(self):
        devices = {p.device: p for p in list_ports.comports()}
        assert devices['COM4'].serial_number == 'A50285BIA'
        for n, role in [(5, 'SERIAL-B'), (6, 'SERIAL-A')]:
            dev = devices['COM%d' % n]
            assert (dev.vid, dev.pid) == (0x1a86, 0x55d2) and role in dev.description
            assert dev.serial_number and dev.serial_number == devices['COM6'].serial_number
        try:
            for n, baud in [(4, 2000000), (5, 115200), (6, 115200)]:
                port = serial.Serial(None, baud, timeout=.025, write_timeout=2)
                port.dtr = port.rts = False
                port.port = 'COM%d' % n
                self.ports[n] = self.stack.enter_context(port)
                thread = threading.Thread(target=self.read, args=(n,), daemon=True)
                thread.start()
                self.threads.append(thread)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        self.stop.set()
        for t in self.threads:
            t.join()
        self.stack.close()
        self.lines.clear()

    def read(self, n):
        port = self.ports[n]
        partial = b''
        try:
            while not self.stop.is_set():
                chunk = port.read(port.in_waiting or 1)
                if not chunk:
                    continue
                parts = (partial + chunk).split(b'\n')
                partial = parts.pop()
                if len(partial) > 65536:
                    raise ValueError('unterminated UART line')
                for line in parts:
                    ns = time.perf_counter_ns()
                    with self.cv:
                        self.lines.append(Line(n, ns, re.sub(rb'\x1b\[[0-9;?]*[A-Za-z]', b'',
                                                              line.strip(b'\r'))))
                        self.cv.notify_all()
        except Exception as exc:
            with self.cv:
                self.error = type(exc).__name__
                self.cv.notify_all()

    def send(self, n, command):
        offset = len(self.lines)
        data = command + (b'\r\n' if n == 5 else b'\r')
        if self.ports[n].write(data) != len(data):
            raise OSError('short UART command')
        return offset

    def wait(self, n, offset, pattern, timeout):
        expr = re.compile(pattern)
        end = time.monotonic() + timeout
        with self.cv:
            while True:
                if self.error:
                    raise OSError(self.error)
                while offset < len(self.lines):
                    entry = self.lines[offset]
                    offset += 1
                    if entry.port == n:
                        m = expr.search(entry.data)
                        if m:
                            return m, entry, offset
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError('COM%d expected %r' % (n, pattern))
                self.cv.wait(left)

    def at(self, command, pattern):
        offset = self.send(5, command)
        m, _, after = self.wait(5, offset, pattern, 6)
        self.wait(5, after, rb'^OK$', 4)
        return m


STAGES = ('START', 'TLS0', 'TLS1', 'BODY0', 'BODY1', 'REPLY', 'CONFIRM', 'END')
MARK = re.compile(rb'V218 ([ABH]) (START|TLS0|TLS1|BODY0|BODY1|REPLY|CONFIRM|END) t=(\d{1,10})$')


def markers(lines, route):
    found = []
    for line in sorted(lines, key=lambda e: e.ns):
        if b'V218 ' not in line.data:
            continue
        m = MARK.search(line.data)
        if not m:
            raise ValueError('malformed or extraneous V218 marker')
        side, stage, tick = m[1].decode(), m[2].decode(), int(m[3])
        expected = 'H' if stage in ('START', 'CONFIRM', 'END') else route
        if side != expected or line.port != (6 if side == 'A' else 4) or tick >= 2**32:
            raise ValueError('wrong timing source')
        found.append((stage, line.port, line.ns, tick))
    if tuple(s for s, *_ in found) != STAGES:
        raise ValueError('missing, reordered or duplicate marker')
    return found


def clock_check(found):
    """Compare intervals measured separately. Only host readings supply the CSV stamps."""
    ns0 = found[0][2]
    stamps = [(ns-ns0)//1000000 for _, _, ns, _ in found]
    jitter = 0.
    for port, unit in [(4, 1), (6, 5)]:
        events = [e for e in found if e[1] == port]
        for pos, a in enumerate(events):
            for b in events[pos+1:]:
                measured = (b[2]-a[2])/1e6
                native = ((b[3]-a[3]) & 0xffffffff)*unit
                jitter = max(jitter, abs(measured-native))
    return stamps, jitter
