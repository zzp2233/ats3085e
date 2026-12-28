"""L28 offline replay. Optionally rebuild in fresh output directories."""
import argparse
from pathlib import Path
import subprocess
import sys
import uuid
from build import BASE, ROOT, build
from audit import audit, check_history, sha

TOOLS = Path(__file__).resolve().parent
ARCHIVE = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.12'


def verify_files(root, manifest):
    lines = manifest.read_text(encoding='utf-8').splitlines()
    assert lines
    for line in lines:
        digest, name = line.split('  ', 1)
        p = (root/name).resolve()
        p.relative_to(root)
        if sha(p) != digest:
            raise RuntimeError('SHA256 mismatch: '+name)
    print('SHA256 PASS', manifest.name, len(lines), flush=True)


def main():
    if not __debug__:
        raise SystemExit('assertions required')
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--rebuild', action='store_true')
    mode.add_argument('--check', action='store_true')
    parser.add_argument('cases', nargs='*')
    opts = parser.parse_args()
    check_history()
    if opts.rebuild:
        name = uuid.uuid4().hex[:8]
        client, daily = BASE/('a'+name), BASE/('d'+name)
        print('new outputs', client, daily, flush=True)
        for item in ('TLS', 'TCP', 'SPI', 'PIPE'):
            build('client', BASE/(name+item), item)
        build('client', client)
        build('daily', daily)
        audit(client, True)
        audit(daily, False)
    else:
        verify_files(ARCHIVE, ARCHIVE/'SHA256SUMS.txt')
        verify_files(ROOT, ARCHIVE/'source.sha256')
        if opts.check:
            return
        client = ARCHIVE/'arm'
    subprocess.run([sys.executable, '-B', '-X', 'utf8', TOOLS/'offline.py', client, *opts.cases],
                   cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
