"""P4 planning and offline evidence review."""
import argparse
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from evidence import analyze, report
from model import ARCHIVE, canonical, load, plan, require
from state import State, stage_clock, utc_now

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / 'plan.example.json'
L184_TMP = ARCHIVE / 'V2.0.24/L184/tmp'


def emit(data):
    print(canonical(data), end='')


def workspace(path):
    path = path.resolve()
    relative = path.relative_to(ARCHIVE.resolve()).parts
    require(len(relative) >= 4 and re.fullmatch(r'V2[.]0[.][0-9]+', relative[0])
            and re.fullmatch(r'L[1-9][0-9]*', relative[1]) and int(relative[1][1:]) >= 184
            and relative[2] == 'tmp' and path.parent.is_dir(),
            'select a dedicated workspace under an existing automation run tmp directory')
    if path.exists():
        require(path.is_dir() and all(item.name in ('state.sqlite3','state.sqlite3-journal',
                'state.sqlite3-wal','state.sqlite3-shm') for item in path.iterdir()),
                'workspace contains unrelated files')
    for name in ('state.sqlite3','state.sqlite3-journal','state.sqlite3-wal','state.sqlite3-shm'):
        require(not (path / name).is_symlink(), 'workspace database must not be a link')
    return path


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode')
    for name in ('plan','replay','report','status','restore-accept','receipt','claim','ack','resume'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--config',type=Path,default=TEMPLATE)
        if name in ('replay','report','status','restore-accept','receipt','ack'):
            cmd.add_argument('--archive',type=Path,default=ARCHIVE)
        if name in ('claim','ack','resume'):
            cmd.add_argument('--workspace',type=Path,required=True)
        if name in ('claim','ack','receipt','restore-accept'):
            cmd.add_argument('--slot',type=int,required=True)
        if name == 'ack':
            cmd.add_argument('--a-review', action='store_true', required=True)
    pkg = sub.add_parser('verify-build',help='validate existing protected packages in an offline child')
    for flag in ('ats','uma','ats-metadata','uma-root'):
        pkg.add_argument('--'+flag,type=Path,required=True)
    for flag in ('ats-sha','uma-sha'):
        pkg.add_argument('--'+flag,required=True)
    pkg.add_argument('--timeout-s',type=int,default=30)
    for name in ('live','upload','query-live','flash','reboot','build'):
        sub.add_parser(name,help='disabled for L184')
    sub.add_parser('local',help='L185 local module, pass its own arguments')
    sub.add_parser('board',help='review ordered local board evidence')
    return parser


def package(args):
    require(args.timeout_s > 0, 'invalid timeout')
    argv = [sys.executable,'-B',str(HERE/'package_check.py')]
    for flag in ('ats','uma','ats-metadata','uma-root','ats-sha','uma-sha'):
        argv.extend(('--'+flag,str(getattr(args,flag.replace('-','_')))))
    started, tick = utc_now(), time.monotonic_ns()
    try:
        result = subprocess.run(argv,capture_output=True,text=True,timeout=args.timeout_s)
    except subprocess.TimeoutExpired:
        emit(dict(status='timeout',started=started,elapsed_ns=stage_clock(tick,time.monotonic_ns()),exit_code=124))
        return 124
    emit(dict(started=started,elapsed_ns=stage_clock(tick,time.monotonic_ns()),exit_code=result.returncode,
              stdout=result.stdout,stderr=result.stderr))
    return result.returncode


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['board']:
        if argv[1:2] not in (['verify-source'], ['replay'], ['--help'], ['-h']):
            print('board: select verify-source or replay. No device access.',file=sys.stderr)
            return 3
        from local_board import main as board_main
        return board_main(argv[1:])
    if argv[:1] == ['local']:
        try:
            from local_accept import main as local_main
        except ModuleNotFoundError as exc:
            if exc.name != 'local_accept':
                raise
            print('L185 local acceptance module unavailable',file=sys.stderr)
            return 3
        return local_main(argv[1:])
    if argv[:1] and argv[0] in ('live','upload','query-live','flash','reboot','build') and not any(
            option in argv[1:] for option in ('-h','--help')):
        print('L184 offline scope: action disabled',file=sys.stderr)
        return 3
    args = parser_for_cli().parse_args(argv or ['plan'])
    try:
        if args.mode == 'verify-build':
            return package(args)
        config = plan(load(args.config))
        if args.mode == 'plan':
            emit(config)
            return 0
        if args.mode in ('claim','ack','resume'):
            state = State(workspace(args.workspace), config)
            if args.mode == 'resume':
                emit(state.snapshot())
            elif args.mode == 'claim':
                state.claim(args.slot)
                emit(dict(slot=args.slot,status='claimed'))
            else:
                evidence = slot_result(args, config)
                require(evidence['status'] in ('complete','failed-no-body'),
                        'terminal evidence required for review')
                state.review(args.slot,evidence['archive_manifest_sha256'])
                emit(dict(slot=args.slot,status='reviewed',evidence=evidence['archive_manifest_sha256']))
            return 0
        if args.mode in ('receipt','restore-accept'):
            result = slot_result(args,config)
            if args.mode == 'restore-accept':
                require(config['slots'][args.slot-1]['type']=='restore','restore slot required')
        else:
            result = report(config,args.archive)
        emit(result)
        statuses = [row['status'] for row in result.get('slots',[result])]
        if any(status in ('evidence-incomplete','reconcile-original') for status in statuses):
            return 2
        return 4 if args.mode=='restore-accept' and result['status']=='written-boot-pending' else 0
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:
        print(str(exc),file=sys.stderr)
        return 2


def slot_result(args,config):
    require(1 <= args.slot <= len(config['slots']), 'slot outside plan')
    archive = args.archive.resolve()
    folder = (archive / config['slots'][args.slot-1]['archive']).resolve()
    require(folder.is_relative_to(archive), 'evidence outside archive')
    return analyze(folder,config,args.slot)


if __name__ == '__main__':
    sys.exit(main())
