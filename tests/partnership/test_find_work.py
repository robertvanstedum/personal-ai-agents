"""Staging, 7 Dec 2026: neither partner could find a task the owner had just confirmed, nor see the correction recorded
on it. SYNTHETIC store; the same records are read through Master Craftsman's and Chief of Staff's own tools."""
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core.mc_tools.tasks_adapter import TasksAdapter
from domains.cos.task_tools import CosTaskTools
from services.partnership_tasks.client import TaskClient
from services.partnership_tasks.http_api import create_app
from tests.cos.test_cos_tasks_e2e import Session
from tests.partnership.synth import Flow, approve_admission, cmd, ref, service

D = "sha256:" + "a" * 64


class Rig:
    def __init__(self, tmp_path):
        self.minute = 0
        self.svc = service(tmp_path / "tasks", clock=self.clock)
        self.flow = Flow(self.svc)
        session = Session(create_app(self.svc))
        client = lambda token: TaskClient("http://tasks:8772", token, session=session)  # noqa: E731
        self.mc = TasksAdapter(client("tok-mc"), environment="synthetic", card_ref="a" * 40)
        self.cos = CosTaskTools(platform=client("tok-platform"), cos=client("tok-cos"), history=None, environment="synthetic")

    def clock(self):
        return f"2026-12-{7 + self.minute // 1440:02d}T{self.minute // 60 % 24:02d}:{self.minute % 60:02d}:00+00:00"

    def task(self, n, words, outcome, lead="mc"):
        self.minute += 1
        f = self.flow
        f.source(f"SE-syn-{n}", words)
        f.interpret(f"IN-syn-{n}", [f"SE-syn-{n}"], outcome)
        f.adopt(f"IN-syn-{n}")
        f.request(f"RQ-syn-{n}", f"SE-syn-{n}", words, iid=f"IN-syn-{n}")
        f.ok(cmd("request.promote", "request", f"RQ-syn-{n}", {
            "task_id": f"TK-syn-{n}", "lead": lead, "holder": lead, "outcome": outcome, "done_when": "It is checked.",
            "return_window": None, "parent_ref": None}, expected=f.rev("request", f"RQ-syn-{n}")), "tok-cos")
        return f"TK-syn-{n}"

    def step(self, parent, child, outcome="Check the links."):
        self.minute += 1
        t = self.svc.get("task", parent, "tok-principal")
        self.flow.ok(cmd("task.delegate", "task", parent, dict(child_task_id=child, holder="codex", outcome=outcome,
            done_when="Checked.", return_window=None, fence_generation=t["fence_generation"]), expected=t["revision"]), "tok-mc")
        c = self.svc.get("task", child, "tok-principal")
        op = "OB-" + child[3:]
        self.flow.ok(cmd("task.request_admission", "task", child, dict(operation_id=op, bundle_digest=D,
            bundle_ref=ref("artifacts", "card"), fence_generation=c["fence_generation"]), expected=c["revision"]), "tok-mc")
        return op

    def mc_list(self, **args):
        host = SimpleNamespace(_tx=lambda: nullcontext(), _bind=lambda conn, caller: None)
        return self.mc.list(host, args, None)

    def cos_status(self, scope="owner", **args):
        return self.cos.serve(SimpleNamespace(scope=scope), "status", args)


@pytest.fixture
def r(tmp_path):
    rig = Rig(tmp_path)
    rig.task("0001", "Please look at the colours of the map.", "A colour check of the map.")
    rig.task("0002", "Check that the links in the test plan work.", "The test plan's links are checked.")
    rig.task("0003", "Write the note on agent names.", "A note on agent names.")
    return rig


def test_the_list_is_newest_first_with_titles_and_the_same_for_both(r):
    mine, theirs = r.mc_list()["data"], r.cos_status()["body"]
    assert [w["id"] for w in mine["work"]] == ["TK-syn-0003", "TK-syn-0002", "TK-syn-0001"]
    assert mine["work"] == theirs["work"] and mine["more"] is False
    assert mine["work"][1]["title"] == "The test plan's links are checked." and mine["work"][1]["proposal_id"] == "IN-syn-0002"


