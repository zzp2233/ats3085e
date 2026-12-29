"""Offline V2.0.18 review of one manually transcribed, redacted CSV."""
import argparse
import csv
import re
import sys
from pathlib import Path
from statistics import mean, median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p4_v205_r10.compare import ORDER, require

COMMON = "source env sha256 input_B clock".split()
TIMES = "start_ms tls0_ms tls1_ms body0_ms body1_ms reply_ms confirm_ms end_ms".split()
LIVE_SHA = "60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631"
FIELDS = ("seq route version test_id approval".split() + COMMON +
          "rsrp_dbm result reason body_B http account uploaded_B contiguous_B pending".split() + TIMES)


def number(row, key, optional=False):
    s = row[key]
    if optional and s == "NA":
        return None
    require(re.fullmatch(r"[0-9]{1,19}", s), key)
    return int(s)


def measure(r):
    model = r["source"] == "MODEL"
    require(model or r["source"] == "LIVE", "source")
    for key in ("version", "env", "test_id", "reason"):
        require(r[key] != "NA" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", r[key]), key)
    require(r["approval"] == ("SYNTHETIC" if model else "YES"), "approval")
    require(re.fullmatch(r"[a-f0-9]{64}", r["sha256"]), "sha256")
    size = number(r, "input_B")
    require(size > 0 and r["clock"] == "MONO_MS", "input_B or clock")
    require(re.fullmatch(r"-[1-9][0-9]{0,2}", r["rsrp_dbm"]) and int(r["rsrp_dbm"]) >= -200,
            "rsrp_dbm")
    ok = r["result"] == "OK"
    require(r["result"] in ("OK", "FAIL", "LOST") and (r["reason"] == "NONE") == ok, "result/reason")

    body, http, uploaded, contiguous, pending = (
        number(r, k, not ok) for k in ("body_B", "http", "uploaded_B", "contiguous_B", "pending"))
    require(all(x is None or x <= size for x in (body, uploaded, contiguous)), "byte count")
    require(contiguous is None or uploaded is None or contiguous <= uploaded, "contiguous_B")
    confirmed = r["account"] == "CONFIRMED"
    require(r["account"] in ("CONFIRMED", "PENDING", "REJECTED", "UNKNOWN"), "account")
    if confirmed:
        require(uploaded == contiguous == size and pending == 0, "account totals")
    if ok:
        require(body == size and 200 <= http < 300 and confirmed, "success evidence")
    if r["result"] == "LOST":
        require(http is None, "lost PUT response")

    missing_end = (r["source"] == "LIVE" and r["result"] == "FAIL" and
                   r["reason"] == "OBSERVATION_TIMEOUT" and r["end_ms"] == "NA")
    stamps = [number(r, k, not ok and k != "start_ms" and (k != "end_ms" or missing_end)) for k in TIMES]
    start, tls0, tls1, body0, body1, reply, confirm, end = stamps
    known = [x for x in stamps if x is not None]
    require(known == sorted(known) and (missing_end or end > start), "monotonic order")
    require((http is None) == (reply is None) and (http is None or 200 <= http <= 599), "reply")
    require(confirm is None or confirmed, "confirmation")
    require(tls1 is None or tls0 is not None, "tls0_ms")
    require(body1 is None or body0 is not None, "body0_ms")
    if ok:
        require(tls1 > tls0 and body1 > body0, "zero TLS/body duration")

    def span(a, b):
        return b - a if a is not None and b is not None else None

    windows = dict(tls_ms=span(tls0, tls1), body_ms=span(body0, body1),
                   reply_wait_ms=span(body1, reply), reconcile_ms=span(reply, confirm),
                   to_confirm_ms=span(body1, confirm), total_ms=span(start, end))
    if ok:
        for key in ("body", "total"):
            windows[key+"_Mbps"] = round(8 * body / windows[key+"_ms"] / 1000, 6)
    return windows


def review(stream, first_pen=32):
    reader = csv.DictReader(stream, strict=True)
    require(reader.fieldnames == FIELDS, "missing, extra or reordered columns")
    rows, versions, ids = [], {}, set()
    order = ""
    for i, r in enumerate(reader, 1):
        try:
            require(None not in r and all(r.values()), "missing value or extra column")
            require(r["seq"] == str(i), "seq")
            route = r["route"]
            order += route
            require(route in ("A", "B") and any(s.startswith(order) for s in (ORDER, ORDER[::-1])),
                    "expected ABBA/BAAB or BAAB/ABBA")
            require(versions.setdefault(route, r["version"]) == r["version"], "version drift")
            require(r["test_id"].lower() not in ids, "duplicate test_id")
            ids.add(r["test_id"].lower())
            if rows:
                for key in COMMON:
                    require(rows[0][key] == r[key], key + " changed")
            windows = measure(r)
            if r["source"] == "LIVE":
                require(ORDER.startswith(order) and r["test_id"] == f"V218-L{first_pen+i-1}", "registration")
                require(r["sha256"] == LIVE_SHA and r["input_B"] == "3393986", "recording")
            rows.append(dict(r, **windows))
        except ValueError as exc:
            raise ValueError(f"row {i}: {exc}") from exc
    require(rows, "empty CSV")
    return rows


def report(rows):
    print(rows[0]["source"], "manual review only")
    for r in rows:
        print(r["seq"], r["route"], r["version"], r["test_id"], r["result"], r["reason"],
              *(f"{k}={v if v is not None else 'NA'}" for k, v in r.items()
                if k in ("rsrp_dbm", "body_B", "http", "account") or k not in FIELDS))
    for route in "AB":
        results = [r["result"] for r in rows if r["route"] == route]
        print(route, *(f"{k}={results.count(k)}" for k in ("OK", "FAIL", "LOST")))
    if len(rows) != len(ORDER) or any(r["result"] != "OK" for r in rows):
        print("NO_COMPARISON incomplete series or unsuccessful attempt")
        return 1
    if rows[0]["source"] == "LIVE":
        signal = [int(r["rsrp_dbm"]) for r in rows]
        if min(signal) < -89 or max(signal) > -79 or max(signal) - min(signal) > 6:
            print("NO_COMPARISON RSRP outside registered limits")
            return 1
    for key in ("tls_ms", "body_ms", "reply_wait_ms", "reconcile_ms", "to_confirm_ms", "total_ms",
                "body_Mbps", "total_Mbps"):
        values = {route: [r[key] for r in rows if r["route"] == route] for route in "AB"}
        pairs = [a-b for a, b in zip(values["A"], values["B"])]
        spreads = [(abs(a-b), abs(c-d)) for a, b, c, d in values.values()]
        print(key, "A/B min,median,max", *((min(v), median(v), max(v)) for v in values.values()),
              "A/A B/B spreads", *spreads,
              "A-B pairs", pairs, "block means", mean(pairs[:2]), mean(pairs[2:]))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--first-pen", type=int, default=32,
                        help="first number of a separately registered eight-run series")
    args = parser.parse_args()
    try:
        with args.csv.open(encoding="utf-8-sig", newline="") as f:
            return report(review(f, args.first_pen))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
