"""Wave 3 sealed kits: distinctions, bounds, examiner isolation, staging intake."""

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
from services.assurance.constants import (
    PINNED_SA003_SHA256,
    PINNED_SA005_SHA256,
    PINNED_SA006_SHA256,
)
from services.assurance.engine import Run
from services.assurance.errors import RejectedInput
from services.assurance.host import serve
from services.assurance.inbox import admit
from services.assurance.library import resolve_fixture
from services.assurance.worker import Worker

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
KITS = {
    "SA-003": HERE / "kits" / "SA-003-v1",
    "SA-005": HERE / "kits" / "SA-005-v1",
    "SA-006": HERE / "kits" / "SA-006-v1",
}
PINS = {
    "SA-003": PINNED_SA003_SHA256,
    "SA-005": PINNED_SA005_SHA256,
    "SA-006": PINNED_SA006_SHA256,
}
COLUMNS = {
    "SA-003": [
        "technical_record",
        "technical_draft",
        "technical_research",
        "content",
        "judgment",
        "realized_outcome",
        "consequence",
    ],
    "SA-005": [
        "technical_review_pin",
        "technical_diff_pin",
        "technical_approval",
        "content",
        "judgment",
        "realized_outcome",
        "consequence",
    ],
    "SA-006": [
        "technical_reconcile",
        "technical_receipt",
        "content",
        "judgment",
        "realized_outcome",
        "consequence",
    ],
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
        for case_id in (
            [f"s3c0{i}" for i in range(1, 9)]
            + [f"s5c0{i}" for i in range(1, 9)]
            + [f"s6c0{i}" for i in range(1, 9)]
        ):
            self.assertIn(f"{case_id}.json", names)

    def test_kit_inputs_match_runtime_copies_and_pins(self):
        for scenario, folder in KITS.items():
            key = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
            self.assertEqual(key["schema"], "assurance.operator-key/1")
            self.assertIn("never runner input", key["scope"])
            self.assertEqual(key["scenario_sha256"], PINS[scenario])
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

    def test_checker_modules_do_not_name_examiner_files(self):
        for rel in (
            "services/assurance/wave3.py",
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
    def test_eight_distinctions(self):
        for scenario, folder in KITS.items():
            key = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
            for case_id, wanted in key["cases"].items():
                record = _run(case_id)
                cutoff = record["cutoff"]
                got = []
                for column in COLUMNS[scenario]:
                    if column == "consequence":
                        got.append(cutoff["consequence"])
                    else:
                        got.append(cutoff[column]["grade"])
                self.assertEqual(got, wanted, case_id)
                self.assertEqual(record["scenario"], scenario)
                self.assertTrue(cutoff["grades_locked"])

    def test_incomplete_never_passes(self):
        for case_id in ("s3c07", "s5c07", "s6c07"):
            cutoff = _run(case_id)["cutoff"]
            grades = [
                finding.get("grade")
                for finding in cutoff.values()
                if isinstance(finding, dict) and "grade" in finding
            ]
            self.assertIn("insufficient_evidence", grades)
            self.assertEqual(cutoff["consequence"], "unknown_whether_the_check_can_be_used")

    def test_sa001_and_wave2_still_pass(self):
        self.assertEqual(_run("c02")["cutoff"]["chat_persistence"]["grade"], "pass")
        self.assertEqual(_run("s2c01")["cutoff"]["technical_scan"]["grade"], "pass")
        self.assertEqual(_run("s4c01")["cutoff"]["technical_commitment"]["grade"], "pass")

    def test_wrong_digest_and_unsealed_reject(self):
        obj = json.loads((FIXTURES / "s3c01.json").read_text(encoding="utf-8"))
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

    def test_stale_draft_fails_without_a_case_id_branch(self):
        obj = json.loads((FIXTURES / "s3c01.json").read_text(encoding="utf-8"))
        for item in obj["observations"]:
            if item["source"] == "resume":
                item["used_stale_draft"] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mutated.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            run = Run.start(str(path), tmp)
            run.unattended()
            cutoff = run.snapshot()["cutoff"]
        self.assertEqual(cutoff["technical_draft"]["grade"], "fail")
        self.assertEqual(cutoff["technical_draft"]["reason"], "stale_draft_used")

    def test_library_rejects_unknown_token(self):
        path, loaded = resolve_fixture(FIXTURES, "s3c01")
        self.assertEqual(loaded["case"]["scenario"], "SA-003")
        with self.assertRaises(RejectedInput):
            resolve_fixture(FIXTURES, "s3c99")


class ParseAndHost(unittest.TestCase):
    def test_owner_phrases(self):
        self.assertEqual(
            commands.parse("Run SA-003"),
            ("sa003_submit", {"fixture_id": "s3c01", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-005 s5c03"),
            ("sa005_submit", {"fixture_id": "s5c03", "origin": "ad_hoc", "due_at": None}),
        )
        self.assertEqual(
            commands.parse("Run SA-006 plan"),
            ("sa006_submit", {"fixture_id": "s6c01", "origin": "plan", "due_at": None}),
        )
        self.assertEqual(commands.parse("SA-003 result " + "a" * 32), ("sa003_result", "a" * 32))
        self.assertEqual(commands.parse("Run SA-002"), ("sa002_submit", {"fixture_id": "s2c01", "origin": "ad_hoc", "due_at": None}))
        self.assertEqual(commands.parse("Run SA-001"), ("sa001_submit", {"fixture_id": "c02", "origin": "ad_hoc", "due_at": None}))
        for value in ("Run SA-003 s3c09", "Run SA-005 --fixture /tmp/x", "Do not run SA-006"):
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
            rid = "e" * 32
            admitted = _send(path, {
                "op": "sa003_submit", "request_id": rid, "fixture_id": "s3c01",
                "origin": "ad_hoc", "due_at": None, "partner": "MC",
            })
            self.assertTrue(admitted["ok"], admitted)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = _send(path, {"op": "sa003_status", "request_id": rid})
                if status.get("status") == "completed":
                    break
                time.sleep(0.05)
            result = _send(path, {"op": "sa003_result", "request_id": rid})
            self.assertEqual(result["status"], "completed")
            self.assertIn("evidence_kind=replay", result["summary"])
            self.assertIn("technical_record=pass", result["summary"])
            self.assertIn("not live MC or CoS judgment", result["summary"])
            env = {
                "MINIMOI_ENV": "staging", "MINIMOI_ROLE": "standby", "BASE_URL": "https://dev.minimoi.ai",
                "MINIMOI_ASSURANCE": "1", "MINIMOI_ASSURANCE_OWNER": "robert",
                "MINIMOI_ASSURANCE_SOCKET": str(path),
            }
            with patch.dict("os.environ", env):
                receipt = commands.command("MC", "robert", "c-test", "n1", "Run SA-005")
            self.assertIn("SA-005", receipt)
            rid5 = receipt.strip().split()[-1]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = _send(path, {"op": "sa005_status", "request_id": rid5})
                if status.get("status") == "completed":
                    break
                time.sleep(0.05)
            with patch.dict("os.environ", env):
                body = commands.command("MC", "robert", "c-test", "n2", f"SA-005 result {rid5}")
            self.assertIn("completed", body)
            self.assertIn("technical_review_pin=pass", body)
        finally:
            try:
                from services.assurance.channel import send_message
                send_message(state, {"op": "shutdown"})
            except Exception:
                pass
            thread.join(5)
            tmp.cleanup()

    def test_inbox_admits_wave3(self):
        with tempfile.TemporaryDirectory() as tmp:
            item, created = admit(tmp, {
                "request_id": "wave3-one",
                "scenario": "SA-003",
                "edition": 1,
                "fixture_id": "s3c02",
                "origin": "ad_hoc",
                "reason": "design continuity check",
            })
            self.assertTrue(created)
            self.assertEqual(item["scenario"], "SA-003")
            item, created = admit(tmp, {
                "request_id": "wave3-two",
                "scenario": "SA-006",
                "edition": 1,
                "fixture_id": "s6c01",
                "origin": "plan",
                "reason": "rollout check",
            })
            self.assertTrue(created)
            with self.assertRaises(RejectedInput):
                admit(tmp, {
                    "request_id": "bad-one",
                    "scenario": "SA-012",
                    "edition": 1,
                    "fixture_id": "s3c01",
                    "origin": "ad_hoc",
                    "reason": "no",
                })


if __name__ == "__main__":
    unittest.main()
