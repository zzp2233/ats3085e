"""Local-only, metadata-only timeline of explicitly selected desktop turns."""
import argparse
import csv
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import re


def stamp(event):
    return datetime.fromisoformat(event['timestamp'].replace('Z', '+00:00')).astimezone(timezone(timedelta(hours=8)))


def seconds(start, end):
    return round((end - start).total_seconds(), 3)


def clock(time):
    return time.isoformat(' ', timespec='milliseconds')[:23]


def action(text, tool=''):
    if tool in ('wait', 'functions.wait'):
        return '等待原工具返回'
    if 'eff_pipeline.py' in text and '--authorize' in text:
        return '启动一键实测及等待'
    if 'tools.write_stdin' in text:
        return '查询运行中进程'
    if 'apply_patch' in text:
        return '编辑文件及关联操作'
    if 'unittest' in text:
        return '回归测试及关联操作'
    if 'git rev-parse' in text:
        return '仓库与环境核对'
    if 'Get-Content' in text or 'rg ' in text:
        return '资料或脚本检查及关联操作'
    return '命令执行与核对'


def timeline(events, labels):
    turns, current = {}, None
    for event in events:
        p = event['payload']
        kind = p.get('type')
        if kind == 'task_started':
            current = None
            for prefix in labels:
                if p['turn_id'].startswith(prefix):
                    if prefix in turns or current is not None:
                        raise ValueError('ambiguous turn prefix')
                    current = turns[prefix] = dict(start=stamp(event), calls={}, key=p['turn_id'])
            continue
        if current is None:
            continue
        if kind in ('custom_tool_call', 'function_call'):
            call = p['call_id']
            if call in current['calls']:
                raise ValueError('duplicate action')
            current['calls'][call] = [stamp(event), action(p.get('input', '') or '', p.get('name', '')), None]
        elif kind in ('custom_tool_call_output', 'function_call_output') and p.get('call_id') in current['calls']:
            current['calls'][p['call_id']][2] = stamp(event)
        elif kind == 'task_complete' and p['turn_id'] == current['key']:
            current.update(end=stamp(event), duration=p.get('duration_ms'))
            current = None
    rows, summary = [], []
    for prefix, spec in labels.items():
        turn = turns.get(prefix, {})
        if 'end' not in turn:
            raise ValueError('missing or incomplete turn ' + prefix)
        label, names = spec['label'], spec.get('steps', {})
        if not re.fullmatch(r'[A-Za-z0-9一-鿿_-]+', label):
            raise ValueError('invalid label')
        prev = turn['start']
        busy = polls = 0
        calls = turn['calls']
        for i, (start, default, end) in enumerate(calls.values(), 1):
            if not end or end < start or start < turn['start'] or end > turn['end']:
                raise ValueError('missing or invalid action time')
            name = names.get(str(i), default)
            if not re.fullmatch(r'[A-Za-z0-9一-鿿_、与 -]+', name):
                raise ValueError('invalid step name')
            polls += int(default in ('查询运行中进程', '等待原工具返回'))
            elapsed = seconds(start, end)
            added = max(0, seconds(max(prev, start), end))
            busy += added
            rows.append([label, i, name, clock(start), clock(end), elapsed, max(0, seconds(prev, start)), added])
            prev = max(prev, end)
        tail = seconds(prev, turn['end'])
        rows.append([label, '结束', '末次工具返回至交回', clock(prev), clock(turn['end']), '', tail, 0])
        total = seconds(turn['start'], turn['end'])
        summary.append([label, clock(turn['start']), clock(turn['end']), total, len(calls), polls,
                        round(busy, 3), round(total-busy, 3), tail, turn['duration']])
    return rows, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path)
    parser.add_argument('labels', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    labels = json.loads(args.labels.read_text(encoding='utf-8-sig'))
    with args.session.open(encoding='utf-8-sig') as src:
        rows, summary = timeline((json.loads(line) for line in src if line.strip()), labels)
    args.output.mkdir(parents=True, exist_ok=True)
    for suffix, fields, data in (
        ('步骤', '派工 序号 操作 开始北京时间 返回北京时间 调用秒 前置或收尾间隔秒 去重调用秒', rows),
        ('汇总', '派工 开始北京时间 交回北京时间 总秒 调用数 进程查询数 去重调用秒 全部间隔秒 收尾秒 平台记录毫秒', summary)):
        with (args.output / (args.labels.stem + suffix + '.csv')).open('w', encoding='utf-8-sig', newline='') as dst:
            writer = csv.writer(dst, lineterminator='\n')
            writer.writerow(fields.split())
            writer.writerows(data)
    print(len(summary), 'turns,', len(rows)-len(summary), 'calls')


if __name__ == '__main__':
    main()
