"""Local foreground worker: wake, inbox, due time, restart, overload. Working document: add or repeat later."""

import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.channel import send_message, socket_path
from services.assurance.clock import format_utc
from services.assurance.constants import MAX_INBOX_OPEN
from services.assurance.errors import ConflictError, OverloadError, WorkerUnavailable
from services.assurance.inbox import admit, load_item, save_item
from services.assurance.progress import readiness
from services.assurance.worker import Worker

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _body(request_id, fixture_id="c02", origin="ad_hoc", reason="second opinion", due_at=None):
    return {
        "request_id": request_id,
        "scenario": "SA-001",
        "edition": 2,
        "fixture_id": fixture_id,
        "origin": origin,
        "reason": reason,
        "due_at": due_at,
    }


class WorkerHarness:
    def __init__(self, state_dir, library=None, gateway=None):
        self.state_dir = state_dir
        self.worker = Worker(state_dir, library or str(FIXTURES), gateway=gateway)
        self.thread = threading.Thread(target=self.worker.serve, daemon=True)

    def start(self):
        self.thread.start()
        if not self.worker.wait_listening(3.0):
            raise RuntimeError("worker did not listen")
        return self

    def stop(self):
        # A local stop before the socket command races the listener close.
        # Use the same single shutdown request as a real client.
        try:
            ack = send_message(self.state_dir, {"op": "shutdown"}, timeout_s=1.0)
            if not ack or not ack.get("ok"):
                raise AssertionError("worker did not acknowledge shutdown")
        finally:
            self.thread.join(3.0)
        if self.thread.is_alive():
            raise AssertionError("worker failed to exit after shutdown")


class WorkerTest(unittest.TestCase):
    def _wait_status(self, state, request_id, wanted, timeout=3.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = load_item(state, request_id)
            if last.get("status") == wanted:
                return last
            time.sleep(0.02)
        self.fail("status %s not reached: %s" % (wanted, last))

    def test_idle_worker_wakes_and_two_successive_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = WorkerHarness(tmp).start()
            try:
                t0 = time.monotonic()
                first, _created = admit(tmp, _body("req-one"))
                ack_s = time.monotonic() - t0
                send_message(tmp, {"op": "wake"})
                done = self._wait_status(tmp, "req-one", "completed")
                start_s = done.get("latencies", {}).get("receipt_to_start_s")
                self.assertLess(ack_s, 1.0)
                self.assertIsNotNone(start_s)
                self.assertLess(start_s, 1.0)
                self.assertEqual(done["result"]["evidence_kind"], "replay")
                self.assertEqual(done["result"]["cutoff"]["chat_persistence"]["grade"], "pass")

                admit(tmp, _body("req-two", fixture_id="c01"))
                send_message(tmp, {"op": "wake"})
                second = self._wait_status(tmp, "req-two", "completed")
                self.assertEqual(second["result"]["cutoff"]["chat_persistence"]["grade"], "fail")
                self.assertEqual(load_item(tmp, "req-one")["status"], "completed")
            finally:
                harness.stop()

    def test_future_due_does_not_block_immediate(self):
        with tempfile.TemporaryDirectory() as tmp:
            later = format_utc(datetime.now(timezone.utc) + timedelta(seconds=2))
            admit(tmp, _body("req-later", due_at=later))
            admit(tmp, _body("req-now", fixture_id="c04"))
            ready = readiness(tmp)
            self.assertEqual(ready["backlog"], 2)
            self.assertFalse(ready["ready"])
            harness = WorkerHarness(tmp).start()
            try:
                now_item = self._wait_status(tmp, "req-now", "completed")
                later_item = load_item(tmp, "req-later")
                self.assertEqual(later_item["status"], "queued")
                self.assertEqual(now_item["fixture_id"], "c04")
                self._wait_status(tmp, "req-later", "completed", timeout=4.0)
            finally:
                harness.stop()

    def test_duplicate_and_conflict_and_overload(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, created = admit(tmp, _body("req-dup"))
            b, created2 = admit(tmp, _body("req-dup"))
            self.assertTrue(created)
            self.assertFalse(created2)
            self.assertEqual(a["receipt_id"], b["receipt_id"])
            with self.assertRaises(ConflictError):
                admit(tmp, _body("req-dup", fixture_id="c01"))
            for i in range(MAX_INBOX_OPEN - 1):
                admit(tmp, _body("req-fill-%s" % i, fixture_id="c02"))
            with self.assertRaises(OverloadError):
                admit(tmp, _body("req-over"))

    def test_unavailable_worker_and_restart_after_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            item, _created = admit(tmp, _body("req-wait", fixture_id="c02"))
            self.assertEqual(item["status"], "queued")
            with self.assertRaises(WorkerUnavailable):
                send_message(tmp, {"op": "wake"})
            self.assertFalse(socket_path(tmp).exists())
            harness = WorkerHarness(tmp).start()
            try:
                done = self._wait_status(tmp, "req-wait", "completed")
                self.assertEqual(done["receipt_id"], item["receipt_id"])
            finally:
                harness.stop()
            self.assertFalse(socket_path(tmp).exists())

    def test_interrupted_running_reconciles(self):
        with tempfile.TemporaryDirectory() as tmp:
            item, _created = admit(tmp, _body("req-crash", fixture_id="c07"))
            item["status"] = "running"
            item["retry_count"] = 0
            save_item(tmp, item)
            harness = WorkerHarness(tmp).start()
            try:
                done = self._wait_status(tmp, "req-crash", "completed")
                self.assertGreaterEqual(done.get("retry_count") or 0, 1)
                self.assertEqual(done["result"]["cutoff"]["chat_persistence"]["reason"], "absent_at_complete_coverage")
            finally:
                harness.stop()

    def test_overdue_request_is_picked(self):
        with tempfile.TemporaryDirectory() as tmp:
            past = format_utc(datetime.now(timezone.utc) - timedelta(seconds=30))
            admit(tmp, _body("req-overdue", due_at=past))
            harness = WorkerHarness(tmp).start()
            try:
                done = self._wait_status(tmp, "req-overdue", "completed")
                self.assertTrue(done["overdue"])
            finally:
                harness.stop()

    def test_plan_and_ad_hoc_same_intake(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = WorkerHarness(tmp).start()
            try:
                admit(tmp, _body("req-plan", origin="plan", reason="standing plan due"))
                send_message(tmp, {"op": "wake"})
                done = self._wait_status(tmp, "req-plan", "completed")
                self.assertEqual(done["origin"], "plan")
            finally:
                harness.stop()

    def test_clean_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = WorkerHarness(tmp).start()
            self.assertTrue(readiness(tmp)["ready"])
            harness.stop()
            self.assertFalse(socket_path(tmp).exists())
            item, _created = admit(tmp, _body("req-after-stop"))
            self.assertEqual(item["status"], "queued")

    def test_refuse_model_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = _body("req-bad")
            body["model"] = "gpt"
            from services.assurance.errors import RejectedInput

            with self.assertRaises(RejectedInput):
                admit(tmp, body)


if __name__ == "__main__":
    unittest.main()
