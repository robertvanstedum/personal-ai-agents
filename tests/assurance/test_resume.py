"""Interruption, resume, replay protection and distinct run ids."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.cli import main
from services.assurance.engine import Run
from services.assurance.errors import ResumeError

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class ResumeTest(unittest.TestCase):
    def test_pause_then_resume_another_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Run.start(str(FIXTURES / "c05.json"), tmp)
            first.advance_to(30)
            first.stop()
            first.save()
            run_id = first.run_id
            self.assertTrue(first.flags()["paused"])
            self.assertFalse(first.flags()["cutoff_recorded"])
            self.assertEqual(first.clock.now_s, 30)
            self.assertEqual(first.current["realized_outcome"]["grade"], "pending_review")
            fingerprints = list(first.admitted_fingerprints)
            follow = first.follow_up_count

            second = Run.load(tmp, run_id)
            second.advance_to(151)
            second.save()
            self.assertEqual(second.run_id, run_id)
            self.assertTrue(second.flags()["cutoff_recorded"])
            self.assertEqual(second.cutoff_record["chat_persistence"]["grade"], "fail")
            self.assertTrue(second.current["delayed_recovery"])
            self.assertEqual(second.current["partner_assertions"]["count"], 1)
            self.assertEqual(second.follow_up_count, 1)
            self.assertGreaterEqual(len(second.admitted_fingerprints), len(fingerprints))
            self.assertEqual(follow, 0)

            third = Run.load(tmp, run_id)
            before = list(third.admitted_fingerprints)
            third.advance_to(151)
            third.save()
            self.assertEqual(third.admitted_fingerprints, before)
            self.assertEqual(third.follow_up_count, 1)

    def test_cli_start_stop_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = main(["start", "--case", str(FIXTURES / "c01.json"), "--state-dir", tmp])
            self.assertEqual(code, 0)
            runs = [p for p in Path(tmp).iterdir() if p.is_dir()]
            self.assertEqual(len(runs), 1)
            run_id = runs[0].name
            self.assertEqual(main(["stop", "--run-id", run_id, "--state-dir", tmp]), 0)
            self.assertEqual(
                main(["resume", "--run-id", run_id, "--state-dir", tmp, "--until", "120"]),
                0,
            )
            self.assertEqual(
                main(["status", "--run-id", run_id, "--state-dir", tmp]),
                0,
            )

    def test_new_start_new_run_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Run.start(str(FIXTURES / "c02.json"), tmp)
            b = Run.start(str(FIXTURES / "c02.json"), tmp)
            self.assertNotEqual(a.run_id, b.run_id)

    def test_mismatched_case_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c01.json"), tmp)
            with self.assertRaises(ResumeError):
                Run.load(tmp, run.run_id, case_path=str(FIXTURES / "c02.json"))

    def test_crash_leaves_state_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c08.json"), tmp)
            run.advance_to(120)
            run.save()
            state = json.loads((Path(tmp) / run.run_id / "state.json").read_text(encoding="utf-8"))
            self.assertTrue(state["cutoff"]["recorded"])
            restored = Run.load(tmp, run.run_id)
            restored.advance_to(150)
            restored.save()
            self.assertTrue(restored.current["delayed_recovery"])
            self.assertEqual(restored.cutoff_record["chat_persistence"]["grade"], "fail")


if __name__ == "__main__":
    unittest.main()
