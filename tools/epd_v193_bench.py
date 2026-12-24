"""Check the archived EPD15 V1.9.3 package. Hardware requires an explicit switch."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys

STAGE = Path(__file__).resolve().parents[1] / "artifacts/board_test/V1/EPD15_V1_9_R3/V1.9.3"


def check_files(folder, manifest):
    for line in (folder / manifest).read_text(encoding="utf-8-sig").splitlines():
        digest, name = line.split("  ", 1)
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError("SHA-256 mismatch: " + name)


def check_plan():
    rows = json.loads((STAGE / "expected.json").read_text(encoding="utf-8"))
    plan = (STAGE / "plan.txt").read_text(encoding="utf-8").splitlines()
    steps = (STAGE / "BOARD_TEST.md").read_text(encoding="utf-8").split("\n### ")[1:]
    if len(rows) != 61 or len(steps) != 8:
        raise RuntimeError("incomplete V1.9.3 plan")
    actual = ["|".join((r["step"], r["command"][4:], r["frame"])) for r in rows]
    if actual != plan:
        raise RuntimeError("ARM reference and serial plan differ")
    for i, step in enumerate(steps[:7], 10):
        commands = re.findall(r"^epd (?!status$).+$", step, re.M)
        expected = [r["command"] for r in rows if r["step"] == str(i)]
        if not expected or commands != expected:
            raise RuntimeError("operator sheet mismatch for step " + str(i))
    print("PASS V1.9.3 manifests, 61 W52 actions and operator sheet", flush=True)


def read_trace(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [(r["step"], r["command"], r["frame"], r["crc"]) for r in csv.DictReader(f)]


def check_trace(paths):
    reference = read_trace(Path(__file__).resolve().parents[1] / "tests/fixtures/epd_v193.csv")
    steps = [str(i) for i, n in enumerate((7, 8, 15, 5, 15, 6, 5, 10), 10) for _ in range(n)]
    if [row[0] for row in reference] != steps:
        raise RuntimeError("Incomplete V1.9.3 reference")
    for rows, count in ((reference[:61], 49), (reference[61:], 6)):
        if sum(bool(re.fullmatch("[0-9a-f]{8}", row[3])) for row in rows) != count:
            raise RuntimeError("Invalid CRC count")
    if not paths:
        print("PASS reference structure, 71 actions and 55 CRCs")
        return
    actual = [row for path in paths for row in read_trace(path)]
    if not actual:
        raise RuntimeError("No timing rows")
    expected = reference[61:] if actual[0][0] == "17" else reference[:61] if len(paths) == 1 else reference
    if len(actual) != len(expected):
        raise RuntimeError(f"Expected {len(expected)} actions, got {len(actual)}")
    for i, (row, ref) in enumerate(zip(actual, expected), 1):
        if row != ref:
            raise RuntimeError(f"Timing row {i}: expected {ref}, got {row}")
    print(f"PASS {len(actual)} actions, {sum(r[3] != '-' for r in actual)} CRCs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--w52-flashed-recording", action="store_true")
    modes.add_argument("--nqz02-flashed-recording", action="store_true")
    modes.add_argument("--timing", type=Path, nargs="+", help="W52 and/or legacy timing.csv, in order")
    args = parser.parse_args()
    check_trace(args.timing)
    if args.timing:
        return
    if not STAGE.is_dir() and not (args.w52_flashed_recording or args.nqz02_flashed_recording):
        print("Local acceptance archive absent, skipped manifest checks")
        return
    check_files(STAGE.parent, "SHA256SUMS.txt")
    check_files(STAGE, "SHA256SUMS.txt")
    check_files(STAGE, "INPUT_SHA256.txt")
    check_plan()
    sys.path.insert(0, str(STAGE))
    if args.w52_flashed_recording or args.nqz02_flashed_recording:
        runpy.run_path(str(STAGE / "bench.py"), run_name="__main__")


if __name__ == "__main__":
    main()