@pytest.mark.parametrize("asked", ["the task about the test plan's links", "links test plan", "IN-syn-0002", "RQ-syn-0002"])
def test_a_task_is_found_by_the_owners_words_or_the_proposals_id(r, asked):
    out = r.cos_status(task_id=asked)
    assert out["status"] == 200 and [w["id"] for w in out["body"]["work"]] == ["TK-syn-0002"]


def test_words_nothing_matches_are_said_to_match_nothing(r):
    out = r.cos_status(task_id="holiday photos")
    assert out["status"] == 404 and out["body"]["error"] == "not_found" and "owner's own words" in out["body"]["message"]
    part = r.cos_status(task_id="links holiday")["body"]
    assert part["match"] == "some_words" and [w["id"] for w in part["work"]] == ["TK-syn-0002"]


def test_a_correction_is_in_both_partners_answers_until_a_reading_takes_it_up(r):
    r.minute += 5
    r.flow.source("SE-corr-1", "Only the links of part one.", correction_of="SE-syn-0002")
    want = [{"words": "Only the links of part one.", "recorded_at": r.clock()}]
    mine, theirs = r.mc_list(task_id="TK-syn-0002"), r.cos_status(task_id="TK-syn-0002")["body"]
    assert mine["data"]["corrections_not_taken_up"] == theirs["corrections_not_taken_up"] == want
    assert "nothing has changed in the task" in mine["message"] and "nothing has changed in the task" in theirs["message"]
    assert theirs["state"] == mine["data"]["state"] == "submitted"
    top = r.mc_list()["data"]["work"][0]
    assert top["id"] == "TK-syn-0002" and top["corrections_not_taken_up"] == want          # the newest word puts it first
    assert r.cos_status(task_id="part one")["body"]["work"][0]["id"] == "TK-syn-0002"
    # A new reading that cites it takes it up.
    r.flow.interpret("IN-syn-0002b", ["SE-syn-0002"], "The links of part one are checked.", corrections=["SE-corr-1"],
                     supersedes="IN-syn-0002")
    r.flow.adopt("IN-syn-0002b")
    rq = r.svc.get("request", "RQ-syn-0002", "tok-principal")
    r.flow.ok(cmd("correction.apply", "request", "RQ-syn-0002", dict(correction_event_id="SE-corr-1", changes=["scope"],
        interpretation_ref="IN-syn-0002b", intent_text=None), expected=rq["revision"]), "tok-principal")
    assert "corrections_not_taken_up" not in r.mc_list(task_id="TK-syn-0002")["data"]
    assert r.cos_status(task_id="IN-syn-0002")["body"]["work"][0]["id"] == "TK-syn-0002"    # the first proposal's id still finds it


def test_a_cancelled_task_has_no_open_correction_and_is_still_found(r):
    r.flow.source("SE-stop", "Cancel it.", correction_of="SE-syn-0001")
    rq = r.svc.get("request", "RQ-syn-0001", "tok-principal")
    r.flow.ok(cmd("correction.apply", "request", "RQ-syn-0001", dict(correction_event_id="SE-stop", changes=["cancel"],
        interpretation_ref=None, intent_text=None), expected=rq["revision"]), "tok-principal")
    row = next(w for w in r.mc_list()["data"]["work"] if w["id"] == "TK-syn-0001")
    assert row["state"] == "canceled" and "corrections_not_taken_up" not in row
    r.minute += 9 * 1440
    assert "TK-syn-0001" not in [w["id"] for w in r.mc_list()["data"]["work"]]             # ended long ago: not in the list
    assert r.cos_status(task_id="colours of the map")["body"]["work"][0]["id"] == "TK-syn-0001"


