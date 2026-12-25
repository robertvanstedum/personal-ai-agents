"""Adapter and reconciliation tests. Artificial unresolved rows only."""

from __future__ import annotations

import json
import unittest

import attempt_adapter
import recon


def attempt(**overrides):
    row = {
        "attempt": "t1",
        "delivery_id": "d1",
        "lead": "mc",
        "channel": "text",
        "alias": "minimoi-cos-agent-xai-fast",
        "requested_model": "xai/grok-4.7",
        "served_model": None,
        "billing": "unknown",
        "outcome": "ok",
        "reserved_micros": None,
        "confirmed_micros": None,
    }
    row.update(overrides)
    return row


class AdapterCases(unittest.TestCase):
    def test_requested_and_served_stay_apart_including_voice(self):
        view = attempt_adapter.adapt([
            attempt(served_model=None),
            attempt(
                attempt="t2", delivery_id="d2", lead="cos", channel="voice",
                alias="minimoi-voice-summary", requested_model="xai/grok-4.3",
                served_model="xai/grok-4.3", billing="api", confirmed_micros=900, outcome="ok",
            ),
            attempt(
                attempt="t3", delivery_id="d3", lead="mc", channel="text",
                requested_model="openai/gpt-6-astra", served_model="xai/grok-4.7",
                billing="api", confirmed_micros=400, outcome="late",
            ),
        ])
        by_id = {row["delivery_id"]: row for row in view["rows"]}
        self.assertIsNone(by_id["d1"]["served_model"])
        self.assertEqual(by_id["d1"]["served_status"], "unknown")
        self.assertFalse(by_id["d1"]["served_inferred_from_alias"])
        self.assertEqual(by_id["d1"]["requested_model"], "xai/grok-4.7")
        self.assertNotEqual(by_id["d1"]["served_model"], by_id["d1"]["alias"])
        self.assertEqual(by_id["d2"]["channel"], "voice")
        self.assertEqual(by_id["d2"]["served_status"], "matches_requested")
        self.assertEqual(by_id["d3"]["served_status"], "differs")
        self.assertEqual(view["by_lead_channel"]["cos"]["voice"], 1)
        self.assertEqual(view["known_micros"]["api"], 1300)
        self.assertEqual(view["late_attempts"], ["t3"])
        self.assertIn("t1", view["unknown_spend_attempts"])
        self.assertFalse(view["enforces_caps"])
        self.assertTrue(view["missing_evidence"])

    def test_plan_api_reservation_and_failed_attempt(self):
        view = attempt_adapter.adapt([
            attempt(billing="plan", confirmed_micros=100, outcome="ok"),
            attempt(attempt="t2", delivery_id="d2", billing="api", confirmed_micros=50, outcome="failed"),
            attempt(
                attempt="t3", delivery_id="d3", billing="reservation",
                reserved_micros=5000, confirmed_micros=None, outcome="reserved",
            ),
            attempt(attempt="t4", delivery_id="d4", billing="settled", confirmed_micros=75, outcome="ok"),
            attempt(attempt="t2", delivery_id="d2", billing="api", confirmed_micros=50, outcome="failed"),
        ])
        self.assertEqual(view["known_micros"]["plan"], 100)
        self.assertEqual(view["known_micros"]["api"], 50)
        self.assertEqual(view["known_micros"]["settled"], 75)
        self.assertEqual(view["reserved_micros"], 5000)
        self.assertEqual(view["failed_attempts"], ["t2"])
        self.assertEqual(view["attempts"], 4)

    def test_alias_does_not_become_served_model(self):
        view = attempt_adapter.adapt([attempt(alias="anthropic/claude-opus-5-5", served_model=None)])
        row = view["rows"][0]
        self.assertIsNone(row["served_model"])
        self.assertNotEqual(row["served_model"], row["alias"])
        self.assertFalse(row["served_inferred_from_alias"])


class ReconCases(unittest.TestCase):
    def test_unresolved_stays_unresolved_with_conflicts_and_restart(self):
        bundle = {
            "attempts": [
                {"attempt": "u1", "outcome": "unresolved"},
                {"attempt": "u2", "outcome": "ok"},
            ],
            "settlements": [
                {"settlement_id": "s1", "delivery_id": "d1", "attempt": "t2", "spend_micros": 3200, "monitor": "down"},
                {"settlement_id": "s1", "delivery_id": "d9", "attempt": "t2", "spend_micros": 3200, "monitor": "down"},
            ],
            "receipts": [
                {"instance": "i1", "event": "e", "ask": "one", "spend_micros": 100},
                {"instance": "i1", "event": "e", "ask": "two", "spend_micros": 100},
            ],
            "restart_events": [
                {
                    "instance": "i1", "event": "e1", "kind": "committed", "work": "w", "ask": "a",
                    "source_at": "2026-12-17T17:00:00Z", "attempt": None, "spend_micros": None, "resolved": False,
                }
            ],
            "heartbeats": [],
            "as_of": "2026-12-17T18:00:00Z",
            "missing_sources": ["provider usage", "served_model"],
        }
        view = recon.reconcile(bundle)
        self.assertEqual(view["unresolved_count"], 1)
        self.assertEqual(view["unresolved"][0]["status"], "unresolved")
        self.assertFalse(view["unresolved"][0]["replayed"])
        self.assertFalse(view["unresolved"][0]["usage_inferred"])
        self.assertEqual(view["settlements"]["known_micros"], 3200)
        self.assertEqual(view["settlements"]["source_settlements"], 1)
        self.assertEqual(view["receipt_conflicts"], ["conflicting event id"])
        self.assertEqual(view["restart"]["last_heartbeat"], None)
        self.assertEqual(view["restart"]["queue_age_s"], 3600)
        self.assertFalse(view["enforces_caps"])
        self.assertFalse(view["inferred_usage"])
        self.assertIn("served_model", view["missing_sources"])

    def test_missing_cost_is_not_zero(self):
        view = recon.reconcile({
            "settlements": [
                {"settlement_id": "s-blank", "delivery_id": "d3", "attempt": "t9", "spend_micros": None, "monitor": "up"},
            ],
            "attempts": [],
            "receipts": [],
            "restart_events": [],
            "missing_sources": ["usage"],
        })
        self.assertEqual(view["settlements"]["display"], "unpriced")
        self.assertIsNone(view["settlements"]["known_micros"])
        self.assertNotIn("0.0000", json.dumps(view))


if __name__ == "__main__":
    unittest.main()
