"""Create the upload manifest for a completed M4A on the 3085."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct


def manifest(path, local_id, duration_ms, recorded_at, part_kib):
    if not re.fullmatch(r"[0-9]{14}", local_id):
        raise ValueError("localFileId must be 14 digits")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,58}\.m4a", path.name):
        raise ValueError("recording name must be an ASCII .m4a basename, up to 63 bytes")
    if not 0 < duration_ms <= 0xffffffff or not 1 <= part_kib <= 4096:
        raise ValueError("duration must be positive and part size must be 1 to 4096 KiB")
    stamp = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("recorded-at requires a time zone, e.g. +08:00 or Z")
    stamp = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    digest = hashlib.sha256()
    with path.open("rb") as source:
        size = source.seek(0, 2)
        if not 0 < size <= 0x7fffffff:
            raise ValueError("recording size is out of range")
        source.seek(0)
        head_size = min(size, 100)
        tail_size = min(size - head_size, 100)
        head = tail = b""
        hashed_bytes = 0
        while True:
            chunk = source.read(65536)
            if not chunk:
                break
            if len(head) < head_size:
                head += chunk[:head_size - len(head)]
            if tail_size:
                tail = (tail + chunk)[-tail_size:]
            digest.update(chunk)
            hashed_bytes += len(chunk)
        if hashed_bytes != size or len(head) != head_size or len(tail) != tail_size:
            raise ValueError("recording length changed while preparing manifest")

    return dict(localFileId=local_id, originalFileName=path.name, recordedAt=stamp,
                fileSize=size, durationMs=duration_ms, partSize=part_kib * 1024,
                fileMd5=hashlib.md5(head + tail + struct.pack("<I", size)).hexdigest(),
                sha256=digest.hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("output", type=Path, help="new manifest path, e.g. rec01.jsn")
    parser.add_argument("--local-id", required=True)
    parser.add_argument("--duration-ms", type=int, required=True)
    parser.add_argument("--recorded-at", required=True)
    parser.add_argument("--part-kib", type=int, default=4096)
    args = parser.parse_args()
    try:
        data = manifest(args.recording, args.local_id, args.duration_ms, args.recorded_at, args.part_kib)
        with args.output.open("x", encoding="ascii") as output:
            output.write(json.dumps(data, separators=(",", ":")) + "\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
