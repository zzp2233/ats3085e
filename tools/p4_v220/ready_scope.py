"""Time PAIR/FILE10 grant transitions with the DL16 capture of the V219 baseline."""
from bisect import bisect_left
from collections import Counter
import json
from statistics import median
from spi_scope import ROOT, cs_edges, span


def summarize(meta):
    cfg=json.loads(meta.read_text(encoding='utf-8-sig'))
    assert cfg['status']=='complete' and cfg.get('actualStopMode','natural')=='natural'
    rate=cfg['frequencyHz']
    channels={row['channel']:row for row in cfg['bin']}
    n=min(channels[c]['validBits'] for c in (2,3,5))
    partial=all((meta.parent/f'channel_{i}.bin.partial').exists() for i in (2,3,5))
    # DL16 marked this capture complete even though the RLE buffer saturated.
    # Only the common valid prefix is available. Discard the final second too.
    if partial:
        assert n>rate*3
        n-=rate
    def channel(i):
        file=meta.parent/(f'channel_{i}.bin.partial' if partial else f'channel_{i}.bin')
        assert file.stat().st_size==channels[i]['bytes']==(channels[i]['validBits']+7)//8
        return file
    cs=list(cs_edges(channel(2),n))
    ready=[at for at,_ in cs_edges(channel(5),n)]
    clock=channel(3)
    frames=[]
    start=None
    for pos,level in cs:
        if not level:
            start=pos
        elif start is not None and start>0:
            bits=span(clock,start-1,pos)
            rises=(bits>>1)&~bits
            falls=bits&~(bits>>1)&((1<<(pos-start))-1)
            assert bin(rises).count('1')==bin(falls).count('1')==4096,(start,pos)
            first=(rises & -rises).bit_length()-1
            hz=rate*4095/(rises.bit_length()-1-first)
            mode=round(hz/1e6)
            assert mode in (4,8) and abs(hz-mode*1e6)<.02e6,(hz,start)
            frames.append((start,pos,mode))
            start=None
    pattern=[4,4]+[8]*10+[4]*6
    modes=[row[2] for row in frames]
    found=[i for i in range(len(modes)-len(pattern)+1) if modes[i:i+len(pattern)]==pattern]
    if len(found)<2:
        raise ValueError('insufficient complete grant cycles')
    def summary(nums):
        return dict(min_us=round(min(nums),2),median_us=round(median(nums),2),
                    mean_us=round(sum(nums)/len(nums),2),max_us=round(max(nums),2))
    groups={}
    for offset,label in [(2,'PAIR_to_FILE10'),(12,'FILE10_to_PAIR'),(14,'PAIR_to_FETCH'),(16,'FETCH_to_PAIR')]:
        values=[]
        for i in found:
            a=frames[i+offset-1][1]
            b=frames[i+offset][0]
            edges=ready[bisect_left(ready,a):bisect_left(ready,b)]
            assert len(edges)==1,(i,offset,a,b,edges)
            values.append([(edges[0]-a)*1e6/rate,(b-edges[0])*1e6/rate,(b-a)*1e6/rate])
        groups[label]=dict(zip(['cs_end_to_ready','ready_to_cs_start','whole_gap'],map(summary,zip(*values))))
    adjacent=[(frames[j][0]-frames[i][0])*1e6/rate for i,j in zip(found,found[1:]) if j-i==18]
    return dict(partial_capture=partial,sample_hz=rate,seconds=n/rate,frames=len(frames),MHz=Counter(modes),cycles=len(found),
                clock_edges_per_frame=4096,adjacent=len(adjacent),cycle=summary(adjacent),gaps=groups)


if __name__=='__main__':
    if not __debug__:
        raise SystemExit('requires assertions')
    meta,=(ROOT/'.local/spi_scope/L69/body').glob('*/capture.json')
    stats=summarize(meta)
    data=json.dumps(stats,indent=2)+'\n'
    print(data)
    out=ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.19/L69'
    target=out/'scope.json'
    if target.exists():
        if json.loads(target.read_text())!=json.loads(data):
            raise ValueError('computed timing differs from the archived capture')
    else:
        with target.open('x',encoding='ascii') as f:
            f.write(data)
