"""File-only authorization for a single interrupted L27 preparation."""
import hashlib
import re
from pathlib import Path

from analyze import ANSI, FATAL, FILES, OLD, identity

TRACE = 'FLASH_20261227_234611_400923'
INDEX = 'ed5fd6a447d665e5db82d6891012b6b835ee11e2787a3fb49665c9aeb5ac4173'
IDLE = b'L27 active=0 run=0 case=0 pass=0 rc=0 fatal=0'
LOCATION = 'Port_#0013.Hub_#0001'
LOCK = 'L27.recover'
SEGMENT = 'L27_02'
RESERVATION = (TRACE+' '+INDEX+'\n').encode('ascii')


def require(ok, label):
    if not ok:
        raise RuntimeError('recovery '+label)


def prior(folder):
    control = (folder/'control.log').read_text('utf8').splitlines()
    stamps, events = zip(*(row.split(' ', 1) for row in control))
    require(list(map(int, stamps)) == sorted(map(int, stamps)) and events == (
        'receipts '+TRACE, 'COM4 + COM6 recording, COM6 receive only', 'CGMM exact UMA503-V7',
        'ATS storage safe eject requested', 'prior ATS status idle, run=0, pass=0',
        'one ordinary V7 reset, fresh evidence starts',
        'V7 USB disconnected in reset, one ordinary ATS reboot',
        'STOP RuntimeError changed V7 USB'), 'unexpected control history')
    require(not (folder/'start.reserved').exists() and
            'INCOMPLETE' in (folder/'RESULT.md').read_text('utf8').splitlines()[0], 'previous start or result')
    for side in 'AU':
        pre = ANSI.sub(b'', (folder/('pre_'+side+'.log')).read_bytes())
        raw = ANSI.sub(b'', (folder/FILES[side]).read_bytes())
        if side == 'A':
            require(pre.count(b'L27 active=') == 1 and IDLE in pre.splitlines()
                    and b'dbg reboot' in raw, 'old idle or reboot')
            marker = ('P4V211 READY A '+identity('A')+' !').encode()
            require(pre.count(marker) == 1, 'old ATS identity')
            pre = pre.replace(marker, b'')
        else:
            require(b'SW_RESET' in raw and b'Running in normal booting mode' in raw, 'old V7 reset')
        for data in (pre, raw):
            require(data and not OLD.search(data) and not FATAL.search(data)
                    and not re.search(rb'P4V|p4pipebench\s+(?:all|stop)|SPI11 DMA open', data), 'old activity')


def readback(trace, version):
    data = (trace/'ATS3085E/COM4.log').read_bytes()
    banner = re.search(rb'\bVer[0-9.]+-adfu\b', data, re.I)
    require(banner, 'ADFU')
    body, end, boot = data[banner.end():].partition(b'finshed:a=1')
    require(end and re.search(rb'Version Name:\s*'+re.escape(version.encode())+rb'\s', boot), 'ATS version')
    crcs = re.findall(rb'off-0x(\w+), size=0x(\w+), source data crc (\w+)\s+calculate crc (\w+)', body)
    offsets = {0x1000, 0x4000, 0x24000, 0x1db000, 0x1eb000, 0x200000, 0x400000, 0xa40000}
    require(len(crcs) == 8 and {int(c[0], 16) for c in crcs} == offsets and
            all(src.lower() == dst.lower() and int(n, 16) > 0 for _, n, src, dst in crcs), 'ATS CRC')
    ops = re.findall(rb'(erase|write) start (\w+), size (\w+)', body)
    require({op for op, _, _ in ops} == {b'erase', b'write'} and
            all(int(a, 16)+int(n, 16) <= 0xbe0000 for _, a, n in ops), 'ATS boundary')
    log = (trace/'UMA503/adownload.log').read_bytes()
    writes = re.findall(rb'<COM\d+> processing command \[(?:flash |erase|fuse)[^\]]*\]', log)
    statuses = re.findall(rb'"status"\s*:\s*"([^"]+)"', log)
    require(writes == [b'<COM7> processing command [flash app app.bin]'] and
            b'<COM7> (flasher) program "app" done.' in log and b'<COM7> all finished. total time:' in log
            and statuses[:2] == [b'ONLINE', b'CONNECTING'] and statuses[-2:] == [b'SUCCEEDED', b'OFFLINE']
            and set(statuses[2:-2]) == {b'RUNNING'}, 'APP_ONLY')


def verify(root, out, reserved=False):
    """Reject unrelated receipts, any extra segment, or a competing reservation."""
    logs = out/'logs'
    history = root/'.local/bench-capture'
    trace = history/TRACE
    require(max(history.glob('FLASH_*')) == trace, 'not latest receipt')
    required = {'L27.install', 'L27_01'}
    if reserved:
        required.update((LOCK, SEGMENT))
        dest=logs/SEGMENT
        require((logs/LOCK).read_bytes() == RESERVATION and dest.is_dir() and dest.resolve()==dest
                and not (dest/'start.reserved').exists(), 'already started')
        allowed=set(FILES.values())|{'control.log','pre_A.log','pre_U.log','timing.csv'}
        require(all(p.is_file() and p.name in allowed for p in dest.iterdir()), 'unknown new segment files')
        if (dest/'control.log').exists():
            control=(dest/'control.log').read_bytes()
            require(not re.search(rb'STOP|all reserved|COM4 sent (?:all|stop)',control),'new activity')
    require({p.name for p in logs.iterdir()} == required, 'unknown or reserved segment')
    data = Path(__file__).with_name('recovery.sha256').read_bytes()
    require(hashlib.sha256(data).hexdigest() == INDEX, 'index')
    expected = {name: h for h, name in (row.split('  ', 1) for row in data.decode().splitlines())}
    files = [logs/'L27.install']
    for base, dirs in ((trace, {'ATS3085E','UMA503'}), (logs/'L27_01', set())):
        require(base.resolve() == base, 'redirected evidence')
        children=list(base.iterdir())
        require({p.name for p in children if p.is_dir()} == dirs, 'unexpected evidence directory')
        files.extend(p for p in children if not p.is_dir())
        for name in dirs:
            sub=base/name
            require(sub.resolve()==sub,'redirected receipt')
            files.extend(sub.iterdir())
    require({p.relative_to(root).as_posix() for p in files} == expected.keys(), 'evidence set')
    for p in files:
        require(p.resolve() == p and hashlib.sha256(p.read_bytes()).hexdigest() ==
                expected[p.relative_to(root).as_posix()], 'evidence '+p.name)
    prior(logs/'L27_01')
    return trace


def reserve(out):
    logs = out/'logs'
    with (logs/LOCK).open('xb') as marker:
        marker.write(RESERVATION)
    dest = logs/SEGMENT
    dest.mkdir()
    return dest
