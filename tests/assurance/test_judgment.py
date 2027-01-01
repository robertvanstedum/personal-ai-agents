"""Injected offline gateway double. Role stays unregistered in application code."""

import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.constants import JUDGE_ROLE
from services.assurance.engine import Run
from services.assurance.judgment import OfflineGateway, assess
from services.assurance.worker import Worker

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _record(tmp):
    run = Run.start(str(FIXTURES / "c02.json"), tmp)
    run.unattended()
    return run.snapshot()


def _maps(text_a="pass", text_b="fail", available_a=True, available_b=True):
    return {
        "rev-a": {
            JUDGE_ROLE: {
                "available": available_a,
                "route_id": "double-mid",
                "model": "double-a",
                "provider": "double",
                "tier": "mid",
                "text": text_a,
            }
        },
        "rev-b": {
            JUDGE_ROLE: {
                "available": available_b,
                "route_id": "double-low",
                "model": "double-b",
                "provider": "double",
                "tier": "low",
                "text": text_b,
            }
        },
    }


class JudgmentTest(unittest.TestCase):
    def test_two_central_mappings_without_app_code_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = _record(tmp)
            gateway = OfflineGateway(_maps(), "rev-a")
            first = assess(tmp, record, gateway)
            self.assertEqual(first["requested_role"], JUDGE_ROLE)
            self.assertEqual(first["served"]["model"], "double-a")
            self.assertEqual(first["catalogue_revision"], "rev-a")
            self.assertEqual(first["grade"], "pass")
            gateway.set_revision("rev-b")
            second = assess(tmp, record, gateway)
            self.assertEqual(second["served"]["model"], "double-b")
            self.assertEqual(second["catalogue_revision"], "rev-b")
            self.assertEqual(second["grade"], "fail")
            self.assertNotEqual(first["history_key"], second["history_key"])

    def test_unavailable_and_malformed_stay_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = _record(tmp)
            down = OfflineGateway(_maps(available_a=False), "rev-a")
            unavailable = assess(tmp, record, down)
            self.assertEqual(unavailable["grade"], "pending_review")
            self.assertEqual(unavailable["reason"], "unavailable")
            self.assertIsNone(unavailable["served"])
            self.assertFalse(unavailable.get("fabricated"))
            empty = OfflineGateway(_maps(text_a=""), "rev-a")
            malformed = assess(tmp, record, empty)
            self.assertEqual(malformed["grade"], "pending_review")
            self.assertEqual(malformed["reason"], "malformed")
            junk = OfflineGateway(_maps(text_a="not-a-grade"), "rev-a")
            unverified = assess(tmp, record, junk)
            self.assertEqual(unverified["grade"], "pending_review")
            self.assertEqual(unverified["reason"], "unverified_evaluation")

    def test_no_gateway_no_fabricated_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = _record(tmp)
            out = assess(tmp, record, None)
            self.assertEqual(out["grade"], "pending_review")
            self.assertEqual(out["reason"], "no_gateway")
            self.assertIsNone(out["served"])

    def test_no_assessment_while_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            gateway = OfflineGateway(_maps(), "rev-a")
            worker = Worker(tmp, str(FIXTURES), gateway=gateway)
            self.assertEqual(gateway.invocations, 0)
            self.assertIs(worker.gateway, gateway)


if __name__ == "__main__":
    unittest.main()
