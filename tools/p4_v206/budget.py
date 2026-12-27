"""Model of payload timing and RAM envelopes. No network or board imports."""
import math,statistics,json,csv,hashlib
from collect import A,E,P,U,read,writecsv
from pathlib import Path
C=math.ceil
D=3393986
F=D*8/1e6
V=A/'artifacts/board_test/V2'
H=V/'P4_V2_0'
U16=U/'artifacts/board_test/V2/P4_V2_0_R16/V2.0.5/review_L18'
R12=V/'P4_V2_0_R12/V2.0.5'
R15=V/'P4_V2_0_R15/V2.0.5/reader_ab/20261227_100311'
hist=[R12/'NETWORK.md',*R12.glob('*_PUT.csv'),*R12.glob('*_groups.csv'),
      H/'V2.0.4/BUILD.md',H/'V2.0.4/source.patch',A/'.local/board_test/V2/P4_V2_0/V2.0.4/P4_V2_0_V2.0.4_10_review.md',
      R15/'memory_delta.csv',U16/'RESULTS.md',U16/'L15_L18.csv',U16/'L15_L18_groups.csv',H/'V2.0.3/VERIFY.md',H/'V2.0.3/receiver.py']
def rows(path):
    with path.open(encoding='utf-8-sig') as f:return list(csv.DictReader(f))
def history():
    p=rows(hist[1])[-1]; g=rows(hist[2])
    assert len(g)==71 and sum(int(r['skip']) for r in g)==70
    assert [int(p[k]) for k in ('main_ms','gap_ms','round_ms','tls_total_ms','aead_ms','send_ms','body_ms','finish_ms')]==[27055,10085,53415,18120,15405,1130,16905,225]
    assert sum(int(p[k]) for k in ('done_ms','accept_ms','submit_ms'))==10085
    assert all(x in read(hist[5]) for x in ('1.908668','4.646966','2.295024','187 MHz'))
    assert 'aes_cypher(' in read(hist[4]) and 'BATCH_BYTES 1024' in read(hist[4])
    assert [int(r['R15_B']) for r in rows(hist[6])[:4]]==[872368,60496,1218232,747848]
    ab=rows(hist[8]); assert [int(r['local_ms']) for r in ab]==[15298,9394,9459,15371]
    assert ab[-1]['state']=='STOP' and '994'==ab[-1]['review_routine']
    grp=rows(hist[9]); assert len(grp)==284 and all(x['pre']==x['post']=='488' for x in grp)
    assert '127.0.0.1' in read(hist[10])
    writecsv(P/'history.csv',[dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in hist])
def memory():
    links=rows(P/'links.csv')
    data=[dict(**r,stage='链接常驻',evidence='ARM 链接器，不含动态再扣') for r in links]
    for x in json.loads(read(E/'arm.json')):
        if x['rc']!=0:
            data.append(dict(profile=x['profile'],stage=x['case'],status=str(x['rc']),chain=x['intermediate'],algo=x['algo'],
                tls_cap_B=x['cap'],oom_at_stage_request_largest_total=str(x['oom']),tls_after_free_B=x['snap'][-1][1],evidence='ARM 仿真，负例或容量失败'))
            continue
        labels=['启动','DRBG 与 CA','建双向缓冲','完整握手','缓存会话','写 257 B','读响应和关闭','恢复握手','恢复后','恢复写','恢复响应和关闭','释放']
        prev=[0,0]
        for (i,total,largest,stack),m in zip(x['snap'],x['marks']):
            assert m[4]==i+1
            ceiling=max(prev[0],m[2],m[0])+32*(max(prev[1],m[3],m[1])+1)
            data.append(dict(profile=x['profile'],stage=labels[i],case=x['case'],chain=x['intermediate'],algo=x['algo'],tls_cap_B=x['cap'],
                tls_now_payload_B=m[0],tls_phase_peak_bound_B=ceiling,tls_phase_free_bound_B=x['cap']-ceiling,tls_checkpoint_free_B=total,
                largest_free_at_checkpoint_B=largest,max_single_request_run_B=x['max_request'],stack_touched_B=stack,stack_untouched_B=8192-stack,
                newlib_sbrk_run_B=x['newlib_growth'],evidence='ARM 仿真，峰值取各自最大值加首块头，连续空间仅为阶段末'))
            prev=m[:2]
    for r in links:
        if r['profile'][-1]=='0':continue
        for stage,need in [('双批流水',0),('额外16KiB录音窗口',16384),('录音16KiB及UI增量16KiB',32768),('清理完毕后再连',0),('未释放旧池又开一个池',49152)]:
            extra=0 if r['profile'][-1]=='5' else 16920
            left=int(r['sram_free_B'])-need-extra
            data.append(dict(profile=r['profile'],stage=stage,sram_free_B=left,pipeline_extra_B=extra,other_extra_B=need,after_8KiB_guard_B=left-8192,
                             evidence='容量敏感性，未计额外对齐。已链接池与栈不重复扣，假设旧业务池可容纳 job'))
    writecsv(E/'memory.csv',data)
