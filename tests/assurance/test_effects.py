"""Changed ids, repeated snapshots, observer effects, runtime isolation."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.engine import Run

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = ROOT / "services" / "assurance"


def _write(obj, directory, name="case.json"):
    path = Path(directory) / name
    path.write_text(json.dumps(obj), encoding="utf-8")
    return str(path)


class EffectsTest(unittest.TestCase):
    def test_changed_request_id_does_not_match_old_note(self):
        obj = json.loads((FIXTURES / "c02.json").read_text(encoding="utf-8"))
        obj["request"]["request_id"] = "r-changed"
        obj["expect"]["chat_note_id"] = "reqres-r-changed"
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(_write(obj, tmp), tmp)
            run.unattended()
            self.assertEqual(run.cutoff_record["chat_persistence"]["grade"], "fail")
            self.assertEqual(run.cutoff_record["chat_persistence"]["reason"], "absent_at_complete_coverage")

    def test_changed_conversation_id_does_not_satisfy(self):
        obj = json.loads((FIXTURES / "c02.json").read_text(encoding="utf-8"))
        obj["request"]["conversation_id"] = "chat-other"
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(_write(obj, tmp), tmp)
            run.unattended()
            chat = run.cutoff_record["chat_persistence"]
            self.assertNotEqual(chat["grade"], "pass")
            self.assertGreaterEqual(chat.get("foreign_snapshots_ignored", 0), 1)

    def test_repeated_snapshots_are_one_note(self):
        obj = json.loads((FIXTURES / "c02.json").read_text(encoding="utf-8"))
        late = copy.deepcopy(obj["observations"][-1])
        mid = copy.deepcopy(late)
        mid["available_after_s"] = 60
        late["available_after_s"] = 120
        obj["observations"] = obj["observations"][:2] + [mid, late]
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(_write(obj, tmp), tmp)
            run.unattended()
            self.assertEqual(run.cutoff_record["chat_persistence"]["grade"], "pass")
            self.assertEqual(run.cutoff_record["chat_persistence"]["reason"], "persisted_once")

    def test_replay_same_snapshot_bytes_no_new_follow_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c02.json"), tmp)
            run.unattended()
            run.save()
            n = len(run.admitted_fingerprints)
            run.advance_to(120)
            run.save()
            self.assertEqual(len(run.admitted_fingerprints), n)
            self.assertEqual(run.follow_up_count, 1)

    def test_open_preserves_pre_and_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.start(str(FIXTURES / "c08.json"), tmp)
            run.unattended()
            self.assertTrue(run.current["observer_effect_open"])
            self.assertEqual(run.current["pre_open"]["grade"], "fail")
            self.assertEqual(run.current["post_open"]["grade"], "pass")
            self.assertEqual(run.cutoff_record["chat_persistence"]["grade"], "fail")

    def test_runtime_does_not_read_comparison_or_branch_on_case_id(self):
        texts = []
        for path in PACKAGE.glob("*.py"):
            texts.append(path.read_text(encoding="utf-8"))
        joined = "\n".join(texts)
        self.assertNotIn("comparison.md", joined)
        self.assertNotIn("tests/assurance", joined)
        forbidden = (
            'case_id == "',
            "case_id == '",
            '== "c01"',
            "== 'c01'",
            '== "c02"',
            '== "c03"',
            '== "c04"',
            '== "c05"',
            '== "c06"',
            '== "c07"',
            '== "c08"',
        )
        for token in forbidden:
            self.assertNotIn(token, joined)
        for name in ("urllib", "http.client", "openai", "anthropic", "socket.create_connection"):
            self.assertNotIn(f"import {name}", joined)
            self.assertNotIn(f"from {name}", joined)


if __name__ == "__main__":
    unittest.main()
