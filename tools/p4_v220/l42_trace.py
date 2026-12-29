"""Offline replay of the L31_16 dual-UART whitelist with R10 partial-pair traces."""
import argparse
import binascii
import json
import re
import struct
import sys
from pathlib import Path

from l42_audit import OLD

sys.path.insert(0, str(OLD.parent/'L31_07'))
from run_quiet import CRC, decode


SLOT = rb'QT S ([01]) block=(\d+) ctrl=([0-9a-f]{8}) status=([0-9a-f]{8}) selected=(\d+) completed=(\d+) pending=([0-9a-f]{8}) rxrem=(\d+) txrem=(\d+)'
EVENT = rb'QT E (\d+) cmd=(\d+) half=(\d+) wait_us=(\d+)'
RESULT = rb'QT RESULT tid=(\d+) hold_ms=(\d+) groups=(\d+) crc=([\da-f]{8}) samples=(\d+) ret=(-?\d+)'
PARTIAL = rb'Q217 PARTIAL tid=(\d+) slot=(\d+) first_seen=(\d+) first_done=(\d+) ready=(\d+)/(\d+)'
NEXT = rb'Q217 NEXT pre_rx=([\da-fA-F]{8}) pre_tx=([\da-fA-F]{8}) end_rx=([\da-fA-F]{8}) end_tx=([\da-fA-F]{8})'
BEGIN = rb'Q217 BEGIN tid=(\d+) slot=(\d+) scale=(\d+) rc=(-?\d+)'
QUIET = rb'SPI HTTPS QUIET begin tid=(\d+) finish=(\d+) first=(\d+)'
QEND = rb'SPI HTTPS QUIET end status=(\d+) ticks=(\d+)'
REARM = rb'SPI QUIET REARM ret=(-?\d+) count=(\d+) slot=(\d+)'
DMA_FIELDS = [
    ('rxcsr txcsr rxcmd txcmd sta', rb'[0-9a-fA-F]{8}'),
    ('top fifo ien timeout', rb'[0-9a-fA-F]{8}'),
    ('rxsrc rxdst txsrc txdst map60 map61', rb'[0-9a-fA-F]{8}'),
    ('rx_rem tx_rem rx_run tx_run eor busy rne tnf rfl_raw tfl_raw ror tur', rb'\d+')]
DMA = [b' '.join(key.encode()+b'='+pattern for key in fields.split()) for fields, pattern in DMA_FIELDS]
SAFE = re.compile(b'(?:' + b'|'.join([
    SLOT, EVENT, RESULT, PARTIAL, NEXT, BEGIN, QUIET, QEND, REARM,
    rb'(?:QT|Q217) (?:TX|RX) [01] \d+ (?:[0-9a-fA-F]{8} ){3}[0-9a-fA-F]{8}',
    rb'SPI DMA (?:Q217_(?:STOP|RETURN|PREFILL|TIMEOUT)|IDLE_REJECT|FIRST_FAULT) (?:'+b'|'.join(DMA)+b')',
    rb'P4R7 IDLE reject=partial_pair ret=-216 rx_rem=\d+ tx_rem=\d+ sta=[0-9A-Fa-f]{8}',
    rb'SPI11 (?:FAIL before_cleanup stage=RECEIVE ret=-\d+ blocks=\d+ ticks=\d+|STOP stage=RECEIVE ret=-\d+ cleanup=-?\d+)',
    rb'SPI11 FIRST_DESC rxnext=[0-9A-Fa-f]{8} txnext=[0-9A-Fa-f]{8} slot=[01] pair=[01]',
    rb'SPI PAIR WITNESS first=[0-9A-Fa-f]{8} second=[0-9A-Fa-f]{8} slot=[01]',
    rb'SPI BOOT SYNC V2 ready; timeout_ms=2000 restart_limit=2|SPI RX RECOVERY end ret=-?\d+ count=\d+; awaiting RESYNC',
    rb'QT END|Q217 (?:END tid=\d+|SYNTHETIC ONLY R10)',
    rb'SPI2: requested \d+ Hz, HOSC readback \d+ Hz, CMU_SPI2CLK=0x[0-9a-fA-F]+',
    rb'SPI HTTPS RESULT tid=\d+ sent=\d+ http=\d+ bytes=\d+ error=-?\d+',
    rb'SPI RX RECOVERY begin reason=-?\d+ slot=\d+|SPI RESYNC (?:PASS|required) tid=\d+',
    rb'SPI HTTP tid=\d+ http=\d+ bytes=\d+|SPI BOOT SYNC V2 ready|SPI DMA READY',
    rb'SPI DMA task suspended ret=-?\d+; reboot before retry|IDLE reject=(?:partial_pair|ledger) ret=-?\d+',
    rb'40001028:\s*[0-9a-fA-F]{8}|400680f0:\s*[0-9a-fA-F]{8}'
]) + rb')$')


