"""Export per-stage local diagnostics. No port or network access."""
import sys,csv,re
from pathlib import Path
from analyze import parse,STAGES

def rows(root):
    for key in ('L01','L02','L03'):
        d,=[flag.parent for flag in (root/key).glob('*/sent.flag')]
        h,p=[(d/port).read_bytes() for port in ('COM4.log','COM6.log')]
        u=parse(h,p)
        assert not u['nested']
        tasks=u['tasks']
        ui,=[t for t in tasks if t[1]=='ui_service']
        total=sum(t[3] for t in tasks)
        irq=sum(t[2] for t in u['irqs'])
        assert all(not t[-1] for t in tasks if t!=ui)
        assert u['rows'][5][4]==u['rows'][9][4]
        for i in (3,5,9):
            hit=u['hits'][i]
            assert hit[1]==hit[2]
        assert u['hits'][9][-1]==ui[0]
        print(key,u['tid'],u['local_ms'],u['dma_us'],u['ready_us'],u['extra_us'],u['rounding_us'],u['switches'])
        print('ui/others/irq ms',ui[3]/32000,(total-ui[3])/32000,irq/32000, 'ui percent',100*ui[3]/total,'max irq us',max(t[3] for t in u['irqs'])/32)
        print(ui,[(u['rows'][j],u['hits'][j]) for j in (3,5,9)])
        print('prior',re.findall(rb'P4R7 IDLE (?:reject|ret=)[^\r\n]{0,95}',p.split(b'P4TAB SCTLR=')[0]))
        yield key,u

def export(root,out):
    runs=list(rows(root))
    def table(name,header,values):
        with (out/(name+'.csv')).open('x',newline='') as f:
            w=csv.writer(f)
            w.writerow(['run','tid',*header.split()])
            for key,u in runs:
                for row in values(u):
                    w.writerow([key,u['tid'],*row])
    fields='local_ms ready_us dma_us rounding_us read65_cy extra_us switches nested'
    table('segments',fields+' stage index n cycles max_cy frame slow slow_cy',
          lambda u:([*(u[k] for k in fields.split()),STAGES[r[0]],*r] for r in u['rows']))
    table('tasks','id name n cycles max_cy frame slow',lambda u:u['tasks'])
    table('irqs','irq n cycles max_cy frame',lambda u:u['irqs'])
    table('hits','stage index slow switched away_cy irq_cy peak_frame_away_cy peak_frame_irq_cy peak_frame_task_id',
          lambda u:([STAGES[r[0]],*r] for r in u['hits']))

if __name__=='__main__':
    if not __debug__ or len(sys.argv)!=3: raise SystemExit('expected: local evidence root, output directory')
    export(*map(Path,sys.argv[1:]))
