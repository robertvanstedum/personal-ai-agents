"""Run with the proposed modules on PYTHONPATH. Synthetic inputs only."""
import json
import unittest
import accounting
import safeguards
import restart_report

class ReturnCases(unittest.TestCase):
    def test_keep_both_instances(self):
        rows = json.loads((accounting.G1 / "source-v1.json").read_text())
        report = accounting.join_asks(rows + [dict(r, instance="i2") for r in rows])
        self.assertEqual(report["asks"], 4)
        self.assertEqual(report["tokens"], 3684)
        self.assertEqual(report["spend_micros"], 6400)
        self.assertEqual({r["instance"] for r in report["rows"]}, {"i1", "i2"})

    def test_distinct_attempt_charges(self):
        events = [dict(instance="i1", work="w", ask="a", event=str(i), kind="usage",
                       attempt="t"+str(i), source_at="2026-12-17T17:10:00Z", spend_micros=v)
                  for i, v in enumerate([3200, 400])]
        report = restart_report.restart_report(events + [events[0].copy()], [], "2026-12-17T17:11:00Z", 30)
        self.assertEqual(report["instances"]["i1"]["asks"][0]["usage_micros"], 3600)

    def test_conflicting_ask(self):
        rows = [dict(instance="i1", event="e", ask=k, spend_micros=100) for k in ["one","two"]]
        with self.assertRaises(ValueError):
            safeguards.render(rows)

    def test_invalid_timestamp_does_not_escape(self):
        sentinel = "SYNTHETIC-PRIVATE-9182"
        result = safeguards.conflict_error([dict(event="e", source_at=sentinel)])
        self.assertTrue(result["message"])
        self.assertFalse(sentinel in json.dumps(result), "Raw timestamp escaped in the error output")
