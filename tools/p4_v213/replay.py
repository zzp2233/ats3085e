"""Replay both L28 paths on either ELF, or build and exercise L29."""
from pathlib import Path
import argparse
import hashlib
import subprocess
import sys
import uuid

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parents[1]
LEGACY = ROOT/'tools/p4_v212'
sys.path.insert(0, str(LEGACY))
from build import build
from audit import check_history
from run import verify_files
from dual import ARCHIVE, DIGEST, digest, Dual
from peer import deny_network, send

DELIVERY = ARCHIVE.parent/'V2.0.13'
BASE = ROOT/'.local/t213'


def history():
    """The old input hashes apply to the L28 tree. Recover only changed
    preimages in memory from its own sealed new-file patch, without writes."""
    check_history()
    verify_files(ARCHIVE, ARCHIVE/'SHA256SUMS.txt')
    patch = (ARCHIVE/'L28.patch').read_bytes()
    restored = []
    lines = (ARCHIVE/'source.sha256').read_text(encoding='utf8').splitlines()
    for row in lines:
        expected, name = row.split('  ', 1)
        if digest(ROOT/name) == expected:
            continue
        assert '/src/main/p4_tls/' in name
        part = patch.split(b'+++ b/'+name.encode()+b'\n', 1)[1].split(b'diff --git ', 1)[0]
        hunk, *body = part.splitlines(keepends=True)
        assert hunk.startswith(b'@@ -0,0 ') and all(v.startswith(b'+') for v in body)
        assert hashlib.sha256(b''.join(v[1:] for v in body)).hexdigest() == expected
        restored.append(Path(name).name)
    print('L28 source PASS', len(lines), 'sealed preimages', restored, flush=True)


def run(script, *args):
    subprocess.run([sys.executable, '-B', '-X', 'utf8', script, *args], cwd=ROOT, check=True)


def both(arm):
    run(LEGACY/'offline.py', arm)
    dual(arm)


def dual(arm):
    path = arm/'zephyr/zephyr.elf'
    uma = ARCHIVE/'uma/app.elf'
    assert digest(uma) == DIGEST
    print('ATS', digest(path), 'UMA', DIGEST, flush=True)
    with subprocess.Popen([sys.executable, '-B', LEGACY/'peer.py'], cwd=ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        try:
            device = Dual(path, peer, uma)
            for case in ('good','offset','large','wrong_host','disconnect','recovery','full'):
                device.test(case)
            send(peer.stdin, b'')
            assert peer.wait(timeout=10) == 0
        finally:
            if peer.poll() is None:
                peer.kill()
    assert digest(uma) == DIGEST
    print('PASS 7 L28 dual ARM cases', flush=True)


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    sys.addaudithook(deny_network)
    p = argparse.ArgumentParser()
    p.add_argument('--mode', choices=('all','archive','check','compat','dual','rebuild','conflicts'),
                   default='all')
    p.add_argument('--arm', type=Path)
    args = p.parse_args()
    history()
    if args.mode in ('check','all'):
        verify_files(DELIVERY, DELIVERY/'SHA256SUMS.txt')
        verify_files(ROOT, DELIVERY/'source.sha256')
    if args.mode in ('all','archive'):
        both(ARCHIVE/'arm')
    arm = args.arm or DELIVERY/'arm'
    if args.mode in ('rebuild','conflicts'):
        name = uuid.uuid4().hex[:8]
        for conflict in ('TLS','TCP','SPI','PIPE'):
            build('client', BASE/(name+conflict), conflict)
        if args.mode == 'rebuild':
            arm, daily = BASE/('a'+name), BASE/('d'+name)
            print('outputs', arm, daily, flush=True)
            build('client', arm)
            build('daily', daily)
            run(TOOLS/'inspect_build.py', arm, daily)
    if args.mode == 'dual':
        dual(arm)
    if args.mode in ('all','rebuild','compat'):
        both(arm)
    if args.mode in ('all','rebuild'):
        run(TOOLS/'series.py', arm/'zephyr/zephyr.elf')
    print('PASS', args.mode, 'offline only, L29 board NOT_RUN')


if __name__ == '__main__':
    main()
