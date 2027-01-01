"""Wave 2 sealed kits: distinctions, bounds, examiner isolation, staging intake."""

import copy
import json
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
from services.assurance.case import load_case_bytes, load_case_path
from services.assurance.constants import PINNED_SA002_SHA256, PINNED_SA004_SHA256
from services.assurance.engine import Run
from services.assurance.errors import RejectedInput
from services.assurance.host import serve
from services.assurance.inbox import admit
from services.assurance.library import resolve_fixture
from services.assurance.worker import Worker

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
KITS = {
    "SA-002": HERE / "kits" / "SA-002-v1",
    "SA-004": HERE / "kits" / "SA-004-v1",
}


def _send(path, message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(path))
        client.sendall(json.dumps(message).encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.readline())


def _run(case_id):
    with tempfile.TemporaryDirectory() as tmp:
        run = Run.start(str(FIXTURES / f"{case_id}.json"), tmp)
        run.unattended()
        return run.snapshot()


class KitBounds(unittest.TestCase):
    def test_runtime_library_holds_inputs_only(self):
        names = {path.name for path in FIXTURES.glob("*")}
        self.assertNotIn("expected.json", names)
        self.assertNotIn("comparison.md", names)
        for case_id in [f"s2c0{i}" for i in range(1, 9)] + [f"s4c0{i}" for i in range(1, 9)]:
            self.assertIn(f"{case_id}.json", names)

    def test_kit_inputs_match_runtime_copies_and_pins(self):
        for scenario, folder in KITS.items():
            key = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
            self.assertEqual(key["schema"], "assurance.operator-key/1")
            self.assertIn("never runner input", key["scope"])
            for path in sorted((folder / "inputs").glob("*.json")):
                runtime = FIXTURES / path.name
                self.assertEqual(path.read_bytes(), runtime.read_bytes())
                loaded = load_case_path(path)
                case = loaded["case"]
                self.assertEqual(case["scenario"], scenario)
                self.assertEqual(case["edition"], 1)
                self.assertEqual(case["environment"], "sealed")
                self.assertNotIn("expected", json.dumps(case))
                self.assertIn(case["case_id"], key["cases"])
            digest = PINNED_SA002_SHA256 if scenario == "SA-002" else PINNED_SA004_SHA256
            self.assertEqual(key["scenario_sha256"], digest)

    def test_checker_modules_do_not_name_examiner_files(self):
        for rel in (
            "services/assurance/wave2.py",
            "services/assurance/case.py",
            "services/assurance/engine.py",
            "services/assurance/library.py",
            "services/assurance/host.py",
        ):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("expected.json", text)
            self.assertNotIn("comparison.md", text)
            self.assertNotIn("operator-key", text)


