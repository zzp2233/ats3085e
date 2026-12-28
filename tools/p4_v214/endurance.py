"""L30. One ATS and one V212 VM for the entire sequence, offline only."""
from pathlib import Path
from collections import Counter
import subprocess, sys, time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'p4_v213'))
import series as s
from offline import UC_ARM_REG_SP
from dual import STOP

class Meter(s.Series):
    spare_u = 4096
    rx_short = tx_short = released = 0

    def invoke(self, name, *args):
        low = STOP-8192
        self.v.mem_write(low, b'\xaa'*4096)
        rc = super().invoke(name, *args)
        spare = 4096-len(bytes(self.v.mem_read(low,4096)).lstrip(b'\xaa'))
        assert spare >= 1024
        self.spare_u = min(self.spare_u, spare)
        return rc

    def callback(self,v,pc,size,name):
        n = v.reg_read(s.R[2])
        super().callback(v,pc,size,name)
        k = v.reg_read(s.R[0])
        if 0 < k < n:
            self.rx_short += name=='rx'
            self.tx_short += name=='tx'

    def release(self):
        super().release()
        self.released += self.finishes
        assert self.released == self.epoch
        assert not any(self.v.mem_read(s.STREAM+40,20))
        s.report(release=self.epoch, streams=self.finishes, active=0, cleared=True,
                 stack_u=self.spare_u, rx_short=self.rx_short, tx_short=self.tx_short)

def main():
    if not __debug__: raise SystemExit('assertions required')
    sys.addaudithook(s.deny_network)
    assert len(sys.argv)<=2
    image=Path(sys.argv[1]) if len(sys.argv)==2 else s.DEFAULT
    assert s.digest(image) in ('7a7e2b82336db072e5095d24323f6460443628e11f5b13c61bcf96313bdeb830',
                               '99b7465ffecb3d7b1c9d80f111ced1163175ce31c620f9473a328d5e7c4ce1c7')
    assert s.digest(s.UMA)==s.DIGEST
    rows=[]
    original=s.report
    def log(**row):
        if 'request' in row: rows.append(row)
        original(**row)
    s.report=log
    log(ats=s.digest(image),uma=s.DIGEST)
    with subprocess.Popen([sys.executable,'-B',Path(s.__file__).with_name('endpoint.py')],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE) as peer:
        try:
            d=Meter(image,peer,s.UMA)
            d.origin=int(time.time())
            s.compare(d)
            for mode in (2,1,0):
                d.reset(mode)
                for j,n in enumerate((1,359,360,361,479,480,481,4095,4096,4097,
                                      4799,4800,4801,9119,9120,9121,9599,9600,9601,16385)):
                    d.put('edge',n,(0,2,3)[mode] if j else int(mode>0))
                d.release()
            s.faults(d)
            for j in range(3):
                s.compare(d,True)
            assert d.tx_short and d.rx_short and len(rows)>=100
            s.send(peer.stdin,b'')
            assert peer.wait(timeout=10)==0
        finally:
            if peer.poll() is None: peer.kill()
    log(count=len(rows),epochs=d.epoch,closed=d.released,rc=dict(Counter(x['rc'] for x in rows)),
        routes=dict(Counter(x['path'] for x in rows if not x['rc'])),
        bound=max(x['bound'] for x in rows),peak=max(x['peak'] for x in rows),
        min_stack=min(x['stack_spare'] for x in rows if x['case']!='stack_guard'),
        zero=sum(x['zero'] for x in rows),rx_short=d.rx_short,tx_short=d.tx_short,
        stack_u=d.spare_u,full=sum(x['submitted']==s.TOTAL for x in rows),result='PASS')
if __name__=='__main__': main()
