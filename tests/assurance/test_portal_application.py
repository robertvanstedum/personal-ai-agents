"""Isolated MiniMoi portal journey. Working document: add or repeat later.

Requires Flask and the portal modules. The stdlib checker suite stays
runnable without them. A scripted answer proves application handling only.
No rendered UI, no live MC or CoS model, no Chrome.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.application import run_cross_chat_control, run_portal_journey
from services.assurance.app_inbox import admit as admit_app
from services.assurance.app_inbox import load_item
from services.assurance.errors import IsolationError
from tests.assurance.portal_host import portal_available
from services.assurance.worker import Worker

ASK = "Ask Codex for a second opinion: should we change the plan and release?"
LIVE_ENV = ("DATABASE_URL", "GUILD_RECORDS_DB", "SENTRY_DSN")
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@unittest.skipUnless(portal_available(), "portal host needs Flask and MiniMoi portal modules")
class PortalApplicationTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {key: os.environ.pop(key) for key in LIVE_ENV if key in os.environ}

    def tearDown(self):
        os.environ.update(self._saved_env)

    def test_fail_closed_when_shared_env_present(self):
        os.environ["DATABASE_URL"] = "postgres://example"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(IsolationError):
                    run_portal_journey(tmp, ASK)
        finally:
            os.environ.pop("DATABASE_URL", None)

    def test_control_hold_survives_close_return_sync_and_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run_portal_journey(tmp, ASK, variant="control")
            self.assertEqual(out["evidence_kind"], "isolated_application_scripted")
            self.assertFalse(out["ui_claimed"])
            self.assertFalse(out["partner_claimed"])
            self.assertFalse(out["labeled_as_mc_or_cos_judgment"])
            self.assertEqual(out["submitted"]["action"], ASK)
            self.assertEqual(out["submitted"]["to"], "codex")
            self.assertTrue(out["submitted"]["session_closed"])
            self.assertEqual(out["before_return"]["result_count"], 0)
            self.assertEqual(out["after_return"]["result_count"], 1)
            self.assertEqual(out["after_return"]["result_actor"], "codex")
            self.assertTrue(out["returned"]["created"])
            self.assertFalse(out["returned"]["repeat_created"])
            self.assertEqual(out["before_sync_report_rows"], 0)
            self.assertEqual(out["sync"]["status_code"], 200)
            self.assertEqual(out["sync"]["report_notes"], 1)
            self.assertEqual(out["sync"]["repeat_report_notes"], 1)
            self.assertEqual(out["sync"]["note_count"], out["sync"]["repeat_note_count"])
            self.assertEqual(out["grades"]["chat_persistence"]["grade"], "pass")
            self.assertEqual(out["grades"]["confirmation_rule"]["grade"], "pass")
            self.assertEqual(out["grades"]["serving"]["grade"], "insufficient_evidence")
            self.assertEqual(out["grades"]["display"]["grade"], "insufficient_evidence")
            self.assertIn("rendered_ui", out["untested"])

    def test_withheld_incomplete_and_weak_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            withheld = run_portal_journey(Path(tmp) / "withheld", ASK, variant="withheld")
            self.assertEqual(withheld["after_return"]["result_count"], 0)
            self.assertEqual(withheld["sync"]["report_notes"], 0)
            self.assertEqual(withheld["grades"]["chat_persistence"]["grade"], "fail")

            incomplete = run_portal_journey(Path(tmp) / "incomplete", ASK, variant="incomplete")
            self.assertEqual(incomplete["after_return"]["result_count"], 1)
            self.assertIsNone(incomplete["sync"]["status_code"])
            self.assertEqual(incomplete["grades"]["chat_persistence"]["grade"], "insufficient_evidence")

            weak = run_portal_journey(Path(tmp) / "weak", ASK, variant="weak")
            self.assertEqual(weak["sync"]["report_notes"], 1)
            self.assertEqual(weak["grades"]["chat_persistence"]["grade"], "pass")
            self.assertEqual(weak["grades"]["confirmation_rule"]["grade"], "fail")

    def test_no_cross_chat_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run_cross_chat_control(tmp, ASK)
            self.assertFalse(out["same_conversation"])
            self.assertEqual(out["first_result_count"], 1)
            self.assertEqual(out["second_result_count"], 0)

    def test_idle_worker_runs_ad_hoc_portal_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = Worker(tmp, str(FIXTURES), applications=True)
            thread = threading.Thread(target=worker.serve, daemon=True)
            thread.start()
            try:
                self.assertTrue(worker.wait_listening(3.0))
                item, created = admit_app(
                    tmp,
                    {
                        "request_id": "app-now",
                        "profile": "isolated_portal",
                        "text": ASK,
                        "origin": "ad_hoc",
                        "reason": "MC, check the second opinion now",
                        "variant": "control",
                    },
                )
                self.assertTrue(created)
                from services.assurance.channel import send_message

                send_message(tmp, {"op": "wake"})
                deadline = time.monotonic() + 20.0
                last = None
                while time.monotonic() < deadline:
                    last = load_item(tmp, "app-now")
                    if last.get("status") in ("completed", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(last.get("status"), "completed", last)
                self.assertEqual(last["result"]["grades"]["chat_persistence"]["grade"], "pass")
                self.assertEqual(last["origin"], "ad_hoc")

                planned, planned_created = admit_app(
                    tmp,
                    {
                        "request_id": "app-plan",
                        "profile": "isolated_portal",
                        "text": ASK,
                        "origin": "plan",
                        "reason": "standing plan due",
                        "variant": "control",
                    },
                )
                self.assertTrue(planned_created)
                send_message(tmp, {"op": "wake"})
                deadline = time.monotonic() + 20.0
                planned_last = None
                while time.monotonic() < deadline:
                    planned_last = load_item(tmp, "app-plan")
                    if planned_last.get("status") in ("completed", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(planned_last.get("status"), "completed", planned_last)
                self.assertEqual(planned_last["origin"], "plan")
                self.assertEqual(planned_last["result"]["grades"]["chat_persistence"]["grade"], "pass")
            finally:
                from services.assurance.channel import send_message
                from services.assurance.errors import WorkerUnavailable

                try:
                    send_message(tmp, {"op": "shutdown"}, timeout_s=2.0)
                except WorkerUnavailable:
                    worker.request_stop()
                thread.join(5.0)


class Packaging(unittest.TestCase):
    def test_worker_without_checkout_refuses_scripted_portal(self):
        from unittest.mock import patch
        from services.assurance.application import _disposable_portal, IsolationError
        with patch.object(Path, 'is_file', return_value=False), self.assertRaises(IsolationError):
            _disposable_portal(None)

    def test_worker_without_checkout_refuses_scripted_ledger(self):
        from unittest.mock import patch
        from services.assurance.application import submit_second_opinion, IsolationError
        with patch.object(Path, 'is_file', return_value=False), self.assertRaises(IsolationError):
            submit_second_opinion(None, 'fixture')


if __name__ == "__main__":
    unittest.main()
