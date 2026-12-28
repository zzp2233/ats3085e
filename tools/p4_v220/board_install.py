"""FAT inventory and durable one-shot receipts shared by the board tools."""
import os

from board_prepare import AUDIO_SHA, digest, require


def inventory(folder):
    require(folder.is_dir(), 'missing NOR snapshot')
    result = {}
    for p in folder.rglob('*'):
        rel = p.relative_to(folder).as_posix().casefold()
        if rel.split('/')[0] == 'system volume information':
            continue
        require(not (p.stat().st_file_attributes & 0x400), 'unexpected reparse point')
        require(rel not in result, 'ambiguous FAT name')
        result[rel] = None if p.is_dir() else digest(p)
    require(result.get('p4large35.m4a') == AUDIO_SHA, 'missing controlled source')
    return result


def lock_once(path, receipt_sha):
    with path.open('x', encoding='ascii') as stream:
        print(receipt_sha, file=stream)
        stream.flush()
        os.fsync(stream.fileno())
