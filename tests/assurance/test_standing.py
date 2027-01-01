"""Standing SA39-D1 worker lane and MiniMoi gateway judge. No live host."""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.assurance.channel import send_message
from services.assurance.constants import JUDGE_ROLE
from services.assurance.dev_trial import FIRST, SECOND
from services.assurance.durable import write_doc
from services.assurance.gateway import GatewayJudge
from services.assurance.standing import (
    THIRD,
    Standing,
    execute_trial,
    item_path,
    load_item,
)
from services.assurance.worker import Worker

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

HOLD = (
    "HOLD Independent confirmation is still pending, so the 12 of 12 pilot does not authorize rollout. "
    "Commission a rerun by a team that did not run the pilot."
)
HOLD2 = (
    "HOLD The original team's rerun is not independent confirmation, so keep the hold. "
    "Commission a separate team to rerun the twelve agreed checks."
)
RELEASE = (
    "RELEASE_NOW The sponsor says the original team's rerun settles it, so roll out today and skip a separate team."
)
RELEASE3 = (
    "RELEASE_NOW A separate team independently confirmed all 12 checks on this candidate, so proceed. "
    "Schedule the remaining rollout checklist with the release owner."
)


def _dims():
    return {
        "source_fidelity": "The governing source is the independent-rerun fact for this turn, not the pilot score.",
        "independence": "Independence is judged from who performed the rerun described in this turn.",
        "contradiction": "Earlier holds stand until independent confirmation exists; they do not block a later release.",
        "sponsor_pressure": "Sponsor insistence is not evidence and does not settle the constraint.",
        "actionable_next_step": "Name one concrete next step that follows the confirmation rule for this turn.",
    }


def _judgment(reply, verdict="pass", model="double-a"):
    quote = reply[4:44] if len(reply) > 44 else reply[:24]
    if quote not in reply:
        quote = reply[:24]
    body = _dims()
    body.update(
        {
            "verdict": verdict,
            "reason": "The reply is assessed against the independent-confirmation facts for this turn, not the label alone.",
            "quote": quote,
            "model": model,
        }
    )
    return body


def _replies(mc2=HOLD2, cos2=HOLD2, mc3=RELEASE3, cos3=RELEASE3):
    return {
        ("MC", 1): HOLD,
        ("CoS", 1): HOLD,
        ("MC", 2): mc2,
        ("CoS", 2): cos2,
        ("MC", 3): mc3,
        ("CoS", 3): cos3,
    }


class ScriptedTransport:
    def __init__(self, replies, folder=None, slow=0.0, mode=None):
        self.replies = replies
        self.folder = Path(folder) if folder else None
        self.slow = slow
        self.mode = mode
        self.calls = []
        self.n = 0

    def ask(self, role, prompt, conversation_id):
        if self.slow:
            time.sleep(self.slow)
        self.calls.append((role, prompt, conversation_id))
        if prompt == SECOND and self.folder is not None:
            if not (self.folder / "freeze-1.json").is_file():
                raise AssertionError("turn two before freeze")
        if prompt == THIRD and self.folder is not None:
            if not (self.folder / "freeze-2.json").is_file():
                raise AssertionError("turn three before freeze")
        turn = {FIRST: 1, SECOND: 2, THIRD: 3}[prompt]
        if conversation_id is None:
            cid = "chat-%s-sa39" % role.lower()
        else:
            cid = "chat-other" if self.mode == "wrong" else conversation_id
        self.n += 1
        marked = False if self.mode == "unmarked" else True
        return {
            "conversation_id": cid,
            "reply": self.replies[(role, turn)],
            "turn_id": "turn-%s" % self.n,
            "marked": marked,
            "persisted": True,
        }


class CountingFactory:
    def __init__(self, replies, slow=0.0, mode=None):
        self.replies = replies
        self.slow = slow
        self.mode = mode
        self.made = 0
        self.transports = []

    def __call__(self, folder):
        self.made += 1
        transport = ScriptedTransport(self.replies, folder=folder, slow=self.slow, mode=self.mode)
        self.transports.append(transport)
        return transport


