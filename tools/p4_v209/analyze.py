"""Audit L25 evidence from two serial streams, without opening serial ports."""
import argparse,csv,json,re,zlib
from pathlib import Path
from receiver import M,N,data,generation
LABEL='P4_V2_0_V2.0.9_L25'
FILES=dict(A=LABEL+'_COM4.log',U=LABEL+'_COM6.log')
def identity(s):
    return 'pair=%s build=%s v=209 plan=1'%(M['pair'],M[s])

def records(raw,s,issues):
    txt=re.sub(rb'\x1b\[[0-9;?]*[a-zA-Z]',b'',raw).decode('latin1')
    for m in re.finditer(r'P4V209 ',txt):
        no=txt.count('\n',0,m.start())+1
        end=txt.find('!',m.end(),m.end()+512)
        if end<0 or 'P4V209 ' in txt[m.end():end]:
            issues.append('%s:%d 截断或交错'%(s,no))
            continue
        msg=re.sub(r'[\r\n]+(?:\[[\d :./-]+\]\s*)?','',txt[m.end():end]).strip()
        try:
            tag,src,*items=msg.split()
            if src!=s:raise ValueError()
            d={}
            for item in items:
                k,v=item.split('=')
                if k in d:raise ValueError()
                d[k]=int(v) if k not in ('pair','build','name','stage') else v
            if tag in ('BOOT','READY') and msg!=tag+' '+s+' '+identity(s):raise ValueError()
            yield tag,d,no
        except ValueError:issues.append('%s:%d 身份或字段错误'%(s,no))

def goals(us):
    return [int(us>0 and N*8>=r*us) for r in (3,5)]