def safe_line(line):
    line = re.sub(rb'\x1b\[[0-9;]*[A-Za-z]', b'', line).strip()
    m = SAFE.search(line)
    return m[0] if m else None


def records(directory, port):
    rows = []
    for line in (directory/f'COM{port}.tsv').read_bytes().splitlines():
        stamp, sep, data = line.partition(b'\t')
        if sep and re.fullmatch(rb'\d+(?:\.\d+)?', stamp) and SAFE.fullmatch(data):
            rows.append(data)
    return rows


def report(directory):
    host, peer = (records(directory, n) for n in (4, 6))
    problems = []

    def check(test, reason):
        if not test:
            problems.append(reason)

    def matches(pattern, lines):
        return [m for line in lines for m in [re.fullmatch(pattern, line)] if m]

    result = matches(RESULT, host)
    partial = matches(PARTIAL, peer)
    begin = matches(BEGIN, peer)
    tid = result[0][1] if result else (partial[0][1] if partial else b'')
    check(len(result) == 1 and tuple(result[0].groups()[1:]) ==
          (b'9230', b'0', b'%08x'%CRC, b'2', b'0'), 'ATS terminal')
    check(len(begin) == 1 and begin[0].groups() == (tid, b'1', b'1', b'0'), 'R10 pair return')
    check(peer.count(b'Q217 END tid='+tid) == 1 and host.count(b'QT END') == 1, 'complete dumps')
    check(not any(line.startswith((b'SPI RX RECOVERY', b'SPI RESYNC', b'SPI DMA task suspended',
                                   b'IDLE reject=', b'P4R7 IDLE reject=', b'SPI11 FAIL', b'SPI DMA FIRST_FAULT',
                                   b'Q217 PARTIAL', b'Q217 NEXT',
                                   b'SPI DMA Q217_PREFILL', b'SPI DMA Q217_TIMEOUT')) for line in host+peer),
          'recovery or partial evidence')
    qrows = [line for line in peer if line.startswith((b'SPI HTTPS QUIET', b'SPI QUIET REARM'))]
    q = matches(QUIET, qrows)
    ends, arms = matches(QEND, qrows), matches(REARM, qrows)
    check([m.groups() for m in q] == [(tid,b'0',b'0'), (tid,b'1',b'0')] and
          len(ends) == len(arms) == 2 and qrows == [m[0] for pair in zip(q, ends, arms) for m in pair] and
          all(e[1] == b'0' for e in ends) and int(ends[0][2]) >= 1800 and
          all(a[1] == b'0' and a[3] == b'1' for a in arms), 'QUIET and REARM order')
    check(b'SPI HTTP tid='+tid+b' http=200 bytes=4' in host and
          b'SPI HTTPS RESULT tid='+tid+b' sent=277 http=200 bytes=4 error=0' in peer, 'HTTP returns')
    events = [tuple(map(int, m.groups())) for m in matches(EVENT, host)]
    finish = [i for i,e in enumerate(events) if e[1:3] == (5,0)]
    i = finish[0] if finish else -1
    check(len(finish) == 1 and i >= 2 and [e[0] for e in events] == list(range(len(events))) and
          [e[1:3] for e in events[i-2:i+2]] == [(3,0),(4,1),(5,0),(4,1)] and
          events[i][3] >= 9000000, 'ATS FINISH sequence or wait')
    slots = matches(SLOT, host)
    cycles = [(int(m[5]), int(m[6])) for m in slots]
    steps = [v for pair in cycles for v in pair]
    check([(int(m[1]),int(m[2])) for m in slots] == [(0,i),(1,i+1)] and
          all(0 < (b-a) % 2**32 < 2**31 for a,b in zip(steps,steps[1:])), 'ATS select/completion sequence')
    diff = []
    try:
        ats = decode(b'\n'.join(host))
        # Only accept frames inside a single trace for the matching TID.
        start = peer.index(begin[0][0]) if begin else len(peer)
        end = peer.index(b'Q217 END tid='+tid, start)
        uma = decode(b'\n'.join(peer[start:end]).replace(b'Q217 ',b'QT '))
        req = None
        for j,op in enumerate((5,4)):
            tx = ats[b'TX',j]
            size = (4,0)[j]
            header = struct.unpack_from('<4BIIHH',tx)
            if req is None:
                req = header[6]
            check(req and header == (0xac,1,op,0,int(tid),0,req,size) and
                  (j or struct.unpack_from('<I',tx,16)[0] == CRC) and
                  struct.unpack_from('<I',tx,504)[0] == 0xa35ce719 and
                  struct.unpack_from('<H',tx,510)[0] == binascii.crc_hqx(tx[:16+size],65535), 'control/guard')
            diff.append([sum(a!=b for a,b in zip(ats[d,j],uma[r,j]))
                         for d,r in ((b'TX',b'RX'),(b'RX',b'TX'))])
        check(diff == [[0,0],[0,0]], 'paired frames differ')
    except (ValueError, IndexError):
        problems.append('missing or inconsistent paired frames')
    for phase in (b'STOP', b'RETURN'):
        prefix = b'SPI DMA Q217_'+phase+b' '
        samples = [line[len(prefix):] for line in peer if line.startswith(prefix)]
        check(len(samples) == 4 and all(re.fullmatch(fmt,s) for fmt,s in zip(DMA,samples)),
              phase.decode()+' snapshot')
        if len(samples) == 4 and all(re.fullmatch(fmt,s) for fmt,s in zip(DMA,samples)):
            words = dict(field.split(b'=') for sample in samples for field in sample.split())
            running = int(phase == b'RETURN')
            check(int(words[b'map60'],16) == 0x9e and int(words[b'map61'],16) == 0x9d and
                  all(int(words[key]) == running for key in (b'rx_run',b'tx_run')) and
                  all(int(words[key]) == 0 for key in (b'busy',b'ror',b'tur')), phase.decode()+' DMA status')
    for filename, key, addr, mask, value in [('clock.txt','CMU_SPI2CLK','40001028',0x30f,13),
                                             ('mosi_after.txt','GPIO60_CTL','400680f0',0xffffffff,0x3103)]:
        old = directory/filename
        readback = matches(addr.encode()+rb':\s*([0-9a-fA-F]{8})',host)
        regs = directory/'registers.tsv'
        if regs.exists():
            scoped = matches(addr.encode()+rb'\t([0-9a-fA-F]{8})',regs.read_bytes().splitlines())
            check(len(scoped)==1 and all(int(m[1],16)==int(scoped[0][1],16) for m in readback),
                  key+' command window')
            readback = scoped
        if old.exists() and directory.parent.resolve() == (OLD/'tmp').resolve():
            readback = matches(key.encode()+rb' ([0-9a-fA-F]{8}) after transaction',old.read_bytes().splitlines())
        check(len(readback) == 1 and int(readback[0][1],16) & mask == value, key+' readback')
    # Preserve partial evidence even without a DONE, END, or either ATS slot.
    trace = [line.decode() for line in peer if line.startswith((b'Q217 PARTIAL', b'Q217 NEXT',
             b'SPI DMA Q217_PREFILL', b'SPI DMA Q217_TIMEOUT', b'SPI DMA task suspended',
             b'IDLE reject=', b'SPI RX RECOVERY', b'Q217 BEGIN'))]
    alignment = None
    if partial:
        p = partial[0]
        start = peer.index(p[0])
        marker = matches(QUIET, peer[:start])
        earlier_arms = matches(REARM, peer[:start])
        last_quiet = marker[-1] if marker else None
        last_arm = earlier_arms[-1] if earlier_arms else None
        sequence = [s for s in peer[start+1:] if s.startswith((b'SPI DMA Q217_PREFILL',
                    b'SPI DMA Q217_TIMEOUT', b'Q217 NEXT', b'Q217 PARTIAL'))]
        expected = [b'SPI DMA Q217_'+tag+b' '+fields for tag in (b'PREFILL',b'TIMEOUT') for fields in DMA]+[NEXT]
        alignment = dict(tid_matches_host=bool(result and p[1] == tid),
                         last_quiet=last_quiet[0].decode() if last_quiet else None,
                         last_rearm=last_arm[0].decode() if last_arm else None,
                         first_pair_arm=False,
                         ready_toggled=p[5] != p[6], first_seen=int(p[3]), first_done=int(p[4]),
                         trace_complete=len(partial) == 1 and len(sequence) == 9 and
                            all(re.fullmatch(fmt,line) for fmt,line in zip(expected,sequence)))
        if last_quiet and last_arm:
            window = [line for line in peer[:start] if line.startswith((b'SPI HTTPS QUIET',b'SPI QUIET REARM'))]
            alignment['first_pair_arm'] = (len(window) >= 3 and window[-3] == last_quiet[0] and
                last_quiet.groups() == (p[1], b'0', b'0') and re.fullmatch(QEND,window[-2]) is not None and
                window[-2].startswith(b'SPI HTTPS QUIET end status=0 ') and window[-1] == last_arm[0] and
                last_arm[1] == b'0' and last_arm[3] == p[2])
    return dict(outcome='FAIL_OR_INCOMPLETE' if problems else 'CLEAN_POSITIVE_ONLY', gaps=problems,
                ats_result=[m[0].decode() for m in result], quiet=[s.decode() for s in qrows],
                selected_completed=cycles, finish_wait_us=events[i][3] if i >= 0 else None,
                differing_bytes_mosi_miso=diff, peer_evidence=trace, partial_alignment=alignment)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    data = report(parser.parse_args().directory)
    print(json.dumps(data, indent=2))
    sys.exit(bool(data['gaps']))