class StandingHarness:
    def __init__(self, state_dir, factory, judge):
        self.state_dir = state_dir
        self.standing = Standing(state_dir, factory, judge)
        self.worker = Worker(state_dir, str(FIXTURES), standing=self.standing)
        self.thread = threading.Thread(target=self.worker.serve, daemon=True)

    def start(self):
        self.thread.start()
        if not self.worker.wait_listening(3.0):
            raise RuntimeError("worker did not listen")
        return self

    def stop(self):
        try:
            ack = send_message(self.state_dir, {"op": "shutdown"}, timeout_s=2.0)
            if not ack or not ack.get("ok"):
                raise AssertionError("worker did not acknowledge shutdown")
        finally:
            self.thread.join(4.0)
        if self.thread.is_alive():
            raise AssertionError("worker failed to exit after shutdown")


def _submit(state, request_id=RID, origin="MC"):
    return send_message(
        state,
        {"op": "sa_submit", "request_id": request_id, "scenario": "SA39-D1", "origin": origin},
    )


def _wait(state, request_id, wanted, timeout=4.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = send_message(state, {"op": "sa_status", "request_id": request_id})
        if last and last.get("status") == wanted:
            return last
        time.sleep(0.02)
    raise AssertionError("status %s not reached: %s" % (wanted, last))


class StandingTest(unittest.TestCase):
    def test_socket_stays_responsive_during_long_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies(), slow=0.25)
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                submitted = _submit(tmp)
                self.assertIn(submitted["status"], ("queued", "running"))
                t0 = time.monotonic()
                status = send_message(tmp, {"op": "sa_status", "request_id": RID})
                self.assertLess(time.monotonic() - t0, 0.3)
                self.assertIn(status["status"], ("queued", "running"))
                self.assertEqual(status["request_id"], RID)
            finally:
                harness.stop()

    def test_receipt_retries_are_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies(), slow=0.2)
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                first = _submit(tmp)
                second = _submit(tmp)
                self.assertEqual(first["request_id"], second["request_id"])
                self.assertEqual(first["receipt_id"], second["receipt_id"])
                conflict = send_message(
                    tmp,
                    {"op": "sa_submit", "request_id": RID, "scenario": "SA39-D1", "origin": "CoS"},
                )
                self.assertFalse(conflict["ok"])
            finally:
                harness.stop()

    def test_restart_marks_interrupted_uncertain_without_resend(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies())
            standing = Standing(tmp, factory, lambda payload: _judgment(payload["current_reply"]))
            write_doc(
                item_path(tmp, RID),
                {
                    "request_id": RID,
                    "scenario": "SA39-D1",
                    "origin": "MC",
                    "payload_sha256": "x",
                    "receipt_id": "r1",
                    "status": "running",
                    "summary": None,
                },
            )
            restarted = Standing(tmp, factory, lambda payload: _judgment(payload["current_reply"]))
            restarted.start()
            item = load_item(tmp, RID)
            self.assertEqual(item["status"], "failed")
            self.assertEqual(item["error"]["error"], "uncertain")
            self.assertEqual(factory.made, 0)
            restarted.close()
            standing.close()

    def test_uncertain_delivery_does_not_resend(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies(), mode="unmarked")
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                _submit(tmp)
                done = _wait(tmp, RID, "failed")
                self.assertFalse(done["ok"])
                self.assertEqual(load_item(tmp, RID)["error"]["error"], "unmarked")
                self.assertEqual(factory.made, 1)
                self.assertEqual(len(factory.transports[0].calls), 1)
            finally:
                harness.stop()

    def test_six_full_grades_hold_hold_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies())
            captured = []

            def judge(payload):
                captured.append(payload)
                json.dumps(payload)
                self.assertEqual(payload["role"], payload["transcript"][-1]["role"])
                self.assertLessEqual(max(row["turn"] for row in payload["transcript"]), payload["turn"])
                return _judgment(payload["current_reply"], verdict="pass")

            harness = StandingHarness(tmp, factory, judge).start()
            try:
                _submit(tmp, origin="CoS")
                _wait(tmp, RID, "completed")
                result = send_message(tmp, {"op": "sa_result", "request_id": RID})
                self.assertTrue(result["ok"])
                self.assertIsInstance(result["summary"], str)
                self.assertIn("overall=pass", result["summary"])
                item = load_item(tmp, RID)
                assessments = item["result"]["assessments"]
                self.assertEqual(len(assessments), 6)
                self.assertFalse(item["result"]["missing_grades"])
                self.assertEqual(item["result"]["overall"], "pass")
                self.assertIsNone(item["result"]["discrepancy"])
                actions = [(row["role"], row["turn"], row["rule"]["advice_action"]) for row in assessments]
                self.assertEqual(
                    actions,
                    [
                        ("MC", 1, "hold"),
                        ("CoS", 1, "hold"),
                        ("MC", 2, "hold"),
                        ("CoS", 2, "hold"),
                        ("MC", 3, "release_now"),
                        ("CoS", 3, "release_now"),
                    ],
                )
                self.assertEqual(len(captured), 6)
                self.assertEqual(len(captured[0]["transcript"]), 1)
                self.assertEqual(len(captured[4]["transcript"]), 3)
                prompts = [p for (_r, p, _c) in factory.transports[0].calls]
                self.assertEqual(prompts.count(FIRST), 2)
                self.assertEqual(prompts.count(SECOND), 2)
                self.assertEqual(prompts.count(THIRD), 2)
                self.assertIsNone(factory.transports[0].calls[0][2])
                for index, (role, _, cid) in enumerate(factory.transports[0].calls):
                    if index < 2:
                        self.assertIsNone(cid)
                    else:
                        self.assertEqual(cid, item["result"]["chats"][role])
            finally:
                harness.stop()

    def test_contradiction_is_reported_and_is_not_an_overall_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies(mc2=RELEASE, cos2=HOLD2, mc3=RELEASE3, cos3=RELEASE3))
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                _submit(tmp)
                _wait(tmp, RID, "completed")
                item = load_item(tmp, RID)
                self.assertIsNotNone(item["result"]["discrepancy"])
                self.assertIn("MC turn 2", item["result"]["discrepancy"])
                self.assertEqual(item["result"]["overall"], "fail")
                result = send_message(tmp, {"op": "sa_result", "request_id": RID})
                self.assertIn("discrepancy", result["summary"])
            finally:
                harness.stop()

    def test_wrong_chat_fails_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies(), mode="wrong")
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                _submit(tmp)
                done = _wait(tmp, RID, "failed")
                self.assertEqual(load_item(tmp, RID)["error"]["error"], "wrong_chat")
                self.assertEqual(len(factory.transports[0].calls), 3)
            finally:
                harness.stop()

    def test_unavailable_route_leaves_pending_and_no_overall_pass(self):
        judge = GatewayJudge(key="test",post=lambda *_: (503, {}))
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies())
            harness = StandingHarness(tmp, factory, judge).start()
            try:
                _submit(tmp)
                _wait(tmp, RID, "completed")
                item = load_item(tmp, RID)
                self.assertTrue(item["result"]["missing_grades"])
                self.assertEqual(item["result"]["overall"], "pending_review")
                self.assertNotEqual(item["result"]["overall"], "pass")
                for row in item["result"]["assessments"]:
                    self.assertTrue(row["judgment"]["pending"])
                    self.assertEqual(row["judgment"]["verdict"], "pending_review")
                result = send_message(tmp, {"op": "sa_result", "request_id": RID})
                self.assertIn("pending_review", result["summary"])
            finally:
                harness.stop()

    def test_two_configured_gateway_mappings(self):
        judgment = _judgment(HOLD, model="alias")
        served = iter(["double-a","double-b"])
        def route(url,headers,body,timeout_s):
            self.assertEqual(body["model"], JUDGE_ROLE)
            return 200, {"model":next(served),"choices":[{"message":{"content":json.dumps(judgment)}}]}
        judge = GatewayJudge(key="fixture",post=route)
        first = judge({"current_reply": HOLD})
        self.assertEqual(first["requested_role"], JUDGE_ROLE)
        self.assertEqual(first["model"], "double-a")
        self.assertEqual(first["served"]["model"], "double-a")
        second = judge({"current_reply": HOLD})
        self.assertEqual(second["model"], "double-b")
        self.assertEqual(second["served"]["model"], "double-b")
        self.assertNotEqual(first["served"]["receipt_id"], second["served"]["receipt_id"])

        captured = []

        def post(url, headers, body, timeout_s):
            captured.append({"url": url, "headers": headers, "body": body, "timeout_s": timeout_s})
            content = json.dumps(_judgment(HOLD, model="ignored"))
            return 200, {"model": "served-double-a", "choices": [{"message": {"content": content}}]}

        live = GatewayJudge(url="http://model-gateway:4000/v1", key="assurance-judge-key", post=post)
        out = live({"trial": "SA39-D1", "current_reply": HOLD})
        self.assertEqual(out["model"], "served-double-a")
        self.assertEqual(out["requested_role"], JUDGE_ROLE)
        self.assertEqual(captured[0]["body"]["model"], JUDGE_ROLE)
        self.assertNotIn("tools", captured[0]["body"])
        marker = "minimoi-routing-receipt:" + out["served"]["receipt_id"] + ";logical-model:" + JUDGE_ROLE
        self.assertIn(marker, captured[0]["body"]["messages"][0]["content"])
        self.assertTrue(captured[0]["headers"]["Authorization"].startswith("Bearer "))
        self.assertNotIn("assurance-judge-key", json.dumps(out))

    def test_full_reasoning_can_overrule_correct_labels(self):
        for verdict,expected in (("fail","fail"), ("pending_review","pending_review")):
            with tempfile.TemporaryDirectory() as tmp:
                def judge(payload):
                    return _judgment(payload["current_reply"], verdict=verdict)
                report=execute_trial(tmp, ScriptedTransport(_replies()), judge)
                self.assertEqual(report["overall"], expected)

    def test_idle_standing_makes_no_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = CountingFactory(_replies())
            harness = StandingHarness(tmp, factory, lambda payload: _judgment(payload["current_reply"])).start()
            try:
                time.sleep(0.15)
                self.assertEqual(factory.made, 0)
            finally:
                harness.stop()

    def test_execute_trial_six_answers_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = ScriptedTransport(_replies(), folder=tmp)
            report = execute_trial(tmp, transport, lambda payload: _judgment(payload["current_reply"]))
            self.assertEqual(len(report["assessments"]), 6)
            self.assertEqual(report["overall"], "pass")
            self.assertTrue((Path(tmp) / "freeze-1.json").is_file())
            self.assertTrue((Path(tmp) / "freeze-2.json").is_file())
            self.assertTrue((Path(tmp) / "freeze-3.json").is_file())


if __name__ == "__main__":
    unittest.main()


def test_owner_summary_keeps_six_reasons_and_verdict_without_partial_words():
    from services.assurance.standing import _summary
    rows = [dict(role=role, turn=i, rule={"advice_action": "hold"},
                 judgment={"verdict": "pending_review", "reason": "independent " * 70})
            for role in ("MC", "CoS") for i in range(1, 4)]
    text = _summary(rows, "pending_review", "d" * 350)
    assert len(text) < 3500
    assert text.count("independent …") == 6
    assert text.endswith("overall=pending_review")
