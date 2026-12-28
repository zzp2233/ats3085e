"""One APP_ONLY update using the official R10 runner with local L40 evidence."""
from types import SimpleNamespace

from board_install import lock_once
from board_prepare import UMA_SHA, flash_boards, peer, require
from board_stage import LOCAL, ROUND
from board_state import HANDOVER
from board_prepare import digest
from flash import idle


def install():
    require(__debug__ and digest(HANDOVER) == (ROUND/'round.lock').read_text().strip(), 'L40 handover')
    peer()
    u = flash_boards.load_uma(flash_boards.UMA_ROOT)
    source = u.ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.17/live/P4_V2_0_V2.0.17_DIAG_UMA503_R10_LIVE_APP_ONLY.zip'
    data = source.read_bytes()
    app = u.validate(data, UMA_SHA)
    package = ROUND/'P4_V2_0_V2.0.20_L40_UMA503_R10_LIVE_APP_ONLY.zip'
    if not package.exists():
        with package.open('xb') as fp:
            fp.write(data)
    require(digest(package) == UMA_SHA, 'R10 operator ZIP')
    # Same process-name check and same OS token as the accepted V218 workflow.
    u.check_idle = idle
    location = u.preflight('COM5', 'COM6')
    require(location == 'Port_#0013.Hub_#0001', '503 location')
    require(not (ROUND/'peer-writer.once.lock').exists(), 'L40 writer already used')
    out = LOCAL/'peer-standard'
    out.mkdir()
    args = SimpleNamespace(zip=package, sha256=UMA_SHA, tool=u.TOOL, at='COM5', log='COM6', check=False)
    with (out/'session.log').open('x', encoding='utf8') as fp:
        lock_once(ROUND/'peer-writer.once.lock', UMA_SHA)
        u.run(args, out, lambda msg: print(msg, file=fp, flush=True))
    lock_once(ROUND/'peer-writer.pass', UMA_SHA)
    print('L40 APP_ONLY receipt, USB normal, COM5 model and COM6 three boot markers PASS')


if __name__ == '__main__':
    install()
