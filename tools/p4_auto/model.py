import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / 'artifacts/board_test/V2/P4_V2_0'


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def digest(path):
    with path.open('rb') as src:
        h = hashlib.sha256()
        for block in iter(lambda: src.read(1024 * 1024), b''):
            h.update(block)
        return h.hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, indent=2) + chr(10)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def is_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def plan(config):
    require(config['route'] == 'B', 'only route B is supported')
    require(config['failure'] == 'freeze-reconcile-original', 'invalid failure policy')
    require(config['startup'] == 'ATS-then-UMA', 'invalid startup sequence')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', config['endpoint_alias']), 'use an endpoint alias')
    require(type(config['timeout_s']) is int and config['timeout_s'] > 0, 'invalid timeout')
    require(type(config['recording']['bytes']) is int and config['recording']['bytes'] > 0
            and is_sha(config['recording']['sha256']), 'invalid recording identity')
    for role in ('baseline', 'candidate'):
        pair = config[role]
        require(all(pair[board]['label'] and is_sha(pair[board]['sha256'])
                    for board in ('ats', 'uma')), 'missing firmware identity')
    capture = config['capture']
    require(capture['channels'] == [2, 3, 5] and capture['sample_hz'] == 25000000
            and capture['duration_ms'] == 1000, 'unsupported capture profile')
    slots = config['slots']
    require(isinstance(slots, list) and slots, 'at least one slot required')
    pens = []
    for entry in slots:
        stage, pen = entry['archive'].split('/')
        require(re.fullmatch(r'V2[.]0[.][0-9]+', stage) is not None and
                re.fullmatch(r'L[1-9][0-9]*', pen) is not None, 'invalid archive label')
        require(entry['trace'] in ('on', 'off') and entry['pair'] in ('baseline', 'candidate')
                and entry['type'] in ('upload', 'restore', 'local'), 'invalid slot')
        if entry['type'] == 'upload':
            require(re.fullmatch(r'tmp/[A-Za-z0-9_-]+[.]jsn', entry['manifest']),
                    'invalid upload manifest path')
        pens.append(int(pen[1:]))
    require(pens == sorted(set(pens)), 'slot numbers must be unique and increasing')
    return config
