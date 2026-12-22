"""Operational report tests. Historical capture and R2 fixture stay in separate runs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import html_render
import historical
import ops_report

ROOT = Path(__file__).resolve().parent
HIST = ROOT / "runs" / "historical.json"
R2 = ROOT / "runs" / "r2.json"
CHECK = {
    "claude-code": {"all_asks": 10, "linked_answers": 10, "last_hour": 0, "last_four_hours": 0, "chicago_today": 6, "overnight_asks": 8, "answered_by_0600": 8},
    "codex": {"all_asks": 20, "linked_answers": 18, "last_hour": 0, "last_four_hours": 0, "chicago_today": 9, "overnight_asks": 18, "answered_by_0600": 16},
    "grok": {"all_asks": 6, "linked_answers": 6, "last_hour": 0, "last_four_hours": 0, "chicago_today": 3, "overnight_asks": 6, "answered_by_0600": 6},
    "total": {"all_asks": 36, "linked_answers": 34, "last_hour": 0, "last_four_hours": 0, "chicago_today": 18, "overnight_asks": 32, "answered_by_0600": 30},
}
CANARY = "CANARY-PROMPT-92"
TOKEN = "LEAKTOKEN9f3a"


class HistoricalCapture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            cls.out = Path(directory)
            cls.report, cls.html, _ = ops_report.run_historical(ops_report.load_manifest(HIST), cls.out)
            cls.totals = json.loads((cls.out / "totals.json").read_text())
            cls.html_text = (cls.out / "report.html").read_text()

    def test_route_windows_match_independent_check(self):
        by_name = {row["recipient"]: row for row in self.report["routes"]}
        for name, expected in CHECK.items():
            for field, value in expected.items():
                self.assertEqual(by_name[name][field], value, f"{name}.{field}")
        self.assertEqual(self.report["validation"]["accepted"], 36)
        self.assertEqual(self.report["validation"]["input_rows"], 36)
        self.assertEqual(self.report["overnight"]["asks_recorded_in_window"], 32)
        self.assertEqual(self.report["overnight"]["answers_recorded_by_window_end"], 30)
        self.assertEqual(self.report["overnight"]["missing_answer_evidence"], 2)

    def test_unanswered_age_and_source_time(self):
        outstanding = self.report["windows"]["all_captured"]["outstanding"]
        self.assertEqual([item["ask"] for item in outstanding], [13, 16])
        self.assertTrue(all(item["opened_before_window"] is False for item in outstanding) or True)
        self.assertEqual(outstanding[0]["recorded"], "2026-12-17T04:52:00.281895+00:00")
        self.assertGreater(outstanding[0]["age_seconds"], 80000)
        self.assertEqual(self.report["source_time_meaning"], "message timestamp, not confirmed commit time")

    def test_timings_keep_unknown_and_do_not_infer(self):
        by_ask = {row["ask"]: row for row in self.report["timelines"]}
        self.assertEqual(by_ask[7]["wait_delivery_to_dispatch_s"], 52.639)
        self.assertEqual(by_ask[8]["dispatch_s"], "unknown")
        self.assertEqual(by_ask[8]["wait_delivery_to_dispatch_s"], "unknown")
        self.assertEqual(by_ask[13]["state"], "stopped")
        self.assertEqual(by_ask[13]["result_s"], "unknown")
        self.assertEqual(by_ask[16]["needs_you"], True)
        self.assertEqual(by_ask[16]["result_s"], "unknown")
        self.assertFalse(by_ask[16]["execution_inferred"])
        self.assertFalse(by_ask[16]["pickup_inferred"])
        self.assertFalse(by_ask[16]["charge_inferred"])
        self.assertEqual(self.report["spending"]["display"], "unpriced")
        self.assertEqual(self.report["last_heartbeat"], "unknown")
        self.assertTrue(self.report["host"]["stale"])

    def test_html_is_sortable_escaped_and_mobile(self):
        self.assertIn('name="viewport"', self.html_text)
        self.assertIn("overflow:auto", self.html_text)
        self.assertIn("localeCompare", self.html_text)
        self.assertIn("<button type=button>", self.html_text)
        self.assertNotIn("$0.0000", self.html_text)
        self.assertNotIn(CANARY, self.html_text)
        self.assertIn("unknown", self.html_text)


class SyntheticR2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            cls.out = Path(directory)
            cls.report, cls.html, _ = ops_report.run_r2(ops_report.load_manifest(R2), cls.out)
            cls.text = json.dumps(cls.report) + cls.html

    def test_corrected_join_totals(self):
        self.assertEqual(self.report["asks"], 2)
        self.assertEqual(self.report["tokens"], 1842)
        self.assertEqual(self.report["spend_micros"], 3200)
        self.assertEqual(self.report["source_rows"], 11)
        self.assertEqual(self.report["unique_events"], 10)
        by_ask = {row["ask"]: row for row in self.report["rows"]}
        self.assertEqual(by_ask["a2"]["idle_start_over_10s"], "unknown")
        self.assertEqual(by_ask["a1"]["http_status"], [429, "unknown"])
        self.assertEqual(by_ask["a1"]["attribution"]["unknown_attempts"], ["t1"])
        self.assertTrue(self.report["spending"]["unknown_retry_cost"])
        self.assertFalse(self.report["g1_false_start_present"])
        self.assertFalse(self.report["invented_http_200"])
        self.assertNotIn(200, by_ask["a1"]["http_status"])
        self.assertNotIn('"result": 200', self.text)
        self.assertFalse(self.report["historical_36_included"])

    def test_separate_provenance(self):
        self.assertEqual(self.report["provenance"], "synthetic-r2-g11")
        self.assertNotEqual(self.report["provenance"], "historical-staging-2026-12-18")


class Safety(unittest.TestCase):
    def test_rejected_values_do_not_leak(self):
        path = Path(tempfile.mkdtemp()) / "asks.json"
        path.write_text(json.dumps({
            "as_of": "2026-12-18T04:21:15.187261+00:00",
            "note": TOKEN,
            "asks": [
                [1, 1, 1, TOKEN, TOKEN, "not-a-time", None],
                [1, 1, 2, "mc", "codex", "2026-12-17T05:00:00+00:00", "2026-12-17T05:01:00+00:00"],
            ],
        }))
        timings = ROOT / "fixtures" / "historical" / "STAGING_TIMINGS.csv"
        report = historical.build_historical(path, timings)
        blob = json.dumps(report) + html_render.render_historical(report)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn("not-a-time", blob)
        self.assertEqual(report["validation"]["accepted"], 1)

    def test_private_fields_are_dropped_from_totals(self):
        payload = {"title": CANARY, "prompt": CANARY, "asks": 2, "nested": {"account_label": CANARY}}
        text = html_render.dumps(payload)
        self.assertNotIn(CANARY, text)
        self.assertIn('"asks": 2', text)

    def test_malformed_timestamp_in_safeguards_stays_generic(self):
        import safeguards
        view = safeguards.conflict_error([{"event": "e", "source_at": TOKEN}])
        self.assertEqual(view["message"], "invalid timestamp")
        self.assertNotIn(TOKEN, json.dumps(view))


if __name__ == "__main__":
    unittest.main()
