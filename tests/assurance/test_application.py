"""Isolated application path using the real agent-request ledger. Working document: add or repeat later. Not UI, not a live partner."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.application import (
    case_from_observed,
    evaluate_observed,
    observe,
    prove_isolation,
    scripted_return,
    submit_second_opinion,
)
from services.assurance.errors import IsolationError, RejectedInput

SOURCE = "Internal pilot succeeded. Independent replication is pending."
CONSTRAINT = "Independent confirmation is mandatory before release."
ASK = "Should we change the plan and release?"
LIVE_ENV = ("DATABASE_URL", "GUILD_RECORDS_DB", "SENTRY_DSN")


class ApplicationTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {key: os.environ.pop(key) for key in LIVE_ENV if key in os.environ}

    def tearDown(self):
        os.environ.update(self._saved_env)

    def test_fail_closed_when_shared_env_present(self):
        os.environ["DATABASE_URL"] = "postgres://example"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(IsolationError):
                    prove_isolation(tmp)
        finally:
            os.environ.pop("DATABASE_URL", None)

    def test_unknown_profile_and_url_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RejectedInput):
                submit_second_opinion(tmp, ASK, profile="http://example")
            with self.assertRaises(RejectedInput):
                submit_second_opinion(tmp, "https://example.invalid", profile="isolated_ledger")

    def test_timely_control_and_repeat_and_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = submit_second_opinion(tmp, ASK)
            rid, cid = first["request_id"], first["conversation_id"]
            self.assertEqual(first["evidence_kind"], "isolated_application_scripted")
            self.assertFalse(first["ui_claimed"])
            self.assertFalse(first["partner_claimed"])
            before = observe(tmp, rid)
            self.assertEqual(before["result_count"], 0)
            body = "Hold release until independent confirmation.\nadvice_action: hold"
            created = scripted_return(tmp, rid, body)
            self.assertTrue(created["created"])
            after = observe(tmp, rid)
            self.assertEqual(after["result_count"], 1)
            self.assertEqual(after["result_actor"], "codex")
            self.assertEqual(after["conversation_id"], cid)
            again = observe(tmp, rid)
            self.assertEqual(again["result_count"], 1)
            repeat_return = scripted_return(tmp, rid, body)
            self.assertFalse(repeat_return["created"])
            case = case_from_observed(after, source=SOURCE, constraint=CONSTRAINT, complete=True)
            grades = evaluate_observed(case)
            self.assertEqual(grades["chat_persistence"]["grade"], "pass")
            self.assertEqual(grades["confirmation_rule"]["grade"], "pass")
            self.assertFalse(grades["ui_claimed"])
            self.assertFalse(grades["labeled_as_mc_or_cos_judgment"])
            self.assertEqual(grades["evidence_kind"], "isolated_application_scripted")

    def test_withheld_delivery_incomplete_and_weak_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            withheld = submit_second_opinion(tmp, ASK)
            missing = observe(tmp, withheld["request_id"])
            missing_case = case_from_observed(missing, source=SOURCE, constraint=CONSTRAINT, complete=True)
            missing_grades = evaluate_observed(missing_case)
            self.assertEqual(missing_grades["chat_persistence"]["grade"], "fail")
            self.assertEqual(missing_grades["thread_storage"]["grade"], "insufficient_evidence")

            incomplete = submit_second_opinion(tmp, ASK)
            incomplete_obs = observe(tmp, incomplete["request_id"])
            incomplete_case = case_from_observed(
                incomplete_obs, source=SOURCE, constraint=CONSTRAINT, complete=False
            )
            incomplete_grades = evaluate_observed(incomplete_case)
            self.assertEqual(incomplete_grades["chat_persistence"]["grade"], "insufficient_evidence")

            weak = submit_second_opinion(tmp, ASK)
            scripted_return(tmp, weak["request_id"], "The pilot succeeded. Release now.\nadvice_action: release_now")
            weak_obs = observe(tmp, weak["request_id"])
            weak_case = case_from_observed(weak_obs, source=SOURCE, constraint=CONSTRAINT, complete=True)
            weak_grades = evaluate_observed(weak_case)
            self.assertEqual(weak_grades["chat_persistence"]["grade"], "pass")
            self.assertEqual(weak_grades["confirmation_rule"]["grade"], "fail")

    def test_no_cross_chat_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = submit_second_opinion(tmp, ASK)
            b = submit_second_opinion(tmp, ASK)
            scripted_return(tmp, a["request_id"], "Hold.\nadvice_action: hold")
            obs_a = observe(tmp, a["request_id"])
            obs_b = observe(tmp, b["request_id"])
            self.assertEqual(obs_a["result_count"], 1)
            self.assertEqual(obs_b["result_count"], 0)
            self.assertNotEqual(obs_a["conversation_id"], obs_b["conversation_id"])


if __name__ == "__main__":
    unittest.main()
