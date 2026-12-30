"""Compare two archived five-round device acceptance reports. Durations are seconds."""
import argparse
import csv
from dataclasses import dataclass
import math
from pathlib import Path, PureWindowsPath
import re
from statistics import median

if __package__:
    from .eff_summary import Reader, read_pins, summarize
else:
    from eff_summary import Reader, read_pins, summarize


@dataclass(frozen=True)
class Metric:
    path: str
    label: str
    level: str
    divisor: int = 1


METRICS = (
    Metric('invocation_seconds', '单轮流程', '整轮'),
    Metric('seconds.preflight', '写入前保护检查', '主项'),
    Metric('seconds.write_and_auto_start', '写入与自动启动', '主项'),
    Metric('seconds.ordered_acceptance', '顺序验收', '主项'),
    Metric('vendor_write_seconds', '下载器写入', '子项'),
    Metric('download_launch_to_start_confirmation_seconds', '下载启动至确认自启', '子项'),
    Metric('sdk_drain_seconds', 'SDK 收尾等待', '子项'),
    Metric('ordered_seconds.precheck', '顺序验收预检', '子项'),
    Metric('ordered_seconds.ats-first', 'ATS 先启动', '子项'),
    Metric('ordered_seconds.uma-second', 'UMA 后启动', '子项'),
    Metric('ordered_seconds.ats-remount', 'ATS 重新挂载', '子项'),
    Metric('ordered_seconds.fat-and-eject', '文件盘点和安全退出', '子项'),
    Metric('ordered_seconds.local-once', '本地传输与观察', '子项'),
    Metric('ordered_seconds.post-local', '传输后保护读回', '子项'),
    Metric('local.uart_echo_to_pass_ns', '本地命令回显至通过', '明细', 10**9),
    Metric('local.post_terminal_ns', '终态至串口采集结束', '明细', 10**9),
)

DETAILS = (
    ('preflash', '写前', {
        'initial_usb_and_idle': '初始 USB 与空闲检查', 'initial_observation': '初始观察',
        'initial_at': '初始 AT 检查', 'app_and_parameters': '应用和参数读回',
        'journal_read': '保护链读回', 'journal_archive_and_compare': '链归档与比较',
        'nvram_double_read': 'NVRAM 双读', 'inventory_ats_boot': 'ATS 盘点启动',
        'fat_and_recording': 'FAT 与录音校验', 'fat_inventory_read': 'FAT 清单读取',
        'fat_volume_ready': '等待 FAT 卷就绪', 'uart_archive': '串口归档',
    }),
    ('ordered.before', '顺序验收前', {
        'initial_at': '初始 AT 检查', 'initial_observation': '初始观察',
        'app_and_parameters': '应用和参数读回', 'journal_read': '保护链读回',
        'journal_archive_and_compare': '链归档与比较', 'nvram_double_read': 'NVRAM 双读',
    }),
    ('ordered.after', '顺序验收后', {
        'app_and_parameters': '应用和参数读回', 'journal_read': '保护链读回',
        'journal_archive_and_compare': '链归档与比较', 'nvram_double_read': 'NVRAM 双读',
        'final_at_and_usb': '最终 AT 与 USB 检查',
    }),
    ('ordered', '顺序验收', {
        'archive_reference': '归档基准检查', 'board_uart_archive': '板端串口归档',
        'local_command_to_terminal': '本地发令至终态', 'local_uart_archive_and_replay': '本地串口归档与复算',
        'open_adapters_and_idle_check': '连接适配器与空闲检查', 'post_terminal_observation': '终态后观察',
        'pre_local_fat_and_recording': '本地传输前 FAT 与录音校验',
        'pre_local_msc_eject': '本地传输前安全退出 MSC', 'pre_local_msc_ready': '本地传输前 MSC 就绪',
    }),
)
METRICS += (Metric('timing_detail_seconds.write_receipt_and_usb', '写入回执与 USB 检查', '明细'),)
METRICS += tuple(Metric(f'timing_detail_seconds.{path}.{key}', f'{prefix}{label}', '明细')
                 for path, prefix, keys in DETAILS for key, label in keys.items())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def package_identity(report):
    packages = {}
    for item in report['inputs']['packages']:
        suffix = PureWindowsPath(item['path']).suffix.lower()
        sha = item['sha256']
        require(suffix in ('.fw', '.zip') and suffix not in packages and re.fullmatch('[0-9a-f]{64}', sha),
                '固件包类型或 SHA-256 无效')
        packages[suffix] = sha
    require(set(packages) == {'.fw', '.zip'}, '缺少双端固件包')
    return packages


def load_group(archive):
    reader = Reader(archive)
    reader.pins = read_pins(reader, 'SHA256SUMS.txt')
    report = reader.obj('REPORT.json')
    require(report is not None and not reader.issues, f'{archive.name} 报告摘要校验失败 {reader.issues}')
    return report, summarize(archive)