def perf():
    rows=[]
    def add(mode,profile,t=None,**kw):
        rows.append(dict(mode=mode,scenario=profile,seconds=t,payload_Mbps=F/t if t else None,**kw))
    for label,seconds in [('第27笔主窗',27.055),('第27笔整轮',53.415),('扣全部组间',27.055-10.085),('只换AEAD',27.055-15.405+1.908668),('AEAD独占上限',15.405),('去掉组间再换AEAD',27.055-10.085-15.405+1.908668)]:
        add('A',label,seconds,source='R12 #27。前两行为历史实测，其余为假设')
    add('A','R16 B 本地参照，不外推真实 PUT',9.4265)
    add('B','原路回送再加密，两上行一下行，仅裸 SPI 乐观界',3*D*8/8e6)
    for size in (16384,4096):
        # TLS 1.2 GCM: explicit nonce 8 + tag 16 + header 5
        rec=C(D/size)
        for header in (0,1024):
            wire=D+rec*29+(header+29 if header else 0)
            blocks=C(wire/480);groups=C(blocks/100)
            packed=blocks//10
            tail=blocks%10
            # R16 sample: 7,793 - 7,070 = 723 slow frames incl. tail.
            # 721 fixed slow frames proxy + even tail slots. Round up to full pairs.
            ctrl=722+2*C(tail/2)
            line=packed*10*512/1e6+ctrl*512/5e5
            clean=packed*10*512/1e6+2*C(tail/2)*512/5e5
            base=dict(record_B=size,body_records=rec,header_plain_B=header,tcp_B=wire,frames=blocks,batches=packed,groups=groups,
                      tail_frames=tail,last_payload_B=wire-(blocks-1)*480,ctrl_and_tail_frames=ctrl,spi_floor_s=clean,spi_with_control_s=line)
            add('C','单向线时，含估计控制帧，无等待',line,**base)
            for goal in (3,5):
                deadline=F/goal
                for pad in (0,.25):
                    avail=deadline-pad
                    add('C','目标上限',deadline,**base,goal=goal,fill_s=pad,max_spi_s=avail,wire_clock_fraction=line/avail,
                        business_bit_fraction=F/avail/8,required_TCP_Mbps=8*wire/1e6/avail,
                        all_control_wait_s=avail-clean,wait_after_control_s=avail-line,per_group_ms=(avail-line)*1000/groups,
                        per_batch_ms=(avail-line)*1000/packed)
            if not header:continue
            for TCP in (2,4,6,8):
                net=wire*8/1e6/TCP
                # conservative disjoint service times when stages serialize.
                # SPI 4.359951 in R12 included PAIR overhead; use wire lower bound + explicit waits.
                for mode,crypto,bus,wait in [('A',15.405,line_full(),0.9),('B',1.908668,3*line_full(),0.9),('C',1.908668,line,0.9),('C-DVFS',4.646966,line,0.9),('C-tight',1.908668,line,0.2)]:
                    nor=.924364;prep=.783280;enqueue=1.130;fill=.250
                    params=dict(base,TCP_s=net,TCP_Mbps=TCP,NOR_s=nor,prep_s=prep,crypto_s=crypto,control_wait_s=wait,enqueue_s=enqueue,fill_s=fill,spi_with_control_s=bus)
                    if mode in ('A','B'):
                        params.update(tcp_B=D+213*29+1053,body_records=213,record_B=16384,frames=7071,batches=707,tail_frames=1,last_payload_B=386,
                                      ctrl_and_tail_frames=724,spi_floor_s=(3.61984+.002048)*(3 if mode=='B' else 1))
                        params['TCP_s']=params['tcp_B']*8/1e6/TCP
                        if size==4096:continue
                    net2=params['TCP_s']
                    serial=nor+prep+crypto+bus+wait+enqueue+net2+fill
                    ideal=max(nor,prep,crypto,bus+wait,enqueue,net2)+fill
                    # ATS single-core & memory pressure, UMA workers separately scheduled
                    constrained=max(nor+prep+(0 if mode=='A' else crypto),bus+wait,enqueue+(crypto if mode=='A' else 0),net2)+fill
                    for typ,t in [('串行',serial),('完全并行上界',ideal),('资源约束流水',constrained)]:
                        # The model sends the PUT header in the timed stream.
                        # Omit the old 55 ms header stage from the other costs.
                        other=53.415-27.055-.055
                        add(mode,typ,t,**params,round_if_old_overhead_s=t+other,round_Mbps=F/(t+other),
                            old_nonwindow_ex_header_s=other,old_TLS_all_s=18.120,old_TLS_PUT_s=8.930,
                            old_PUT_response_s=.225,old_SHA_s=2.444,
                            source='无线情景，非预测。整轮沿用历史非主窗扣旧头，含握手与响应')
            for goal in (3,5):
                add('C','整轮剩余时间，含三遍原 SHA 和 PUT 收尾',goal=goal,**base,
                    remaining_for_handshakes_and_other_s=F/goal-line-2.444-.225,
                    source='线时下界加第27笔SHA与收尾，尚未扣除其他请求和首尾填充')
    writecsv(E/'throughput.csv',rows)
def line_full():return 7070*512/1e6+724*512/5e5
if __name__=='__main__':
    history();memory();perf()
    print('History, ARM allocation and timing budgets OK')
