"""Report only selected P4 desktop threads. Never export command text or outputs."""
import argparse
import csv
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import defaultdict
from turn_timing import stamp, seconds, clock


def classify(p):
    s = (p.get('input') or p.get('arguments') or '').lower()
    for pattern, action in [
        (r'write_stdin', '查询或等待进程'), (r'apply_patch', '修改文件'),
        (r'uma_oneclick.py run', '启动一键实测'), (r'unittest|pytest', '运行自动测试'),
        (r'build\.py|west build|cmake --build|ninja |build\.bat', '构建相关'),
        (r'git (rev-parse|diff|status|log)', '核对仓库'),
        (r'get-content|select-string|\brg |read_text|read_bytes', '读取或检索资料'),
        (r'set-content|add-content|write_text|out-file', '写入文件'),
        (r'get-childitem|test-path|resolve-path', '核对路径或产物'),
        (r'replay|verify|audit', '复算或校验'), (r'flash|install|burn', '安装相关'),
        (r'capture|uart|serial|probe', '采集或串口相关'), (r'wait|sleep', '等待相关')]:
        if re.search(pattern, s):
            return action
    return '其他工具调用'


def collect(file, day):
    current = None
    for line in file.open(encoding='utf-8-sig'):
        event = json.loads(line)
        p = event['payload']
        k = p.get('type')
        if k == 'task_started':
            if current is not None:
                raise ValueError('unclosed turn')
            current = (stamp(event), p['turn_id'], {})
        elif current:
            start, key, calls = current
            if k in ('custom_tool_call', 'function_call'):
                calls[p['call_id']] = [stamp(event), classify(p), None]
            elif k in ('custom_tool_call_output', 'function_call_output') and p.get('call_id') in calls:
                calls[p['call_id']][2] = stamp(event)
            elif k in ('task_complete', 'turn_aborted'):
                end = stamp(event)
                if end > day and start < day + timedelta(days=1):
                    yield max(day, start), min(day + timedelta(days=1), end), key, calls, k
                current = None
    if current:
        raise ValueError('active turn in selected log')


def save(out, title, fields, rows):
    with (out / (title + '.csv')).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(fields.split())
        writer.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('folder', type=Path)
    ap.add_argument('sessions', type=Path)
    ap.add_argument('day')
    args = ap.parse_args()
    day = datetime.strptime(args.day, '%Y-%m-%d').replace(tzinfo=timezone(timedelta(hours=8)))
    folder = args.folder
    out = folder / (day.strftime('%Y%m%d') + '子对话计时')
    out.mkdir(exist_ok=True)
    history = (folder / 'L102至L183逐笔耗时与产出.md').read_text(encoding='utf-8-sig')
    ledger = (folder / '逐笔总账.md').read_text(encoding='utf-8-sig')
    titles = dict(re.findall(r'^### (L\d+) · (.+)$', ledger, re.M))
    windows = []
    for row in history.splitlines():
        if re.match(r'^\|L\d+\|2\.0\.', row):
            _, label, stage, title, start, end, *_ = row.split('|')
            windows.append((stage, start, end, label))
            titles[label] = title
    labels = json.loads((folder/'L188至L192计时.json').read_text(encoding='utf-8-sig'))
    labels.update(json.loads((folder/'L193至L196计时.json').read_text(encoding='utf-8-sig')))
    later = {('2.0.24','01a2c61f'):'L184', ('2.0.29','01a2c61f'):'L185',
             ('2.0.29','01a2c632'):'L186', ('2.0.24','01a2c63a'):'L187'}
    data, steps, gaps = [], [], []
    categories = defaultdict(list)
    versions = dict(re.findall(r'\[V(2\.0\.\d+)\]\(codex://threads/([a-f0-9-]{36})\)',history))
    for stage, uid in versions.items():
        path, = args.sessions.glob('*/rollout-*'+uid+'.jsonl')
        for start, end, key, calls, kind in collect(path, day):
            tag = start.strftime('%m-%d %H:%M:%S')
            spec = labels.get(key[:8], {})
            label = spec.get('label') or next((n for v,s,e,n in windows if v == stage and s <= tag <= e),None)
            if not label:
                label = later.get((stage,key[:8]), '待核对')
                if f'|{stage} 报到|{tag}|' in history:
                    label = '报到'
            task = titles.get(re.sub(r'[^0-9]+$', '', label), label)
            prev = start
            active = polls = count = 0
            base = [stage,label,task,key[:8]]
            for i,(a,category,b) in enumerate(calls.values(),1):
                if b and b <= start or a >= end:
                    continue
                a = max(a,start)
                name = spec.get('steps',{}).get(str(i),category)
                if a > prev:
                    gaps.append(base+[clock(prev),clock(a),seconds(prev,a),'调用前'])
                added = max(0,seconds(max(a,prev),min(b,end))) if b else 0
                diff = seconds(a,min(b,end)) if b else ''
                steps.append(base+[i,name,clock(a),clock(min(b,end)) if b else '缺回执',diff,max(0,seconds(prev,a)),added,category])
                categories[category].append(added)
                active += added
                count += 1
                polls += int(category == '查询或等待进程')
                prev = max(prev, min(b or a,end))
            if prev < end:
                gaps.append(base+[clock(prev),clock(end),seconds(prev,end),'末次返回至结束'])
            total = seconds(start,end)
            data.append(base+[clock(start),clock(end),total,count,polls,round(active,3),round(total-active,3),'中断' if kind=='turn_aborted' else '交回'])
    data.sort(key=lambda r:r[4])
    steps.sort(key=lambda r:r[6])
    prefix = '阶段 笔次 任务 派工短号 '
    save(out,'派工',prefix+'开始北京时间 结束北京时间 耗时秒 调用数 进程查询数 调用覆盖秒 无调用记录秒 状态',data)
    save(out,'动作',prefix+'序号 动作 开始北京时间 返回北京时间 总秒 前置间隔秒 新增覆盖秒 自动分类',steps)
    save(out,'调用间隔',prefix+'开始北京时间 结束北京时间 间隔秒 位置',sorted(gaps,key=lambda r:-r[6]))
    rows=[]
    for stage in sorted(versions):
        tasks=[r for r in data if r[0]==stage]
        rows.append([stage,len(tasks)]+[round(sum(r[j] for r in tasks),3) for j in range(6,11)])
    save(out,'阶段','阶段 派工数 累计秒 工具调用数 进程查询数 调用覆盖秒 无调用记录秒',rows)
    categories=sorted([[k,len(v),round(sum(v),3)] for k,v in categories.items()],key=lambda x:-x[1])
    save(out,'类别','类别 次数 调用覆盖秒',categories)
    stop=clock(day)
    holes=[]
    for row in data:
        if row[4]>stop:
            holes.append([stop,row[4],seconds(datetime.fromisoformat(stop),datetime.fromisoformat(row[4]))])
        stop=max(stop,row[5])
    save(out,'派工间隔','开始北京时间 结束北京时间 没有子对话在跑的秒数',sorted(holes,key=lambda x:-x[-1]))
    print(len(data), len(steps), 'missing',sum(r[7]=='缺回执' for r in steps), 'unassigned',[(x[0],x[4]) for x in data if x[1]=='待核对'])
    print('elapsed',seconds(day,datetime.fromisoformat(stop.replace(' ','T')+'+08:00')), 'gaps',round(sum(x[2] for x in holes),3))
    print(*rows,sep='\n')
    print(*categories,sep='\n')


if __name__ == '__main__':
    main()
