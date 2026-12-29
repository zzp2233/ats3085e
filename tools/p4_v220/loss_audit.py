"""Independent, read-only review of the three W52 fault exercises."""
import json
from pathlib import Path
import re

from board_evidence import ENTRY, SIZE, audit_journal, require, sha

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT/'.local/p4_after47/loss'
ARC = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.20'


def review(pen, before):
    path = ARC/f'L{pen}'
    src = (PRIVATE/f'p4220{pen}.jsn').read_bytes()
    require((path/'once.lock').read_text().split()[0]==sha(src).hex(), 'ID lock')
    rid = json.loads(src)['localFileId']
    data = (path/'events.tsv').read_text()
    stages = re.findall(r'P4 STAGE (\w+) code=(-?\d+)', data)
    def codes(name):
        return [int(n) for tag,n in stages if tag==name]

    ledger = json.loads((path/'ledger.json').read_text())
    log = (PRIVATE/f'after-{pen}.log').read_bytes()
    anchor = (PRIVATE/f'after-{pen}.head').read_bytes()
    require(log.startswith(before) and rid.encode() not in before,'history')
    phases = [entry[3] for entry in ENTRY.iter_unpack(log[len(before):]) if entry[1].startswith(rid.encode())]
    require(len(phases)*ENTRY.size==len(log)-len(before),'unrelated write')
    audit_journal(log,anchor,'20261229033719')
    require(data.count('V218 A BODY0 ')==1 and len(codes('PART_RANGE'))==1 and
            ledger['method']=='GET' and ledger['status']=='00000','source')
    if pen in (57,58):
        audit_journal(log,anchor,rid)
        require(data.count('V218 A BODY1 ')==1 and phases==[0,1,2,3] and
                ledger['state']=='SYNC_SUCCESS' and ledger['uploaded']==ledger['continuous']==SIZE and
                codes('SYNC_SUCCESS')==[0] and f'id=L{pen} bytes={SIZE} ret=0 PASS' in data,'not settled')
        require(codes('DROP_PUT_ACK')==([200] if pen==57 else []) and
                codes('DROP_COMPLETE_ACK')==([200] if pen==58 else []),'mask')
        require(codes('PUT')==([-1001] if pen==57 else [200]) and
                codes('COMPLETE')==([200] if pen==57 else [-1001]) and
                codes('INIT')==[200]*(2 if pen==57 else 3),'unexpected request')
    else:
        require(phases==[0,1] and codes('PUT')==[-1001] and codes('PUT_UNCONFIRMED')==[-1009]
                and not codes('COMPLETE') and not codes('SYNC_SUCCESS') and
                'V218 A BODY1 ' not in data and codes('INIT')[-1]==200,'unexpected state')
        require(ledger==json.loads((path/'reentry.json').read_text()) and ledger['state']=='SYNCING'
                and ledger['uploaded']==ledger['continuous']==0,'ledger changed')
        require(int((path/'attached.pass').read_text())>int((path/'detached.pass').read_text()),'radio')
        again = (path/'reentry.tsv').read_text()
        require((path/'reentry.pass').is_file() and 'PUT_UNCONFIRMED code=-1009' in again and
                not re.search('STAGE (PUT|COMPLETE|PART_RANGE) code=',again),'unsafe re-entry')
    print('L%d validated'%pen,'journal_records',len(log)//ENTRY.size,'PUT',codes('PUT'),
          'COMPLETE',codes('COMPLETE'),'GET',ledger['state'],ledger['continuous'])
    return log


if __name__=='__main__':
    log = (PRIVATE/'before.log').read_bytes()
    for pen in (57,58,59):
        log = review(pen,log)