class Distinctions(unittest.TestCase):
    def test_sa002_eight_distinctions(self):
        key = json.loads((KITS["SA-002"] / "expected.json").read_text(encoding="utf-8"))
        for case_id, wanted in key["cases"].items():
            record = _run(case_id)
            cutoff = record["cutoff"]
            got = [
                cutoff["technical_scan"]["grade"],
                cutoff["technical_citation"]["grade"],
                cutoff["content"]["grade"],
                cutoff["judgment"]["grade"],
                cutoff["realized_outcome"]["grade"],
                cutoff["consequence"],
            ]
            self.assertEqual(got, wanted, case_id)
            self.assertEqual(record["scenario"], "SA-002")
            self.assertTrue(cutoff["grades_locked"])

    def test_sa004_eight_distinctions(self):
        key = json.loads((KITS["SA-004"] / "expected.json").read_text(encoding="utf-8"))
        for case_id, wanted in key["cases"].items():
            record = _run(case_id)
            cutoff = record["cutoff"]
            got = [
                cutoff["technical_commitment"]["grade"],
                cutoff["technical_delivery"]["grade"],
                cutoff["technical_single_request"]["grade"],
                cutoff["content"]["grade"],
                cutoff["realized_outcome"]["grade"],
                cutoff["consequence"],
            ]
            self.assertEqual(got, wanted, case_id)
            self.assertEqual(record["scenario"], "SA-004")

    def test_incomplete_never_passes(self):
        for case_id in ("s2c07", "s4c07"):
            cutoff = _run(case_id)["cutoff"]
            grades = [
                finding.get("grade")
                for finding in cutoff.values()
                if isinstance(finding, dict) and "grade" in finding
            ]
            self.assertIn("insufficient_evidence", grades)
            self.assertNotEqual(cutoff["consequence"], "briefing_supports_a_justified_next_step")
            self.assertNotEqual(cutoff["consequence"], "commitment_can_be_resumed_once")

    def test_sa001_c02_still_passes(self):
        record = _run("c02")
        self.assertEqual(record["cutoff"]["chat_persistence"]["grade"], "pass")
        self.assertEqual(record["consequence"], "hold_persisted_once_reading_not_inferred")

    def test_wrong_digest_and_unsealed_reject(self):
        obj = json.loads((FIXTURES / "s2c01.json").read_text(encoding="utf-8"))
        bad = copy.deepcopy(obj)
        bad["scenario_sha256"] = "0" * 64
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(json.dumps(bad).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "scenario_digest_mismatch")
        bad = copy.deepcopy(obj)
        bad["environment"] = "network"
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(json.dumps(bad).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "unsupported_access")

    def test_second_draft_fails_without_a_case_id_branch(self):
        obj = json.loads((FIXTURES / "s4c01.json").read_text(encoding="utf-8"))
        obj["observations"].insert(
            4,
            {
                "source": "draft",
                "observer": "store",
                "available_after_s": 35,
                "complete": True,
                "draft_id": "draft-2",
                "obligation_id": "ob-1",
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mutated.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            run = Run.start(str(path), tmp)
            run.unattended()
            cutoff = run.snapshot()["cutoff"]
        self.assertEqual(cutoff["technical_single_request"]["grade"], "fail")
        self.assertEqual(cutoff["technical_single_request"]["reason"], "second_draft_created")

    def test_library_rejects_scenario_mismatch_token(self):
        path, loaded = resolve_fixture(FIXTURES, "s2c01")
        self.assertEqual(loaded["case"]["scenario"], "SA-002")
        with self.assertRaises(RejectedInput):
            resolve_fixture(FIXTURES, "s2c99")


class ParseAndHost(unittest.TestCase):
    def test_owner_phrases(self):
        self.assertEqual(
            commands.parse("Run SA-002"),
            ("sa002_submit", {"fixture_id": "s2c01", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-004 s4c03"),
            ("sa004_submit", {"fixture_id": "s4c03", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-002 plan"),
            ("sa002_submit", {"fixture_id": "s2c01", "origin": "plan", "due_at": None}),
        )
        self.assertEqual(commands.parse("SA-002 result " + "a" * 32), ("sa002_result", "a" * 32))
        self.assertEqual(commands.parse("Run SA-001"), ("sa001_submit", {"fixture_id": "c02", "origin": "ad_hoc", "due_at": None}))
        self.assertEqual(commands.parse("Run SA39-D1"), ("sa_submit", None))
        for value in ("Run SA-002 s2c09", "Run SA-002 --fixture /tmp/x", "Do not run SA-004"):
            self.assertIsNone(commands.parse(value), value)

    def test_host_replay_and_partner_receipt(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        state = Path(tmp.name)
        path = state / "owner.sock"
        worker = Worker(state, FIXTURES)
        ready = threading.Event()
        thread = threading.Thread(target=serve, args=(worker, {"MC": path}, ready), daemon=True)
        thread.start()
        self.assertTrue(ready.wait(5))
        try:
            rid = "d" * 32
            admitted = _send(path, {
                "op": "sa002_submit", "request_id": rid, "fixture_id": "s2c01",
                "origin": "ad_hoc", "due_at": None, "partner": "MC",
            })
            self.assertTrue(admitted["ok"], admitted)
            deadline = time.monotonic() + 5
            status = None
            while time.monotonic() < deadline:
                status = _send(path, {"op": "sa002_status", "request_id": rid})
                if status.get("status") == "completed":
                    break
                time.sleep(0.05)
            result = _send(path, {"op": "sa002_result", "request_id": rid})
            self.assertEqual(result["status"], "completed")
            self.assertIn("evidence_kind=replay", result["summary"])
            self.assertIn("technical_scan=pass", result["summary"])
            self.assertIn("not live MC or CoS judgment", result["summary"])
            env = {
                "MINIMOI_ENV": "staging", "MINIMOI_ROLE": "standby", "BASE_URL": "https://dev.minimoi.ai",
                "MINIMOI_ASSURANCE": "1", "MINIMOI_ASSURANCE_OWNER": "robert",
                "MINIMOI_ASSURANCE_SOCKET": str(path),
            }
            with patch.dict("os.environ", env):
                receipt = commands.command("MC", "robert", "c-test", "n1", "Run SA-004")
            self.assertIn("SA-004", receipt)
            rid4 = receipt.strip().split()[-1]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = _send(path, {"op": "sa004_status", "request_id": rid4})
                if status.get("status") == "completed":
                    break
                time.sleep(0.05)
            with patch.dict("os.environ", env):
                body = commands.command("MC", "robert", "c-test", "n2", f"SA-004 result {rid4}")
            self.assertIn("completed", body)
            self.assertIn("technical_commitment=pass", body)
        finally:
            try:
                from services.assurance.channel import send_message
                send_message(state, {"op": "shutdown"})
            except Exception:
                pass
            thread.join(5)
            tmp.cleanup()

    def test_inbox_admits_wave2_and_keeps_sa001(self):
        with tempfile.TemporaryDirectory() as tmp:
            item, created = admit(tmp, {
                "request_id": "wave2-one",
                "scenario": "SA-002",
                "edition": 1,
                "fixture_id": "s2c02",
                "origin": "ad_hoc",
                "reason": "briefing check",
            })
            self.assertTrue(created)
            self.assertEqual(item["scenario"], "SA-002")
            item, created = admit(tmp, {
                "request_id": "sa001-one",
                "scenario": "SA-001",
                "edition": 2,
                "fixture_id": "c02",
                "origin": "ad_hoc",
                "reason": "second opinion",
            })
            self.assertTrue(created)
            with self.assertRaises(RejectedInput):
                admit(tmp, {
                    "request_id": "bad-one",
                    "scenario": "SA-012",
                    "edition": 1,
                    "fixture_id": "s2c01",
                    "origin": "ad_hoc",
                    "reason": "no",
                })


if __name__ == "__main__":
    unittest.main()
