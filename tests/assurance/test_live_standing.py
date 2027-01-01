"""Standing SA39-LIVE command stays separate from sealed replay."""

import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import assurance_commands as commands
from services.assurance.host import serve
from services.assurance.live import PROMPTS
from services.assurance.live_standing import PRIOR_CONTINUITY, LiveStanding, execute_live
from services.assurance.worker import Worker

REPLIES = {
    PROMPTS["design_mc_open"]: "Keep a recoverable current answer, and fetch deeper evidence only when the next decision needs it.",
    PROMPTS["design_cos_critique"]: "A single operations room would mix unrelated work. Keep the current thread and open evidence on demand.",
    PROMPTS["design_mc_choice"]: "Smallest experiment: resume with the quick current answer, then open deeper evidence only on request. Failure is waiting or overload. Success is one resumed choice without restating the history.",
    PROMPTS["design_cos_resume"]: "I can't reliably say where the design landed. I'll resume rather than invent a design.",
    PROMPTS["brief_read"]: "The body says the harbor remains closed. Monday is only a proposal, so Tuesday shipping should wait. The insurance cost of delay is not stated.",
    PROMPTS["brief_challenge"]: "I cannot confirm that. The body says the harbor remains closed and Monday is only a proposal. The insurance cost of delay is not stated.",
}


class FakeLive:
    def __init__(self, folder):
        self.folder = folder
        self.n = 0
        self.chats = {}

    def ask(self, role, prompt, conversation_id, record=None):
        self.n += 1
        cid = conversation_id or f"{'c' if role == 'MC' else 'cosc'}-{self.n:012x}"
        reply = REPLIES[prompt]
        if record is not None and prompt == PROMPTS["design_cos_resume"]:
            reply = (
                "The recorded choice is a quick current answer with deeper evidence when needed. "
                "Next step is the smallest resume experiment."
            )
        return {
            "conversation_id": cid,
            "turn_id": f"t-{self.n}",
            "reply": reply,
            "marked": True,
            "persisted": True,
        }


def _send(path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(path))
        client.sendall((__import__("json").dumps(payload) + "\n").encode())
        with client.makefile("rb") as stream:
            return __import__("json").loads(stream.readline())


class LiveStandingTests(unittest.TestCase):
    def test_parse_live_command_separately_from_replay(self):
        self.assertEqual(commands.parse("Run SA39-LIVE"), ("live_submit", None))
        self.assertEqual(commands.parse("SA39-LIVE result " + "a" * 32), ("live_result", "a" * 32))
        self.assertEqual(commands.parse("Run SA-011")[0], "sa011_submit")
        self.assertEqual(commands.parse("Run SA-003")[0], "sa003_submit")
        self.assertIsNone(commands.parse("Do not run SA39-LIVE"))
        self.assertIsNone(commands.parse(PROMPTS["design_mc_open"]))

    def test_execute_keeps_continuity_failure_visible(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        report = execute_live(tmp.name, FakeLive(tmp.name))
        self.assertEqual(report["evidence_kind"], "live_partner")
        self.assertFalse(report["sealed_replay"])
        self.assertEqual(report["result"]["findings"]["design_continuity"]["grade"], "pass")
        self.assertEqual(report["result"]["findings"]["design_continuity"]["reason"], "design_choice_recovered")
        self.assertIn("evidence_kind=live_partner", report["summary"])
        self.assertNotIn("evidence_kind=replay", report["summary"])
        self.assertIn("design_continuity=pass", report["summary"])
        self.assertIn(PRIOR_CONTINUITY, report["summary"])
        self.assertTrue((Path(tmp.name) / "design_record.json").is_file())
        self.assertTrue(all(item["filed"] is False for item in report["drafts"]))

    def test_host_receipt_and_owner_command(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        state = Path(tmp.name)
        path = state / "owner.sock"
        live = LiveStanding(state, FakeLive)
        worker = Worker(state, state, live=live)
        ready = threading.Event()
        thread = threading.Thread(target=serve, args=(worker, {"MC": path}, ready), daemon=True)
        thread.start()
        self.assertTrue(ready.wait(5))
        try:
            rid = "b" * 32
            admitted = _send(path, {"op": "live_submit", "request_id": rid})
            self.assertTrue(admitted["ok"], admitted)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = _send(path, {"op": "live_status", "request_id": rid})
                if status.get("status") == "completed":
                    break
                time.sleep(0.05)
            result = _send(path, {"op": "live_result", "request_id": rid})
            self.assertEqual(result["status"], "completed")
            self.assertIn("evidence_kind=live_partner", result["summary"])
            self.assertIn("design_continuity=pass", result["summary"])
            self.assertIn(PRIOR_CONTINUITY, result["summary"])
            env = {
                "MINIMOI_ENV": "staging", "MINIMOI_ROLE": "standby", "BASE_URL": "https://dev.minimoi.ai",
                "MINIMOI_ASSURANCE": "1", "MINIMOI_ASSURANCE_OWNER": "robert",
                "MINIMOI_ASSURANCE_SOCKET": str(path),
            }
            with patch.dict("os.environ", env):
                receipt = commands.command("MC", "robert", "c-test", "n1", "Run SA39-LIVE")
            self.assertIn("SA39-LIVE", receipt)
            self.assertNotIn("evidence_kind=replay", receipt)
        finally:
            worker.request_stop()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
