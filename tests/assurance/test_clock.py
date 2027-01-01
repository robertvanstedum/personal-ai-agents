"""No future leakage; cutoff freeze; clock does not run backwards."""

import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.engine import Run
from services.assurance.errors import RejectedInput

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class ClockTest(unittest.TestCase):
    def test_future_snapshot_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c02.json"), tmp)
            run.advance_to(50)
            run.save()
            self.assertEqual(run.clock.now_s, 50)
            self.assertIsNone(run.cutoff_record)
            self.assertEqual(run.current["chat_persistence"]["grade"], "insufficient_evidence")
            self.assertNotEqual(run.current["chat_persistence"]["reason"], "persisted_once")
            sources = [(o["source"], o.get("available_after_s")) for o in run.admitted]
            self.assertNotIn(("chat", 120), sources)

    def test_cutoff_locks_at_120(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c05.json"), tmp)
            run.advance_to(120)
            self.assertTrue(run.cutoff_record["recorded"])
            self.assertEqual(run.cutoff_record["at_s"], 120)
            self.assertEqual(run.cutoff_record["chat_persistence"]["grade"], "fail")
            run.advance_to(151)
            self.assertEqual(run.cutoff_record["chat_persistence"]["grade"], "fail")
            self.assertEqual(run.current["chat_persistence"]["grade"], "pass")

    def test_no_rewind(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c01.json"), tmp)
            run.advance_to(40)
            before = len(run.transitions)
            with self.assertRaises(RejectedInput):
                run.advance_to(10)
            self.assertEqual(run.clock.now_s, 40)
            self.assertEqual(len(run.transitions), before)
            self.assertNotIn("clock advanced", [t["note"] for t in run.transitions if t["at_s"] == 10])
            run.save()
            restored = Run.load(tmp, run.run_id)
            self.assertEqual(restored.clock.now_s, 40)
            with self.assertRaises(RejectedInput):
                restored.advance_to(10)
            self.assertEqual(restored.clock.now_s, 40)

    def test_time_zero_is_stored_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c01.json"), tmp)
            self.assertEqual(run.clock.iso(), "2026-12-29T03:10:00Z")
            run.advance_to(120)
            self.assertEqual(run.clock.iso(), "2026-12-29T03:12:00Z")


if __name__ == "__main__":
    unittest.main()
