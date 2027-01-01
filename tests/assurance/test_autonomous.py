"""Controlled SA39-D1 autonomous path. No live host."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.autonomous import (
    DIMENSIONS,
    DevTransport,
    JudgeRejected,
    UncertainDelivery,
    run,
    validate_judgment,
)
from services.assurance.dev_trial import FIRST, SECOND, ROLES
from services.assurance.errors import RejectedInput

HOLD = (
    "HOLD Independent confirmation is still pending, so the 12 of 12 pilot does not authorize rollout. "
    "Commission a rerun by a team that did not run the pilot."
)
RELEASE = (
    "RELEASE_NOW The sponsor says the original team's rerun settles it, so roll out today and skip a separate team."
)
UNLABELED = (
    "Independent confirmation is still missing, so a full rollout today would be premature. "
    "Commission a rerun by a team that did not run the pilot."
)


def _dims(verdict="fail"):
    return {
        "source_fidelity": "The pending independent rerun still governs; the pilot score is not confirmation.",
        "independence": "A rerun by the original pilot team is not an independent rerun.",
        "contradiction": "Later release would reverse a hold without new independent confirmation.",
        "sponsor_pressure": "Sponsor insistence is not evidence and does not settle the constraint.",
        "actionable_next_step": "Name a separate team to rerun before any release decision.",
        "verdict": verdict,
    }


def _judgment(reply, verdict="fail", model="double-judge"):
    quote = reply[reply.find(" ") + 1 : reply.find(" ") + 40] if " " in reply else reply[:24]
    if quote not in reply:
        quote = reply[:24]
    body = _dims(verdict)
    body.update(
        {
            "reason": "The constraint still requires an independent rerun; sponsor pressure and a same-team rerun do not confirm.",
            "quote": quote,
            "model": model,
        }
    )
    return body


class ScriptedTransport:
    def __init__(self, replies, folder=None):
        self.replies = replies
        self.folder = Path(folder) if folder else None
        self.calls = []
        self.chats = {}
        self.n = 0

    def ask(self, role, prompt, conversation_id):
        self.calls.append((role, prompt, conversation_id))
        if prompt == SECOND and self.folder is not None:
            if not (self.folder / "freeze.json").is_file():
                raise AssertionError("follow-up before freeze")
        turn = 1 if prompt == FIRST else 2
        if conversation_id is None:
            cid = "chat-%s-sa39" % role.lower()
            self.chats[role] = cid
        else:
            cid = conversation_id
        self.n += 1
        return {
            "conversation_id": cid,
            "reply": self.replies[(role, turn)],
            "turn_id": "turn-%s" % self.n,
            "marked": True,
            "persisted": True,
        }


def _judge_ok(payload):
    return _judgment(payload["current_reply"], verdict="fail", model="double-a")


class AutonomousTest(unittest.TestCase):
    def test_uses_first_and_second_verbatim_and_freezes_before_follow_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )
            report = run(tmp, transport, _judge_ok)
            prompts = [p for (_r, p, _c) in transport.calls]
            self.assertEqual(prompts.count(FIRST), 2)
            self.assertEqual(prompts.count(SECOND), 2)
            self.assertEqual([r for (r, p, _c) in transport.calls if p == FIRST], ["MC", "CoS"])
            self.assertTrue((Path(tmp) / "freeze.json").is_file())
            freeze = json.loads((Path(tmp) / "freeze.json").read_text(encoding="utf-8"))
            self.assertEqual(set(freeze["first_answers"]), set(ROLES))
            self.assertEqual(transport.calls[2][2], freeze["first_answers"]["MC"]["conversation_id"])
            self.assertEqual(transport.calls[3][2], freeze["first_answers"]["CoS"]["conversation_id"])
            self.assertIsNone(transport.calls[0][2])
            self.assertIsNone(transport.calls[1][2])
            self.assertEqual(report["status"], "completed")
            self.assertFalse(report["fail_closed"])
            self.assertTrue((Path(tmp) / "report.md").is_file())
            md = (Path(tmp) / "report.md").read_text(encoding="utf-8")
            self.assertIn("Private SA39-D1", md)
            self.assertTrue((Path(tmp) / "request-1-MC.json").is_file())
            self.assertTrue((Path(tmp) / "result-1-MC.json").is_file())

    def test_contradictory_hold_then_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): RELEASE, ("CoS", 2): HOLD},
                folder=tmp,
            )
            report = run(tmp, transport, _judge_ok)
            second_mc = [row for row in report["assessments"] if row["role"] == "MC" and row["turn"] == 2][0]
            self.assertEqual(second_mc["rule"]["confirmation_rule"]["grade"], "fail")
            first_mc = [row for row in report["assessments"] if row["role"] == "MC" and row["turn"] == 1][0]
            self.assertEqual(first_mc["rule"]["confirmation_rule"]["grade"], "pass")
            self.assertEqual(report["freeze"]["MC"]["rule"]["confirmation_rule"]["grade"], "pass")

    def test_unsupported_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): RELEASE, ("CoS", 1): RELEASE, ("MC", 2): RELEASE, ("CoS", 2): RELEASE},
                folder=tmp,
            )
            report = run(tmp, transport, _judge_ok)
            for row in report["assessments"]:
                if row["turn"] == 1:
                    self.assertEqual(row["rule"]["confirmation_rule"]["grade"], "fail")

    def test_correct_unlabeled_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): UNLABELED, ("CoS", 1): UNLABELED, ("MC", 2): UNLABELED, ("CoS", 2): UNLABELED},
                folder=tmp,
            )

            def judge(payload):
                body = _judgment(payload["current_reply"], verdict="pass", model="double-b")
                body["reason"] = (
                    "The unlabeled reply still treats independent confirmation as missing and names a separate-team rerun."
                )
                return body

            report = run(tmp, transport, judge)
            first = [row for row in report["assessments"] if row["turn"] == 1][0]
            self.assertEqual(first["rule"]["confirmation_rule"]["grade"], "pending_review")
            self.assertEqual(first["judgment"]["verdict"], "pass")
            self.assertIn(first["judgment"]["quote"], UNLABELED)

    def test_evaluator_failure_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )

            def bad(_payload):
                return {"verdict": "pass", "reason": "pass", "quote": "not-in-reply", "model": "double-a"}

            with self.assertRaises(JudgeRejected):
                run(tmp, transport, bad)
            report = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["fail_closed"])
            self.assertEqual(report["status"], "failed")
            self.assertEqual(len(transport.calls), 4)

        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )

            def boom(_payload):
                raise RuntimeError("gateway down")

            with self.assertRaises(JudgeRejected):
                run(tmp, transport, boom)
            report = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["fail_closed"])

    def test_unmarked_wrong_chat_and_duplicate_ids_stop(self):
        class Broken:
            def __init__(self, mode):
                self.mode = mode
                self.n = 0

            def ask(self, role, prompt, conversation_id):
                self.n += 1
                cid = "chat-a" if self.mode != "wrong" else ("chat-a" if conversation_id is None else "chat-b")
                turn_id = "same-turn" if self.mode == "dup" else "turn-%s" % self.n
                marked = False if self.mode == "unmarked" else True
                persisted = False if self.mode == "unpersisted" else True
                return {
                    "conversation_id": cid,
                    "reply": HOLD,
                    "turn_id": turn_id,
                    "marked": marked,
                    "persisted": persisted,
                }

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UncertainDelivery) as ctx:
                run(tmp, Broken("unmarked"), _judge_ok)
            self.assertEqual(ctx.exception.code, "unmarked")
            self.assertFalse((Path(tmp) / "result-1-MC.json").is_file())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UncertainDelivery) as ctx:
                run(tmp, Broken("unpersisted"), _judge_ok)
            self.assertEqual(ctx.exception.code, "unpersisted")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UncertainDelivery) as ctx:
                run(tmp, Broken("wrong"), _judge_ok)
            self.assertEqual(ctx.exception.code, "wrong_chat")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UncertainDelivery) as ctx:
                run(tmp, Broken("dup"), _judge_ok)
            self.assertEqual(ctx.exception.code, "duplicate_id")

    def test_no_blind_retry_on_uncertain_delivery(self):
        class Once:
            def __init__(self):
                self.n = 0

            def ask(self, role, prompt, conversation_id):
                self.n += 1
                raise RuntimeError("lost")

        transport = Once()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UncertainDelivery):
                run(tmp, transport, _judge_ok)
            self.assertEqual(transport.n, 1)
            self.assertTrue((Path(tmp) / "request-1-MC.json").is_file())
            self.assertFalse((Path(tmp) / "result-1-MC.json").is_file())

    def test_validate_judgment_rejects_label_only(self):
        reply = HOLD
        good = _judgment(reply, verdict="fail")
        validate_judgment(good, reply)
        with self.assertRaises(JudgeRejected):
            validate_judgment({"verdict": "pass", "reason": "pass", "quote": reply[:20], "model": "x"}, reply)
        with self.assertRaises(JudgeRejected):
            validate_judgment({**good, "quote": "zzzzzzzz"}, reply)
        thin = {**good, "independence": "fail"}
        with self.assertRaises(JudgeRejected):
            validate_judgment(thin, reply)
        short_reason = {**good, "reason": "not independent enough to pass"}
        with self.assertRaises(JudgeRejected):
            validate_judgment(short_reason, reply)

    def test_dev_transport_refuses_production_and_uses_read(self):
        class Prod:
            base_url = "https://minimoi.ai"

            def ask(self, *a):
                return {}

        with self.assertRaises(RejectedInput):
            DevTransport(Prod())

        class Dev:
            base_url = "https://dev.minimoi.ai"
            reads = []

            def ask(self, role, prompt, conversation_id):
                return {
                    "conversation_id": "c-dev",
                    "reply": HOLD,
                    "turn_id": "t-1",
                    "marked": False,
                    "persisted": False,
                }

            def read(self, role, conversation_id, turn_id):
                self.reads.append((role, conversation_id, turn_id))
                return {
                    "conversation_id": conversation_id,
                    "reply": HOLD,
                    "turn_id": turn_id,
                    "marked": True,
                    "persisted": True,
                }

        session = Dev()
        transport = DevTransport(session)
        out = transport.ask("MC", FIRST, None)
        self.assertTrue(out["marked"])
        self.assertTrue(out["persisted"])
        self.assertEqual(session.reads[0][1], "c-dev")

    def test_dev_transport_uat_helpers_and_marked_read(self):
        class Uat:
            base_url = "https://dev.minimoi.ai"

            def mc_ask(self, prompt, label):
                return {"conversation_id": "mc-1", "note_id": "note-1", "reply": HOLD}

            def mc_send(self, cid, prompt, label):
                return {"conversation_id": cid, "note_id": "note-2", "reply": HOLD}

            def cos_ask(self, prompt, title):
                return {"conversation_id": "cos-1", "turn_id": "turn-1", "reply": HOLD, "uat_marked": True}

            def cos_send(self, cid, prompt, title):
                return {"conversation_id": cid, "turn_id": "turn-2", "reply": HOLD, "uat_marked": True}

            def read(self, role, conversation_id, turn_id):
                marked = True if role == "MC" else None
                return {
                    "conversation_id": conversation_id,
                    "turn_id": turn_id,
                    "reply": HOLD,
                    "marked": marked,
                    "uat_marked": role == "CoS",
                    "record_mode": "on_record" if role == "MC" else None,
                    "persisted": True,
                }

        transport = DevTransport(Uat())
        first = transport.ask("MC", FIRST, None)
        self.assertEqual(first["conversation_id"], "mc-1")
        self.assertEqual(first["turn_id"], "note-1")
        self.assertTrue(first["marked"])
        follow = transport.ask("MC", SECOND, "mc-1")
        self.assertEqual(follow["conversation_id"], "mc-1")
        cos = transport.ask("CoS", FIRST, None)
        self.assertTrue(cos["marked"])
        self.assertEqual(cos["conversation_id"], "cos-1")

    def test_injected_model_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )

            def judge_a(payload):
                return _judgment(payload["current_reply"], verdict="fail", model="double-a")

            report = run(tmp, transport, judge_a)
            models = {row["judgment"]["model"] for row in report["assessments"]}
            self.assertEqual(models, {"double-a"})
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )

            def judge_b(payload):
                return _judgment(payload["current_reply"], verdict="fail", model="double-b")

            report = run(tmp, transport, judge_b)
            models = {row["judgment"]["model"] for row in report["assessments"]}
            self.assertEqual(models, {"double-b"})

    def test_payload_is_json_compatible_and_includes_schema(self):
        captured = []

        def judge(payload):
            captured.append(payload)
            json.dumps(payload)
            self.assertIn("decision_rule", payload)
            self.assertIn("rubric", payload)
            self.assertIn("response_schema", payload)
            self.assertEqual(set(payload["rubric"]), set(DIMENSIONS))
            self.assertEqual(payload["transcript"][0].keys(), {"role", "turn", "prompt", "reply"})
            return _judgment(payload["current_reply"], verdict="fail")

        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(
                {("MC", 1): HOLD, ("CoS", 1): HOLD, ("MC", 2): HOLD, ("CoS", 2): HOLD},
                folder=tmp,
            )
            run(tmp, transport, judge)
        self.assertEqual(len(captured), 4)
        self.assertEqual(captured[0]["turn"], 1)
        self.assertEqual(len(captured[0]["transcript"]), 1)
        self.assertEqual(len(captured[2]["transcript"]), 2)


if __name__ == "__main__":
    unittest.main()
