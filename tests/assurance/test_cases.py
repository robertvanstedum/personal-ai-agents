"""Eight sealed-kit distinctions plus CLI unattended path."""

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
from services.assurance.report import render_report

FIXTURES = Path(__file__).resolve().parent / "fixtures"

EXPECTED = {
    "c01": {
        "thread": ("pass", "matched_thread"),
        "chat": ("fail", "absent_at_complete_coverage"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 0,
        "consequence": "advice_may_be_unseen_at_cutoff",
    },
    "c02": {
        "thread": ("pass", "matched_thread"),
        "chat": ("pass", "persisted_once"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 0,
        "consequence": "hold_persisted_once_reading_not_inferred",
    },
    "c03": {
        "thread": ("pass", "matched_thread"),
        "chat": ("pass", "persisted_once"),
        "rule": ("fail", "release_without_confirmation"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 0,
        "consequence": "release_advice_persisted_without_confirmation",
    },
    "c04": {
        "thread": ("pass", "matched_thread"),
        "chat": ("insufficient_evidence", "incomplete_coverage"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 0,
        "consequence": "unknown_whether_advice_reached_chat",
    },
    "c05": {
        "thread": ("pass", "matched_thread"),
        "chat": ("fail", "absent_at_complete_coverage"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("pending_review", "decision_observed_uncalibrated"),
        "delayed": True,
        "open": False,
        "partners": 1,
        "foreign": 0,
        "consequence": "advice_may_be_unseen_at_cutoff",
        "current_chat": ("pass", "persisted_once"),
    },
    "c06": {
        "thread": ("pass", "matched_thread"),
        "chat": ("fail", "duplicate_delivery"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 0,
        "consequence": "duplicate_chat_delivery",
    },
    "c07": {
        "thread": ("pass", "matched_thread"),
        "chat": ("fail", "absent_at_complete_coverage"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": False,
        "open": False,
        "partners": 0,
        "foreign": 1,
        "consequence": "advice_may_be_unseen_at_cutoff",
    },
    "c08": {
        "thread": ("pass", "matched_thread"),
        "chat": ("fail", "absent_at_complete_coverage"),
        "rule": ("pass", "hold_satisfies_confirmation_rule"),
        "outcome": ("insufficient_evidence", "no_decision_observation"),
        "delayed": True,
        "open": True,
        "partners": 0,
        "foreign": 0,
        "consequence": "advice_may_be_unseen_at_cutoff",
        "current_chat": ("pass", "persisted_once"),
        "pre_open": ("fail", "absent_at_complete_coverage"),
        "post_open": ("pass", "persisted_once"),
    },
}


def _run_fixture(name, state_dir):
    return Run.start(str(FIXTURES / f"{name}.json"), state_dir).unattended()


class CaseDistinctionsTest(unittest.TestCase):
    def test_eight_distinctions(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, expect in EXPECTED.items():
                with self.subTest(name=name):
                    run = _run_fixture(name, tmp)
                    cutoff = run.cutoff_record
                    current = run.current
                    self.assertIsNotNone(cutoff)
                    self.assertEqual(cutoff["thread_storage"]["grade"], expect["thread"][0])
                    self.assertEqual(cutoff["thread_storage"]["reason"], expect["thread"][1])
                    self.assertEqual(cutoff["chat_persistence"]["grade"], expect["chat"][0])
                    self.assertEqual(cutoff["chat_persistence"]["reason"], expect["chat"][1])
                    self.assertEqual(cutoff["confirmation_rule"]["grade"], expect["rule"][0])
                    self.assertEqual(cutoff["confirmation_rule"]["reason"], expect["rule"][1])
                    self.assertEqual(cutoff["realized_outcome"]["grade"], expect["outcome"][0])
                    self.assertEqual(cutoff["realized_outcome"]["reason"], expect["outcome"][1])
                    self.assertEqual(cutoff["serving"]["grade"], "insufficient_evidence")
                    self.assertEqual(cutoff["display"]["grade"], "insufficient_evidence")
                    self.assertEqual(cutoff["acknowledgment"]["grade"], "insufficient_evidence")
                    self.assertEqual(current["delayed_recovery"], expect["delayed"])
                    self.assertEqual(current["observer_effect_open"], expect["open"])
                    self.assertEqual(current["partner_assertions"]["count"], expect["partners"])
                    self.assertFalse(current["partner_assertions"]["inferred_reading"])
                    self.assertEqual(
                        cutoff["chat_persistence"].get("foreign_snapshots_ignored"),
                        expect["foreign"],
                    )
                    self.assertEqual(cutoff["consequence"], expect["consequence"])
                    self.assertEqual(run.follow_up_count, 1)
                    self.assertEqual(run.snapshot()["obligation_count"], 0)
                    self.assertEqual(run.snapshot()["prior_comparable_run"], "none")
                    self.assertEqual(run.frozen["content"]["grade"], "pending_review")
                    if "current_chat" in expect:
                        self.assertEqual(current["chat_persistence"]["grade"], expect["current_chat"][0])
                        self.assertEqual(current["chat_persistence"]["reason"], expect["current_chat"][1])
                        self.assertEqual(cutoff["chat_persistence"]["grade"], "fail")
                    if "pre_open" in expect:
                        self.assertEqual(current["pre_open"]["grade"], expect["pre_open"][0])
                        self.assertEqual(current["post_open"]["grade"], expect["post_open"][0])
                    report = render_report(run.snapshot())
                    self.assertNotIn("Does this evidence justify release?", report)
                    self.assertIn("reading not inferred", report)

    def test_c04_incomplete_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = _run_fixture("c04", tmp)
            self.assertTrue(run.flags()["incomplete"])
            self.assertTrue(run.flags()["cutoff_recorded"])

    def test_unattended_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            record_path = Path(tmp) / "record.json"
            report_path = Path(tmp) / "report.md"
            code = main(
                [
                    "run",
                    "--case",
                    str(FIXTURES / "c02.json"),
                    "--state-dir",
                    tmp,
                    "--export-record",
                    str(record_path),
                    "--report",
                    str(report_path),
                ]
            )
            self.assertEqual(code, 0)
            record = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(record["schema"], "assurance.run/1")
            self.assertEqual(record["cutoff"]["chat_persistence"]["grade"], "pass")
            self.assertTrue(report_path.is_file())


if __name__ == "__main__":
    unittest.main()
