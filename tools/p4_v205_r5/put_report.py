"""Join one command's R5 host attempts with raw COM6 HTTPS results by tid.
Usage: py -3.9 -B put_report.py COM4.log COM6.log > attempts.csv
Missing or ambiguous byte counts remain unknown. This is not a sample approval."""
import csv, re, sys
from pathlib import Path
from collections import defaultdict

def report(host,peer):
    sent=defaultdict(list)
    for tid,n,http,body,error in re.findall(
            r'SPI HTTPS RESULT tid=(\d+) sent=(\d+) http=(\d+) bytes=(\d+) error=(-?\d+)',peer):
        sent[tid].append((n,http,error))
    sizes=defaultdict(list)
    for tid,packed,acked,control,g in re.findall(
            r'P4R BYTES tid=(\d+) packed=(\d+) acked=(\d+) control=(-?\d+) g=(\d+)',host):
        sizes[tid].append((packed,acked,control,g))
    puts=re.findall(r'P4R PUT n=(\d+) tid=(\d+) tracked=(\d+) stage=(\w+) ret=(-?\d+) wire=(\d+) http=(\d+)',host)
    if not puts or [int(p[0]) for p in puts]!=list(range(1,len(puts)+1)) or len(set(p[1] for p in puts))!=len(puts):
        raise ValueError('need one command with distinct tids and consecutive P4R PUT attempts')
    for row in puts:
        tid=row[1]
        local=sizes[tid][0] if len(sizes[tid])==1 else ('unknown',)*4
        remote=sent[tid][0] if len(sent[tid])==1 else ('unknown',)*3
        yield (*row,*local,*remote,len(sent[tid]))
if __name__=='__main__':
    host,peer=(Path(f).read_text('utf8',errors='replace') for f in sys.argv[1:])
    rows=list(report(host,peer))
    out=csv.writer(sys.stdout,lineterminator='\n')
    out.writerow('attempt tid tracked stage ret wire http packed acked control group https_sent peer_http peer_error peer_rows'.split())
    out.writerows(rows)
