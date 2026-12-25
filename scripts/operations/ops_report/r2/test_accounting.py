import json
import unittest
from pathlib import Path

import accounting

SOURCE = accounting.G1 / "source-v1.json"


class AccountingCases(unittest.TestCase):
    def test_duplicate_settlement_counts_once_across_delivery_ids(self):
        first = {"settlement_id": "s400", "delivery_id": "d1", "attempt": "t2", "spend_micros": 400, "monitor": "down"}
        second = dict(first, delivery_id="d2")
        view = accounting.settle_late([first, second])
        self.assertEqual(view["source_settlements"], 1)
        self.assertEqual(view["observer_settlements"], 0)
        self.assertEqual(view["known_micros"], 400)
        self.assertEqual(view["display"], "400 micros")
        self.assertNotIn("0.0000", view["display"])

    def test_unpriced_is_incomplete_and_zero_stays_zero(self):
        blank = accounting.settle_late([
            {"settlement_id": "s-blank", "delivery_id": "d3", "attempt": "t9", "spend_micros": None, "monitor": "up"},
        ])
        zero = accounting.settle_late([
            {"settlement_id": "s-zero", "delivery_id": "d4", "attempt": "t8", "spend_micros": 0, "monitor": "up"},
        ])
        self.assertEqual(blank["coverage"], "incomplete")
        self.assertIsNone(blank["known_micros"])
        self.assertEqual(blank["display"], "unpriced")
        self.assertNotIn("$0", blank["display"])
        self.assertNotIn("0.0000", blank["display"])
        self.assertEqual(zero["coverage"], "complete")
        self.assertEqual(zero["known_micros"], 0)
        self.assertEqual(zero["display"], "0 micros")
        self.assertTrue(zero["zero_is_priced"])

    def test_stop_shows_disposition_and_does_not_invent_or_drop_a_bill(self):
        priced = {"attempt": "t2", "spend_micros": 3200}
        receipt = accounting.after_stop(priced, {"attempt": "t3", "disposition": "receipt_only", "spend_micros": None})
        real = accounting.after_stop(priced, {"attempt": "t4", "disposition": "executed", "spend_micros": 400})
        self.assertEqual(receipt["disposition"], "receipt_only")
        self.assertFalse(receipt["executed"])
        self.assertEqual(receipt["charges"], [{"attempt": "t2", "micros": 3200, "source": "priced_turn"}])
        self.assertFalse(receipt["inferred_from_receipt"])
        self.assertEqual(real["charges"], [
            {"attempt": "t2", "micros": 3200, "source": "priced_turn"},
            {"attempt": "t4", "micros": 400, "source": "separate_billable_attempt"},
        ])

    def test_pause_backfills_and_keeps_the_gap(self):
        events = [
            {"instance": "i1", "event": "e-before", "kind": "committed", "observed_at": "2026-12-17T16:50:00Z"},
            {"instance": "i1", "event": "e-during", "kind": "committed", "observed_at": "2026-12-17T17:10:00Z"},
            {"instance": "i1", "event": "e-during-2", "kind": "committed", "observed_at": "2026-12-17T17:20:00Z"},
            {"instance": "i1", "event": "e-after", "kind": "committed", "observed_at": "2026-12-17T17:40:00Z"},
            {"instance": "i1", "event": "e-before", "kind": "committed", "observed_at": "2026-12-17T17:41:00Z"},
        ]
        view = accounting.pause_and_recover(
            events, "2026-12-17T17:00:00Z", "2026-12-17T17:30:00Z", "2026-12-17T18:00:00Z", 120,
        )
        self.assertEqual(view["unknown_since"], "2026-12-17T17:00:00Z")
        self.assertTrue(view["gap_retained"])
        self.assertEqual(view["source_before"], 1)
        self.assertEqual(view["source_during"], 2)
        self.assertEqual(view["source_after"], 2)
        self.assertEqual(view["backfill"], 4)
        self.assertEqual(view["observer_before_resume"], 1)
        self.assertEqual(view["observer_after_resume"], 3)

    def test_join_preserves_fixture_and_corrects_unknowns(self):
        rows = json.loads(SOURCE.read_text())
        view = accounting.join_asks(rows)
        self.assertEqual(view["source_rows"], 11)
        self.assertEqual(view["unique_events"], 10)
        self.assertEqual(view["asks"], 2)
        self.assertEqual(view["tokens"], 1842)
        self.assertEqual(view["spend_micros"], 3200)
        by_ask = {item["ask"]: item for item in view["rows"]}
        self.assertEqual(by_ask["a1"]["attempts"], 2)
        self.assertEqual(by_ask["a1"]["spend_micros"], 3200)
        self.assertEqual(by_ask["a1"]["http_status"], [429, "unknown"])
        self.assertEqual(by_ask["a2"]["idle_start_over_10s"], "unknown")
        self.assertEqual(by_ask["a2"]["coverage"], "missing")
        self.assertFalse(view["historical_36_included"])
        self.assertEqual(by_ask["a1"]["instance"], "i1")
        self.assertEqual(by_ask["a1"]["attribution"]["attempts"], 2)
        self.assertEqual(by_ask["a1"]["attribution"]["unknown_attempts"], ["t1"])
        self.assertEqual(by_ask["a1"]["attribution"]["known_micros"]["text"], 3200)
        self.assertEqual(by_ask["a1"]["attribution"]["settlement_ids"], ["e8"])
        self.assertFalse(by_ask["a1"]["attribution"]["enforces_caps"])
        self.assertIsNone(by_ask["a2"]["attribution"]["known_micros"]["text"])
        self.assertEqual(by_ask["a2"]["attribution"]["settlement_ids"], [])
        import report as g1
        old = g1.build(rows)["instances"]["i1"]
        old_a2 = next(item for item in old["asks"] if item["ask"] == "a2")
        self.assertIs(old_a2["over_target"]["idle_start_over_10s"], False)
        self.assertEqual(old["api"][0]["detail"][1]["result"], 200)

    def test_two_instances_keep_their_own_asks(self):
        rows = json.loads(SOURCE.read_text())
        view = accounting.join_asks(rows + [dict(row, instance="i2") for row in rows])
        self.assertEqual(view["asks"], 4)
        self.assertEqual(view["tokens"], 3684)
        self.assertEqual(view["spend_micros"], 6400)
        self.assertEqual({row["instance"] for row in view["rows"]}, {"i1", "i2"})


if __name__ == "__main__":
    unittest.main()
