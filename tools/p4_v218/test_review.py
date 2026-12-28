"""Run directly from the checkout. All mutations are in memory."""
import csv
import hashlib
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import review


class ReviewTest(unittest.TestCase):
    def setUp(self):
        with Path(__file__).with_name("synthetic.csv").open(encoding="utf-8", newline="") as f:
            self.rows = list(csv.DictReader(f))

    def read(self, fields=review.FIELDS):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(self.rows)
        buf.seek(0)
        return review.review(buf)

    def output(self, status):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(review.report(self.read()), status)
        return buf.getvalue()

    def test_abba_baab(self):
        first = self.read()[0]
        self.assertEqual(first["sha256"], hashlib.sha256(bytes(1000000)).hexdigest())
        self.assertEqual([first[k] for k in ("tls_ms", "body_ms", "reply_wait_ms", "reconcile_ms",
                                             "to_confirm_ms", "total_ms", "body_Mbps", "total_Mbps")],
                         [100, 4000, 100, 150, 250, 4500, 2, 1.777778])
        self.assertIn("A-B pairs [1000, 1100, 950, 1050] block means 1050 1000", self.output(0))

    def test_baab_abba(self):
        self.rows.reverse()
        for i, row in enumerate(self.rows, 1):
            row["seq"] = str(i)
        self.assertIn("A-B pairs [1050, 950, 1100, 1000] block means 1000 1050", self.output(0))

    def test_failure_and_lost_even_after_confirmation(self):
        self.rows[0].update(result="FAIL", reason="OPEN", account="UNKNOWN", end_ms="7",
                            body_B="0", http="NA", uploaded_B="NA", contiguous_B="NA", pending="NA",
                            **{k: "NA" for k in review.TIMES[1:-1]})
        self.rows[1].update(result="LOST", reason="TIMEOUT", http="NA", reply_ms="NA")
        self.rows[2].update(result="FAIL", reason="PARTIAL", body_B="500", http="503",
                            account="PENDING", uploaded_B="500", contiguous_B="500", pending="1",
                            confirm_ms="NA")
        rows = self.read()
        self.assertEqual(rows[0]["total_ms"], 7)
        self.assertEqual(rows[1]["to_confirm_ms"], 250)
        for row in rows[:3]:
            self.assertNotIn("body_Mbps", row)
            self.assertNotIn("total_Mbps", row)
        text = self.output(1)
        self.assertIn("B OK=2 FAIL=1 LOST=1", text)
        self.assertIn("NO_COMPARISON", text)
        self.assertNotIn("A-B pairs", text)

    def test_stopped_series(self):
        self.rows = self.rows[:4]
        self.assertIn("NO_COMPARISON", self.output(1))

    def test_live_observation_timeout_without_end(self):
        row = self.rows[0].copy()
        row.update(source="LIVE", approval="YES", result="FAIL", reason="OBSERVATION_TIMEOUT",
                   account="UNKNOWN", body_B="NA", uploaded_B="NA", contiguous_B="NA",
                   pending="NA", http="NA", **{key: "NA" for key in review.TIMES[1:]})
        measured = review.measure(row)
        self.assertIsNone(measured["total_ms"])
        self.assertNotIn("total_Mbps", measured)
        self.assertNotIn("body_Mbps", measured)
        for changes in (dict(source="MODEL", approval="SYNTHETIC"), dict(reason="EVIDENCE")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "end_ms"):
                review.measure(dict(row, **changes))
        with self.assertRaisesRegex(ValueError, "end_ms"):
            review.measure(dict(self.rows[0], source="LIVE", approval="YES", end_ms="NA"))

    def test_outlier_kept_and_block_reversal_visible(self):
        self.rows[4]["end_ms"] = "13400"
        text = self.output(0)
        self.assertIn("A/A B/B spreads (200, 250) (100, 9850)", text)
        self.assertIn("block means 1050 -4000", text)

    def test_bad_metadata_and_evidence(self):
        for key, bad in dict(seq="1", route="A", version="drift", test_id="SIM-1", approval="NO",
                             env="other", sha256="b"*64, input_B="0", rsrp_dbm="bad", clock="UTC",
                             result="ERROR", reason="lost", body_B="999999", http="409", account="UNKNOWN",
                             uploaded_B="1", contiguous_B="1", pending="1", tls1_ms="50", body1_ms="200",
                             reply_ms="500", confirm_ms="4000", end_ms="NA").items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                old = self.rows[2][key]
                self.rows[2][key] = bad
                try:
                    self.read()
                finally:
                    self.rows[2][key] = old

    def test_mixed_sources_and_missing_approval(self):
        self.rows[1].update(source="LIVE", approval="YES")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.read()
        self.rows[0]["source"] = "LIVE"
        with self.assertRaisesRegex(ValueError, "approval"):
            self.read()

    def test_missing_fields(self):
        for k in review.FIELDS:
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.read([name for name in review.FIELDS if name != k])
        self.rows[3]["test_id"] = ""
        with self.assertRaises(ValueError):
            self.read()
        with self.assertRaises(ValueError):
            review.review(io.StringIO(""))

    def test_lost_cannot_claim_receipt(self):
        self.rows[1].update(result="LOST", reason="TIMEOUT")
        with self.assertRaisesRegex(ValueError, "lost PUT response"):
            self.read()


if __name__ == "__main__":
    unittest.main()