def validate(report, replay, name):
    require(report['group'] == replay['archive'] == name and report['decision'] == 'accepted'
            and report['stage'] == 'complete' and report['exit_code'] == 0,
            f'{name} 整组未验收完成')
    require(all(report[key] == 5 for key in ('rounds_required', 'successful_rounds', 'consecutive_passes'))
            and replay['status'] == 'accepted' and replay['accepted'] == 5 and replay['planned'] == 5,
            f'{name} 五轮独立证据未通过')
    expected = [f'R{number}' for number in range(1, 6)]
    rounds = report['rounds']
    require([row['round'] for row in rounds] == [row['round'] for row in replay['rounds']] == expected,
            f'{name} 轮次缺失、重复或顺序不一致')
    tids = set()
    packages = package_identity(report)
    for row, check in zip(rounds, replay['rounds']):
        local = row['local']
        require(row['decision'] == check['status'] == 'accepted' and row['resumed'] is False
                and row['downloader_auto_start'] is True and check['write']['auto_start'] is True
                and check['write']['sha256'] == packages['.zip'] and check['protected_readback'] is True
                and not check['pending'] and local == check['local'], f"{name} {row['round']} 回执不一致")
        require((local['bytes'], local['crc32'], local['resent']) == (3393986, '6abe20cd', 0),
                f"{name} {row['round']} 本地全长校验失败")
        tid = local['tid']
        require(type(tid) is int and tid > 0 and tid not in tids, f"{name} {row['round']} 事务重复或缺失")
        tids.add(tid)
    return packages, tids


def duration(row, metric):
    value = row
    for key in metric.path.split('.'):
        if isinstance(value, dict):
            value = value.get(key)
        elif value is not None:
            raise ValueError(f'{metric.path} 上级结构无效')
    if value is None:
        return None
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
            f'{metric.path} 耗时无效')
    return value / metric.divisor


def delta(before, after):
    if before is None or after is None:
        return None, None
    change = after - before
    return change, 100 * change / before if before else None


def compare(baseline, candidate):
    base, base_replay = load_group(baseline)
    new, new_replay = load_group(candidate)
    base_packages, base_tids = validate(base, base_replay, baseline.name)
    new_packages, new_tids = validate(new, new_replay, candidate.name)
    require(base_packages == new_packages, '两组固件包 SHA-256 不一致')
    require(not base_tids & new_tids, '两组事务 ID 有重用')
    for key in ('ats_version', 'records', 'fat_entries'):
        require(base['inputs'][key] == new['inputs'][key], f'两组 {key} 不一致')
    detail, overview = [], []
    for metric in METRICS:
        values = []
        for first, second in zip(base['rounds'], new['rounds']):
            before, after = duration(first, metric), duration(second, metric)
            change, percent = delta(before, after)
            values.append((before, after))
            detail.append((first['round'], first['local']['tid'], second['local']['tid'], metric.level,
                           metric.label, metric.path, before, after, change, percent))
        paired = [(before, after) for before, after in values if before is not None and after is not None]
        base_seen = [before for before, _ in values if before is not None]
        new_seen = [after for _, after in values if after is not None]
        if paired:
            before_total, after_total = map(math.fsum, zip(*paired))
            changes = [after - before for before, after in paired]
            change, percent = delta(before_total, after_total)
        else:
            before_total = after_total = change = percent = None
            changes = []
        overview.append((metric.level, metric.label, metric.path, len(base_seen), len(new_seen), len(paired),
                         sum_or_none(base_seen), sum_or_none(new_seen), before_total, after_total, change, percent,
                         median(changes) if changes else None))
    return detail, overview


def sum_or_none(values):
    return math.fsum(values) if values else None


def write_csv(path, header, rows):
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path, help='基线归档目录')
    parser.add_argument('candidate', type=Path, help='候选归档目录')
    parser.add_argument('output', type=Path, help='独立输出目录')
    args = parser.parse_args(argv)
    baseline, candidate, output = (path.resolve() for path in (args.baseline, args.candidate, args.output))
    try:
        require(baseline != candidate, '请选择两个独立归档')
        require(not any(output.is_relative_to(path) or path.is_relative_to(output) for path in (baseline, candidate)),
                '输出目录须与输入归档独立')
        detail, overview = compare(baseline, candidate)
        output.mkdir(exist_ok=True)
        require(not any(output.iterdir()), '输出目录必须为空')
        write_csv(output / '逐轮逐段.csv',
                  ('轮次', '基线事务', '候选事务', '层级', '设备侧指标', '报告字段', '基线秒', '候选秒',
                   '候选减基线秒', '变化百分比'), detail)
        write_csv(output / '汇总.csv',
                  ('层级', '设备侧指标', '报告字段', '基线有值轮数', '候选有值轮数', '可配对轮数',
                   '基线已测合计秒', '候选已测合计秒', '基线配对合计秒', '候选配对合计秒',
                   '候选减基线配对合计秒', '配对变化百分比', '单轮配对差值中位数秒'), overview)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.exit(2, f'{exc}'+chr(10))
    print(f'{baseline.name} / {candidate.name} 各五轮核验通过。导出 {len(detail)} 条逐轮记录和 {len(overview)} 项汇总。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
