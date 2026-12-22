import json
import unittest

import safeguards


class SafeguardCases(unittest.TestCase):
    def test_canaries_do_not_leak_and_skew_is_not_invented(self):
        rows = [{
            "event": "e1",
            "title": "CANARY-TITLE-91",
            "prompt": "CANARY-PROMPT-92",
            "account_label": "CANARY-ACCT-93",
            "nested": {"note": "CANARY-NEST-94"},
            "source_at": None,
            "observed_at": "2026-12-17T17:00:05Z",
        }, {
            "event": "e2",
            "source_at": "2026-12-17T17:00:00Z",
            "observed_at": "2026-12-17T17:00:04Z",
        }]
        view = safeguards.render(rows)
        self.assertEqual(view["leaked"], [])
        self.assertNotIn("CANARY", str(view["table"]))
        self.assertNotIn("CANARY", str(view["export"]))
        self.assertEqual(view["table"][0]["source_at"], "unknown")
        self.assertEqual(view["table"][0]["skew_s"], "unknown")
        self.assertEqual(view["table"][1]["skew_s"], 4.0)

    def test_conflicting_event_id_is_explicit_and_redacted(self):
        rows = [
            {"event": "e9", "spend_micros": 1, "prompt": "CANARY-PROMPT-92", "source_at": "2026-12-17T17:00:00Z", "observed_at": "2026-12-17T17:00:00Z"},
            {"event": "e9", "spend_micros": 2, "title": "CANARY-TITLE-91", "source_at": "2026-12-17T17:00:00Z", "observed_at": "2026-12-17T17:00:00Z"},
        ]
        view = safeguards.conflict_error(rows)
        self.assertEqual(view["message"], "conflicting event id")
        self.assertEqual(view["leaked"], [])
        same_price = [
            {"instance": "i1", "event": "e", "ask": "one", "spend_micros": 100},
            {"instance": "i1", "event": "e", "ask": "two", "spend_micros": 100},
        ]
        with self.assertRaises(ValueError):
            safeguards.render(same_price)
        separate = safeguards.render([
            same_price[0],
            {"instance": "i2", "event": "e", "ask": "two", "spend_micros": 100},
        ])
        self.assertEqual(len(separate["table"]), 2)
        self.assertEqual(separate["leaked"], [])

    def test_invalid_timestamp_stays_out_of_the_error(self):
        sentinel = "SYNTHETIC-PRIVATE-9182"
        view = safeguards.conflict_error([{"event": "e", "source_at": sentinel, "title": sentinel}])
        self.assertEqual(view["message"], "invalid timestamp")
        self.assertNotIn(sentinel, json.dumps(view))
        self.assertEqual(view["leaked"], [])


if __name__ == "__main__":
    unittest.main()
