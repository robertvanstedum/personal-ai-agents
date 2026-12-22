import unittest

import restart_report


def event(**overrides):
    base = {
        "instance": "i1", "event": "e1", "kind": "committed", "work": "w1", "ask": "a1",
        "source_at": "2026-12-17T17:00:00Z", "attempt": None, "spend_micros": None, "resolved": False,
    }
    base.update(overrides)
    return base


class RestartCases(unittest.TestCase):
    def test_instances_retries_and_a_receipt_do_not_finish_or_double_charge(self):
        rows = [
            event(event="e-reply", kind="reply", source_at="2026-12-17T17:30:00Z"),
            event(event="e-commit", source_at="2026-12-17T17:20:00Z"),
            event(event="e-try", kind="attempt", attempt="t1", source_at="2026-12-17T17:21:00Z", resolved=False),
            event(event="e-retry", kind="attempt", attempt="t2", source_at="2026-12-17T17:22:00Z", resolved=True),
            event(event="e-use", kind="usage", spend_micros=3200, source_at="2026-12-17T17:31:00Z"),
            event(event="e-receipt", kind="receipt", source_at="2026-12-17T17:32:00Z"),
            event(instance="i2", event="e-commit", ask="a1", source_at="2026-12-17T17:25:00Z"),
        ]
        beats = [
            {"observed_at": "2026-12-17T17:10:00Z", "state": "up"},
            {"observed_at": "2026-12-17T17:28:00Z", "state": "recovered"},
        ]
        view = restart_report.restart_report(rows, beats, "2026-12-17T18:00:00Z", 120)
        first = {item["ask"]: item for item in view["instances"]["i1"]["asks"]}
        second = view["instances"]["i2"]["asks"][0]
        self.assertTrue(first["a1"]["finished"])
        self.assertEqual(first["a1"]["usage_micros"], 3200)
        self.assertEqual(first["a1"]["unresolved"], ["t1"])
        self.assertFalse(second["finished"])
        self.assertIsNone(second["usage_micros"])
        self.assertEqual(view["last_heartbeat"], "2026-12-17T17:28:00Z")
        self.assertEqual(view["recovery_at"], "2026-12-17T17:28:00Z")
        self.assertEqual(view["stale_interval_s"], 1920)
        self.assertTrue(view["stale"])
        self.assertIsNone(view["instances"]["i1"]["queue_age_s"])
        self.assertEqual(view["instances"]["i2"]["queue_age_s"], 2100)
        self.assertFalse(view["rewrites_source"])

    def test_out_of_order_replay_with_a_different_price_is_rejected(self):
        rows = [
            event(event="e-use", kind="usage", spend_micros=3200, source_at="2026-12-17T17:40:00Z"),
            event(event="e-use", kind="usage", spend_micros=6400, source_at="2026-12-17T17:10:00Z"),
        ]
        with self.assertRaises(ValueError):
            restart_report.restart_report(rows, [], "2026-12-17T18:00:00Z", 120)


if __name__ == "__main__":
    unittest.main()
