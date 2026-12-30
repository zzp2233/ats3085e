"""Fixed offline subprocess. Import only the existing binary validators."""
import argparse
import sys
from pathlib import Path

from model import ROOT, digest, is_sha, load, require, canonical

UMA_ROOT = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')


def deny_transport(event, args):
    if event.startswith(('socket.', 'subprocess.')):
        raise RuntimeError('transport disabled in package checker')


def main():
    sys.addaudithook(deny_transport)
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('ats', 'uma', 'ats-metadata', 'uma-root'):
        parser.add_argument('--'+flag, type=Path, required=True)
    for flag in ('ats-sha', 'uma-sha'):
        parser.add_argument('--'+flag, required=True)
    args = parser.parse_args()
    require(args.uma_root.resolve() == UMA_ROOT.resolve(), 'select the authorized UMA source tree')
    require(is_sha(args.ats_sha) and is_sha(args.uma_sha), 'supply both pinned SHA-256 values')
    sys.path.insert(0, str(ROOT/'tools'))
    from flash_boards import verify_atf, load_uma
    meta = load(args.ats_metadata)
    require(args.ats.name.endswith('_KEEP_NOR_KEEP_NVRAM.fw') and meta['package']==args.ats.name
            and meta['sha256']==args.ats_sha and digest(args.ats)==args.ats_sha
            and meta['storage_flags']==[True,True,False], 'ATS digest or protection declaration mismatch')
    verify_atf(args.ats.read_bytes())
    require(args.uma.name.endswith('_APP_ONLY.zip') and args.uma.stat().st_size < 32 << 20, 'UMA APP_ONLY package required')
    app = load_uma(args.uma_root).validate(args.uma.read_bytes(),args.uma_sha)
    print(canonical(dict(status='verified-packages', ats_sha256=args.ats_sha, ats_atf=True,
                         ats_protection='bound-build-metadata', uma_sha256=args.uma_sha, uma_app_bytes=len(app))),end='')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
