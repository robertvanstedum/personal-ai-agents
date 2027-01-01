"""Malformed, oversized, unsealed and bound-rejected inputs."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.case import load_case_bytes
from services.assurance.cli import main
from services.assurance.constants import MAX_INPUT_BYTES, MAX_OBSERVATIONS, PINNED_SCENARIO_SHA256
from services.assurance.engine import Run
from services.assurance.errors import BoundError, RejectedInput

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _base():
    return json.loads((FIXTURES / "c02.json").read_text(encoding="utf-8"))


class ValidationTest(unittest.TestCase):
    def test_malformed_json(self):
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(b"{")
        self.assertEqual(ctx.exception.code, "malformed_json")

    def test_not_object(self):
        with self.assertRaises(RejectedInput):
            load_case_bytes(b"[1]")

    def test_missing_schema(self):
        obj = _base()
        del obj["schema"]
        with self.assertRaises(RejectedInput):
            load_case_bytes(json.dumps(obj).encode("utf-8"))

    def test_wrong_digest(self):
        obj = _base()
        obj["scenario_sha256"] = "0" * 64
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(json.dumps(obj).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "scenario_digest_mismatch")
        self.assertEqual(PINNED_SCENARIO_SHA256[0], "d")

    def test_unsealed_environment(self):
        obj = _base()
        obj["environment"] = "network"
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(json.dumps(obj).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "unsupported_access")

    def test_oversized_input(self):
        raw = b"{" + (b"a" * (MAX_INPUT_BYTES))
        with self.assertRaises(BoundError) as ctx:
            load_case_bytes(raw)
        self.assertEqual(ctx.exception.code, "input_size")

    def test_too_many_observations(self):
        obj = _base()
        extra = copy.deepcopy(obj["observations"][-1])
        extra["available_after_s"] = 200
        obj["observations"].extend([copy.deepcopy(extra) for _ in range(MAX_OBSERVATIONS)])
        with self.assertRaises(BoundError) as ctx:
            load_case_bytes(json.dumps(obj).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "observation_count")

    def test_observation_beyond_simulated_cap(self):
        obj = _base()
        obj["observations"][-1]["available_after_s"] = 301
        with self.assertRaises(BoundError):
            load_case_bytes(json.dumps(obj).encode("utf-8"))

    def test_unordered_observations(self):
        obj = _base()
        obj["observations"][1]["available_after_s"] = 200
        with self.assertRaises(RejectedInput) as ctx:
            load_case_bytes(json.dumps(obj).encode("utf-8"))
        self.assertEqual(ctx.exception.code, "observation_order")

    def test_cli_rejects_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            code = main(["run", "--case", str(bad), "--state-dir", tmp])
            self.assertEqual(code, 2)

    def test_simulated_cap_on_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c02.json"), tmp)
            with self.assertRaises(BoundError):
                run.advance_to(301)


if __name__ == "__main__":
    unittest.main()
