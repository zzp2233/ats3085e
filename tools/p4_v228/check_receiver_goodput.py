"""Check receiver-side goodput using local files and synthetic counters."""
import argparse
from decimal import Decimal
from pathlib import Path
import re


RECEIPT = re.compile(
    r"receiver tid=([0-9]+) bytes=([0-9]+) sha256=([0-9a-f]{64}) first_to_full_ns=([0-9]+)"
)
HISTORICAL_PAYLOAD_BYTES = 3_393_986
HISTORICAL_PAYLOAD_SHA256 = (
    "51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869"
)


def receiver_mbps(first_ns, first_total, last_ns, last_total, expected_total):
    """Measure byte growth between counters captured on one receiver clock."""
    if first_ns < 0 or last_ns <= first_ns:
        raise ValueError("timestamps must increase on the receiver clock")
    if not 0 <= first_total < last_total == expected_total:
        raise ValueError("invalid counters or incomplete payload")
    return Decimal((last_total - first_total) * 8_000) / (last_ns - first_ns)


def check_synthetic_samples():
    # Start the clock before reading payload, or pair the first read with its counter.
    samples = (
        ("full payload", (100, 0, 4_000_000_100, 3_000_000, 3_000_000), Decimal("6")),
        ("first read excluded", (100, 100_000, 3_000_000_100, 1_600_000, 1_600_000), Decimal("4")),
        ("zero elapsed", (100, 0, 100, 10, 10), None),
        ("reverse clock", (100, 0, 99, 10, 10), None),
        ("negative clock", (-1, 0, 100, 10, 10), None),
        ("partial payload", (100, 0, 101, 9, 10), None),
        ("excess payload", (100, 0, 101, 11, 10), None),
        ("no byte growth", (100, 10, 101, 10, 10), None),
        ("decreasing counter", (100, 11, 101, 10, 10), None),
    )
    for name, args, expected in samples:
        try:
            actual = receiver_mbps(*args)
        except ValueError:
            actual = None
        if actual != expected:
            raise AssertionError(f"{name}: expected {expected}, got {actual}")
        print(f"synthetic {name}: PASS ({'rejected' if actual is None else str(actual) + ' Mbps'})")


def check_historical_log(log_path):
    expected_cases = ("T full", "T badack", "H full")
    cases = []
    case = None
    for line_number, line in enumerate(log_path.read_text(encoding="utf-8").splitlines(), 1):
        if re.fullmatch(r"[TH] [a-z]+", line):
            case = line
        if not line.startswith("receiver "):
            continue
        receipt = RECEIPT.fullmatch(line)
        if receipt is None:
            raise ValueError(f"line {line_number}: malformed receipt")
        tid, total, digest, elapsed_ns = receipt.groups()
        if int(tid) <= 0 or digest != HISTORICAL_PAYLOAD_SHA256:
            raise ValueError(f"line {line_number}: invalid transaction or unexpected digest")
        # The old receiver takes the first timestamp after reading exactly one byte.
        rate = receiver_mbps(0, 1, int(elapsed_ns), int(total), HISTORICAL_PAYLOAD_BYTES)
        cases.append(case)
        print(f"historical loopback line={line_number} case={case!r} tid={tid} "
              f"bytes={total} interval_bytes={int(total) - 1} elapsed_ns={elapsed_ns} "
              f"interval_mbps={rate:.6f}")
    if tuple(cases) != expected_cases:
        raise ValueError(f"unexpected historical receipt cases: {cases}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="archived V2.0.3 test.log")
    check_synthetic_samples()
    check_historical_log(parser.parse_args().log)
