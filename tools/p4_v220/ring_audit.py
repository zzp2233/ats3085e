"""Cross-check the installed pair, preserved history and receipts without UART or network."""
import argparse
import json

from ring_live import RUN, WORK, digest, audit_journal, SIZE, ENTRY, live, state, require
from capture import Line, clock_check, markers
from recover import ORIGINAL

ROOT = RUN.parent.parent
PEER = ORIGINAL.parents[2]/'V2.0.19'


def verify_checksums(path):
    rows = path.read_text(encoding='utf-8-sig').splitlines()
    require(rows, 'empty checksum manifest')
    for line in rows:
        checksum, name = line.split(None, 1)
        require(digest(path.parent/name) == checksum, 'checksum mismatch '+name)
    return len(rows)


def verify_receipt(n, folder, series, previous, seen, hosts, peers):
    label = f'L{n}'
    payload = WORK/f'p4219{n}.jsn'
    rid = json.loads(payload.read_bytes())['localFileId']
    require(rid not in seen and rid.encode() not in previous, 'reused ID')
    seen.add(rid)
    log, head, media = state(n)
    require(log.startswith(previous) and media[payload.name] == digest(payload), 'storage mismatch')
    route, manifest, ats, peer, tid, signal = (folder/'once.lock').read_text().split()
    require(manifest == digest(payload) and ats in hosts and peer in peers and
            route in ('A','B') and tid.isdigit() and signal.startswith('rsrp_dbm='), 'lock binding')
    require((folder/'peer.txt').read_text().startswith('V219R UMA LIVE '+peers[peer]+' '), 'peer boot')
    row = json.loads((folder/'ledger.json').read_bytes())
    lines = []
    for line in (folder/'events.tsv').read_bytes().splitlines():
        if line.startswith(b'HOST_CAPTURE'):
            continue
        ns, port, data = line.split(b'\t',2)
        lines.append(Line(int(port),int(ns),data))
    require(row['method'] == 'GET', 'independent receipt')
    if row['state'] == 'SYNC_SUCCESS':
        require(row['continuous'] == row['uploaded'] == SIZE and
                len(log) == len(previous)+4*ENTRY.size, 'progress')
        alias = (('V218-' if series else '')+label).encode()
        require(live.verify([(e.port,e.data) for e in lines],route,alias)=='200','transaction')
        stamps, error = clock_check(markers(lines,route))
        require(error<=50 and str(stamps) in (folder/'timing.txt').read_text(), 'time mismatch')
        audit_journal(log,head,rid)
        ms = stamps[4]-stamps[3]
        print(label,route,hosts[ats],peers[peer],ms,stamps[-1],round(SIZE*.008/ms,4))
    else:
        entry = ENTRY.unpack(log[-ENTRY.size:])
        require(len(log)==len(previous)+ENTRY.size and entry[1].rstrip(b'\0') == rid.encode()
                and entry[3]==0 and (row['absent'] or
                (row['state']=='SYNCING' and row['uploaded']==row['continuous']==0)), 'unknown admission')
        require(not any(b'STAGE PUT code=' in e.data or b'STAGE COMPLETE code=' in e.data
                        for e in lines),'unexpected write')
        print(label,route,'no body')
    return log


def run(last):
    hosts, peers, seen = {}, {}, set()
    previous = (WORK/'L69.log').read_bytes()
    for n in range(73,last+1):
        host = ROOT/f'V2.0.19/L{n}'
        peer = PEER/f'L{n}'
        if (host/'build.json').is_file():
            build = json.loads((host/'build.json').read_bytes())
            require(digest(host/build['package']) == build['sha256'], 'protected firmware')
            hosts[build['sha256']] = host.name
        if (peer/'SHA256SUMS.txt').is_file():
            verify_checksums(peer/'SHA256SUMS.txt')
            package, = peer.glob('*_APP_ONLY.zip')
            peers[digest(package)] = peer.name
        if n < 76 or n == 88:
            continue
        series = ROOT/f'V2.0.18/L{n}'
        require(host.is_dir() != series.is_dir(), 'missing or ambiguous pen')
        previous = verify_receipt(n,series if series.is_dir() else host,series.is_dir(),
                                  previous,seen,hosts,peers)
    print('checked',len(seen),'transactions, journal entries',len(previous)//ENTRY.size)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('last',type=int)
    args = cli.parse_args()
    require(76<=args.last<=999,'last live pen')
    run(args.last)
