"""SA-001 ad hoc and plan intake on the staging host sockets."""
import json
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core import assurance_commands as commands
from services.assurance.channel import send_message
from services.assurance.host import serve
from services.assurance.worker import Worker

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _send(path, message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(path))
        client.sendall(json.dumps(message).encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.readline())


class ParseSa001(unittest.TestCase):
    def test_owner_phrases_admit_only_pinned_replay(self):
        self.assertEqual(
            commands.parse("Check the second opinion now"),
            ("sa001_submit", {"fixture_id": "c02", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("MC, check the second opinion now"),
            ("sa001_submit", {"fixture_id": "c02", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-001"),
            ("sa001_submit", {"fixture_id": "c02", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-001 c04"),
            ("sa001_submit", {"fixture_id": "c04", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-001 plan"),
            ("sa001_submit", {"fixture_id": "c02", "origin": "plan", "due_at": None}),
        )
        due = "2026-12-31T04:10:00Z"
        self.assertEqual(
            commands.parse(f"Run SA-001 plan due {due}"),
            ("sa001_submit", {"fixture_id": "c02", "origin": "plan", "due_at": due}),
        )
        self.assertEqual(commands.parse("SA-001 result " + "a" * 32), ("sa001_result", "a" * 32))
        for value in (
            "Do not run SA-001",
            "Run SA-001 c09",
            "Run SA-001 due 2026-12-31T04:10:00Z",
            "Run SA-001 --fixture /tmp/x",
            "Run SA-001\nagain",
            "Check the second opinion in production",
        ):
            self.assertIsNone(commands.parse(value), value)

    def test_sa39_parse_is_unchanged(self):
        self.assertEqual(commands.parse("Run SA39-D1"), ("sa_submit", None))


class HostSa001(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.state = Path(self.tmp.name)
        self.path = self.state / "owner.sock"
        worker = Worker(self.state, FIXTURES)
        self.ready = threading.Event()
        self.thread = threading.Thread(target=serve, args=(worker, {"MC": self.path}, self.ready), daemon=True)
        self.thread.start()
        self.assertTrue(self.ready.wait(5))

    def tearDown(self):
        try:
            send_message(self.state, {"op": "shutdown"})
        except Exception:
            pass
        self.thread.join(5)
        self.tmp.cleanup()

    def _wait(self, rid, wanted="completed", timeout=5):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = _send(self.path, {"op": "sa001_status", "request_id": rid})
            if last.get("status") == wanted:
                return last
            time.sleep(0.05)
        self.fail(last)

    def test_ad_hoc_replay_completes_and_labels_replay(self):
        rid = "b" * 32
        admitted = _send(self.path, {
            "op": "sa001_submit", "request_id": rid, "fixture_id": "c02",
            "origin": "ad_hoc", "due_at": None, "partner": "MC",
        })
        self.assertTrue(admitted["ok"], admitted)
        self._wait(rid)
        result = _send(self.path, {"op": "sa001_result", "request_id": rid})
        self.assertEqual(result["status"], "completed")
        self.assertIn("evidence_kind=replay", result["summary"])
        self.assertIn("chat_persistence=pass", result["summary"])
        self.assertIn("not live MC or CoS judgment", result["summary"])

    def test_plan_due_waits_then_runs_without_a_schedule(self):
        rid = "c" * 32
        due = (datetime.now(timezone.utc) + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        admitted = _send(self.path, {
            "op": "sa001_submit", "request_id": rid, "fixture_id": "c02",
            "origin": "plan", "due_at": due, "partner": "MC",
        })
        self.assertEqual(admitted["status"], "queued")
        time.sleep(0.3)
        queued = _send(self.path, {"op": "sa001_status", "request_id": rid})
        self.assertEqual(queued["status"], "queued")
        self._wait(rid, timeout=6)
        result = _send(self.path, {"op": "sa001_result", "request_id": rid})
        self.assertIn("origin=plan", result["summary"])
        self.assertIn(f"due_at={due}", result["summary"])

    def test_partner_command_returns_a_receipt(self):
        env = {
            "MINIMOI_ENV": "staging", "MINIMOI_ROLE": "standby", "BASE_URL": "https://dev.minimoi.ai",
            "MINIMOI_ASSURANCE": "1", "MINIMOI_ASSURANCE_OWNER": "robert",
            "MINIMOI_ASSURANCE_SOCKET": str(self.path),
        }
        with patch.dict("os.environ", env):
            receipt = commands.command("MC", "robert", "c-test", "n1", "Check the second opinion now")
        self.assertIn("SA-001", receipt)
        self.assertIn("result", receipt)
        rid = receipt.strip().split()[-1]
        self._wait(rid)
        with patch.dict("os.environ", env):
            result = commands.command("MC", "robert", "c-test", "n2", f"SA-001 result {rid}")
        self.assertIn("completed", result)
        self.assertIn("evidence_kind=replay", result)
