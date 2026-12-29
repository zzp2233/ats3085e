"""Read-only cross-check of the V218 4 KiB timing round and recorded Shell watermarks."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT/'artifacts/board_test/V2/P4_V2_0'
sys.path.insert(0, str(ROOT/'.local/epd_testlib'))
from elftools.elf.elffile import ELFFile


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def review():
    folder = BASE/'V2.0.18'
    z = ROOT/'.local/v219/final4k/base/w52/zephyr'
    release = folder/'L49/R2'
    build = json.loads((release/'build.json').read_text('utf-8'))
    assert sha(release/build['package']) == build['sha256']
    assert sha(z/'zephyr.elf') == build['elf']
    config = set((z/'.config').read_text('utf-8').splitlines())
    assert {'CONFIG_SHELL_STACK_SIZE=4096','CONFIG_INIT_STACKS=y','CONFIG_THREAD_STACK_INFO=y',
            'CONFIG_STACK_SENTINEL=y','CONFIG_SHELL_BACKEND_SERIAL=y'} <= config
    with (z/'zephyr.elf').open('rb') as f:
        elf = ELFFile(f)
        stack, = elf.get_section_by_name('.symtab').get_symbol_by_name('shell_uart_stack')
        assert stack['st_size'] == 4096
    samples = {}
    values = []
    for number in range(49, 57):
        label = 'L'+str(number)
        d = folder/label
        with (d/'sample.csv').open(encoding='utf-8-sig', newline='') as f:
            row, = csv.DictReader(f)
        assert row['test_id'] == 'V218-'+label and row['source'] == 'LIVE'
        assert row['version'] == 'R2-'+build['version']+'-R10TIMING'
        assert row['route'] in ('A','B') and row['result'] in ('OK','FAIL')
        sample = dict(route=row['route'], result=row['result'], reason=row['reason'],
                      confirmed=row['account']=='CONFIRMED', sample_sha256=sha(d/'sample.csv'),
                      readings=[])
        samples[label] = sample
        diagnostic = d/'diagnostic.tsv'
        if not diagnostic.exists():
            sample.update(status='NO_DIAGNOSTIC', minimum=None)
            continue
        for i, line in enumerate(diagnostic.read_text('utf-8').splitlines(),1):
            if 'P4 STACK' not in line:
                continue
            match = re.fullmatch(r'(\d+)\t4\tP4 STACK (\w+) unused=(\d+)',line)
            assert match, (label,i)
            unused = int(match[3])
            assert 0 <= unused <= 4096
            sample['readings'].append(dict(line=i, point=match[2], unused=unused))
            values.append(unused)
        assert sample['readings'], label
        sample.update(status='OBSERVED', diagnostic_sha256=sha(diagnostic),
                      minimum=min(r['unused'] for r in sample['readings']))
    return dict(scope='V218_L49_R2_Shell_only', firmware=build['sha256'], elf=build['elf'],
                config_sha256=sha(z/'.config'), allocated=4096, samples=samples,
                observed=sum(s['minimum'] is not None for s in samples.values()),
                confirmed=sum(s['confirmed'] for s in samples.values()),
                readings=len(values), minimum=min(values), maximum=max(values),
                missing=[k for k,v in samples.items() if v['minimum'] is None])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    result = review()
    with args.output.open('x', encoding='utf-8') as f:
        json.dump(result, f, indent=2)
        f.write('\n')
    print({k:v for k,v in result.items() if k!='samples'})