def analyze(raw,folder=None,extra=None):
    errors=[];fail=[];partial=[];events={};indexes={};rows=[]
    for s in 'AU':
        events[s]=table={}
        order=[]
        for tag,d,no in records(raw[s],s,errors):
            if tag in ('RESOURCE','TICK'):continue
            if tag=='FAULT':fail.append('%s:%d FAULT'%(s,no))
            k=(d.get('i',0),tag)
            if k in table:errors.append('%s:%d 重复 %s'%(s,no,k))
            table[k]=d
            if tag in ('BOOT','READY','BEGIN','CASE','RESULT','END','IDLE'):order.append(k)
        indexes[s]=order
    def get(s,i,k):
        obj=events[s].get((i,k))
        if obj is None:errors.append('%s 缺 %d %s'%(s,i,k))
        return obj or {}
    start=get('A',0,'BEGIN')
    run=start.get('r',0)
    remote=start.get('remote',0)
    cases=M['cases'] if remote else M['cases'][:M['local']]
    if not run or remote not in (0,1) or not start.get('generation'):errors.append('run/模式错误')
    expected=[(0,x) for x in ('BOOT','READY','BEGIN')]+[(c['id'],x) for c in cases for x in ('CASE','RESULT')]+[(0,'END'),(0,'IDLE')]
    for s in 'AU':
        if indexes[s]!=expected:errors.append(s+' 启动、用例顺序或终态不完整')
        if get(s,0,'BEGIN')!=start or start.get('count')!=len(cases):errors.append(s+' 清单不符')
        for (i,k),d in events[s].items():
            if k in ('BOOT','READY'):continue
            if d.get('r')!=run or (i and d.get('g')!=generation(run,i)):errors.append('%s %s %d 会话不符'%(s,k,i))
    totals=[0]*4
    slow={}
    for c in cases:
        i=c['id'];name=c['name']
        if not any((i,'CASE') in events[s] for s in 'AU'):continue
        row=dict(c)
        try:
            for s,tags in [('A','CASE FLOW ACCOUNT STAT TIME SPI WAIT TLS MEM RESULT PRODUCE LEASE'),('U','CASE FLOW STAT IO NET PEER SOCK BLOCK MEM RESULT LEVEL DIAL CHECK SEND DRAIN PACE HEAP')]:
                for tag in tags.split():
                    for key,v in get(s,i,tag).items():row[s+'_'+tag+'_'+key]=v
            a,u=[events[s][i,'RESULT'] for s in 'AU']
            state=a['state'];rc=a['rc']
            ca,cu=[events[s][i,'CASE'] for s in 'AU']
            f,h=[events[s][i,'FLOW'] for s in 'AU']
            time,tls,spi,wait,am=[events['A'][i,k] for k in ('TIME','TLS','SPI','WAIT','MEM')]
            net,peer,io,sock,um=[events['U'][i,k] for k in ('NET','PEER','IO','SOCK','MEM')]
            if state not in range(4) or u['state']!=state:raise ValueError('状态冲突')
            totals[state]+=1
            if ca['name']!=name or cu['name']!=name or ca['win']!=cu['win'] or ca['win'] not in (1,2) or c['win'] not in (0,ca['win']):raise ValueError('档位或名称')
            if state==3:fail.append(name+' rc='+str(rc))
            if state==1:
                if c['kind']!='FALL':partial.append(name+' SKIP')
                continue
            if state==2:partial.append(name+' NOT_EXERCISED')
            if state==0 and (rc!=c['expected'] or u['rc']!=rc):raise ValueError('返回码')
            if state==0 and c['fault']!='NONE' and not f['hit']:partial.append(name+' 未命中')
            if not (0<=f['recv']<=f['sent']<=f['take']<=c['up'] and 0<=h['down']<=f['down']<=c['down']):raise ValueError('偏移')
            if any(f[k]!=h[k] for k in ('take','sent','recv','crc')):raise ValueError('两端计数')
            lease=events['A'][i,'LEASE']
            if lease['err'] or lease['park']!=lease['restore'] or lease['rx']&tls['mask'] or lease['rx']&lease['tx']:raise ValueError('DMA lease')
            if tls['mask'] and (not lease['park'] or not lease['rx'] or not lease['tx'] or (spi['mask']&~(lease['tx']|lease['rx']))):raise ValueError('DMA ownership')
            if not spi['mask'] or tls['grant']!=tls['free'] or um['fd']!=0:raise ValueError('资源未归还')
            if not min(am['worker'],am['shell'],um['cs'],um['ps'],um['ss']):partial.append(name+' 栈水位缺证')
            fault=c['fault']
            if fault in ('PAUSE','BOTH','CANCEL') and not (f['stalls'] and wait['zero'] and events['U'][i,'LEVEL']['upmax']==4800*ca['win'] and (i>M['local'] or events['U'][i,'PACE']['pause'] or fault=='CANCEL')):partial.append(name+' 上行未受阻')
            if fault in ('REVERSE','BOTH','CANCEL') and not (f['reverse'] and events['U'][i,'LEVEL']['downmax']==4096):partial.append(name+' 反向未受阻')
            stats=events['A'][i,'STAT']
            uside=events['U'][i,'STAT']
            if fault in ('PAUSE','BOTH','CANCEL') and not stats['zero']:partial.append(name+' 零信用未命中')
            if fault=='FIN' and not uside['eof']:partial.append(name+' 未见 FIN')
            if state or rc:continue
            if c['dependency'] in ('loopback','approved') and not uside['eof']:raise ValueError('缺少 EOF')
            if c['kind'] in ('TLS','FALL') and stats['reject']!=1:raise ValueError('主机名拒绝未命中')
            if not (stats['low'] and stats['low']<=ca['hz']<=stats['high']):raise ValueError('频率')
            if events['A'][i,'ACCOUNT']['downcrc']!=uside['downcrc'] or uside['downcrc']!=zlib.crc32(data(c['down'],93+29*i)):raise ValueError('反向 CRC')
            if not time['proof'] or f['recv']!=c['up'] or h['down']!=c['down'] or io['rx']!=c['down'] or io['tx']!=c['up']:raise ValueError('未收齐')
            if c['kind'] in ('TLS','FALL'):
                if [tls[k] for k in ('plain','cipher','records','aes','bulk')]!=[N,3418027,829,4144,3314] or not tls['mask']:raise ValueError('TLS')
            elif f['crc']!=zlib.crc32(data(c['up'],0 if c['up']==N else 17*i)):raise ValueError('CRC')
            if c['dependency']=='loopback' and (io['in']!=c['up'] or io['out']!=c['down']):raise ValueError('回环实收')
            if c['kind'] in ('B','TLS') and not (sock['half'] or name in ('forward','forward2')):partial.append(name+' 半关闭未证实')
            us=time['proof']
            if c['kind'] in ('CDIRECT','DIRECT'):us=((net['reply']-net['first'])&0xffffffff)*5000
            recv=((peer['last']-peer['first'])&0xffffffff)*5000
            if i>M['local']:recv=uside['remoteTicks']*5000
            row.update(proof_us=us,recv_us=recv,recv_Mbps=round(8*c['up']/recv,5) if recv else '',
                       send_us=((net['last']-net['first'])&0xffffffff)*5000,
                       data_slots=spi['batch']*10,padding=spi['batch']*4800-c['up'] if spi['batch'] else 0)
            if max(c['up'],c['down'])>=N and us:
                row.update(Mbps=round(N*8/us,6),goal3=goals(us)[0],goal5=goals(us)[1])
                slow[name]=(us,ca['win'],ca['hz'])
        except KeyError as e:errors.append(name+' 缺字段 '+str(e))
        except (ValueError,TypeError) as e:fail.append(name+' '+str(e))
        finally:rows.append(row)
    for s in 'AU':
        end=get(s,0,'END')
        if end.get('state')==3 or get(s,0,'IDLE').get('fatal') or end.get('rc'):fail.append(s+' 终止异常')
        if [end.get(k) for k in ('pass','skip','miss')]!=totals[:3]:errors.append(s+' 总数不一致')
        if s=='U' and end.get('count')!=len(cases):errors.append('UMA 收尾总数')
        if end.get('state') not in (0,1,3):errors.append(s+' END')
        if end.get('state')==1:partial.append(s+' PARTIAL')
    if get('A',0,'END').get('state')!=get('U',0,'END').get('state'):errors.append('END 状态不一致')
    if extra:errors.append(extra)
    verdict='INCOMPLETE' if errors else 'FAIL' if fail else 'PARTIAL' if partial else 'PASS'
    lines=['# L25 双向 TCP','', '本次协议判定 '+verdict,'实网 '+('已请求，按单项核对' if remote else 'NOT_RUN'),
           '跨板受信 TLS、业务上传和 NOR 读取均为 NOT_RUN。TLS 行仅测客户端记录供数。','']
    for title,names in [('SPI 上行',['spiUp']),('SPI 下行',['spiDown']),('UMA 本机 TCP',['direct']),('双板裸 TCP',['forward','forward2']),('TLS 记录供数',['tls1','tls3']),('SPI 加密降级',['tlsSpi']),('4G 独立',['wanDirect']),('4G 转发',['wanForward'])]:
        if not all(n in slow for n in names):lines.append('- '+title+' NOT_RUN 或证据不足');continue
        values=[slow[n] for n in names]
        us=max(v[0] for v in values)
        confirmed=verdict=='PASS' and len(values)>1 and len({v[1:] for v in values})==1
        lines.append('- %s %s µs，较慢值 %.4f Mbps，3/5 Mbps %s，%s'%(title,[v[0] for v in values],N*8/us,goals(us),'同档两次' if confirmed else '仅观察'))
    for row in rows:
        if row.get('rate') and row.get('recv_us'):lines.append('- %s 接收实测 %s Mbps'%(row['name'],row['recv_Mbps']))
    for left,right in [('direct','forward'),('wanDirect','wanForward')]:
        if left in slow and right in slow:
            lines.append('- %s → %s 回执窗差 %d µs，含主机轮询，不能全部归因于 SPI。'%(left,right,slow[right][0]-slow[left][0]))
    lines+=['','下一步建议'+('先核对首个缺项或异常。' if verdict!='PASS' else '先查裸流的控制与信用等待。' if max(slow.get(k,(10**9,))[0] for k in ('forward','forward2'))*3>N*8 else '申请受控实网对照。' if not remote else '核对服务端同代回执。')]
    lines+=['']+['- '+v for v in (errors+fail+partial)]
    if folder:
        (folder/'RESULT.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
        with (folder/'cases.csv').open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=sorted({k for row in rows for k in row}));w.writeheader();w.writerows(rows)
    return verdict,lines
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('folder',type=Path)
    d=p.parse_args().folder
    print(analyze({s:(d/n).read_bytes() for s,n in FILES.items()},d)[0])