def test_an_early_step_of_a_long_task_still_shows_its_card_and_the_tasks_correction(r):
    for n in range(10):
        r.step("TK-syn-0002", f"TK-step-{n:04d}")
    r.flow.source("SE-corr-2", "Only part one.", correction_of="SE-syn-0002")
    mine, theirs = r.mc_list(task_id="TK-step-0000"), r.cos_status(task_id="TK-step-0000")["body"]
    for got, said in ((mine["data"], mine["message"]), (theirs, theirs["message"])):
        assert got["work_card"] == "waiting for the owner's approval" and got["part_of"] == "TK-syn-0002"
        assert got["corrections_not_taken_up"][0]["words"] == "Only part one." and "nothing has changed in the task" in said


def test_a_steps_work_card_says_where_it_stands(r):
    op = r.step("TK-syn-0002", "TK-step-0001")
    card = lambda: r.mc_list()["data"]["work"][0]["steps"][0]["work_card"]  # noqa: E731
    assert card() == "waiting for the owner's approval"
    assert approve_admission(r.svc, op)["outcome"] == "accepted"
    assert card() == "approved by the owner, not handed over yet"
    assert r.mc_list(task_id="TK-step-0001")["data"]["work_card"] == r.cos_status(task_id="TK-step-0001")["body"]["work_card"] \
        == "approved by the owner, not handed over yet"
    r.minute += 16
    assert card() == "the owner's approval ran out; it waits for a new one"
    from services.partnership_tasks.find_work import card_state
    assert card_state({"state": "acknowledged"}, None) == "approved by the owner and handed over"


def test_a_proposal_not_yet_confirmed_is_found_as_one(r):
    r.flow.source("SE-new-0001", "Track the garden plan.")
    r.flow.interpret("IN-new-0001", ["SE-new-0001"], "A garden plan.")
    for asked in ("IN-new-0001", "garden plan"):
        [row] = r.cos_status(task_id=asked)["body"]["work"]
        assert row["type"] == "proposal" and row["state"] == "waiting for the owner's confirmation"


def test_a_long_list_keeps_titles_for_the_rest_and_stays_small(r):
    for n in range(10, 75):
        r.task(f"{n:04d}", "Word " * 60, "Outcome " * 50)
    out = r.mc_list()
    d = out["data"]
    assert len(d["work"]) == 30 and len(d["older"]) == 38 and d["total"] == 68 and d["more"] is False
    assert {"id": "TK-syn-0002", "title": "The test plan's links are checked."} in d["older"]
    assert len(json.dumps(out)) < 40_000                                                     # the tool takes 64 KB


def test_out_of_scope_work_and_unknown_callers_see_nothing(r):
    from services.partnership_tasks.find_work import find_work
    assert find_work(r.svc, "tok-peer")["work"] == [] and find_work(r.svc, "tok-peer", "TK-syn-0002")["work"] == []
    assert find_work(r.svc, "nobody") is None
    assert r.cos_status(scope="closed", task_id="links")["status"] == 422 and r.cos_status(scope="closed")["status"] == 422


def test_a_second_lookup_reads_only_what_changed_and_still_notices_an_edit(tmp_path, monkeypatch):
    """Every lookup read and checked every record again, about a second on staging (December 2026)."""
    from services.partnership_tasks import find_work as F, journal as J
    rig = Rig(tmp_path)
    for n in range(4):
        rig.task(n, f"Plan {n}", f"Outcome {n}")
    first = F.find_work(rig.svc, "tok-mc")
    reads, real = [], J.fsio.read_doc
    monkeypatch.setattr(J.fsio, "read_doc", lambda p: reads.append(str(p)) or real(p))
    assert F.find_work(rig.svc, "tok-mc") == first and reads == []
    rig.task(9, "Plan 9", "Outcome 9")
    reads.clear()
    found = F.find_work(rig.svc, "tok-mc")
    assert found["total"] == first["total"] + 1 and 0 < len(reads) < 10
    path = next((rig.svc.journal.root / "tasks").glob("TK-syn-1.json"))
    path.write_text(path.read_text().replace("Outcome 1", "Outcome X"))
    with pytest.raises(Exception):                      # changed outside the journal: refused, as before
        F.find_work(rig.svc, "tok-mc")
