"""PR #955 cases. Local cards, ledger and synthetic owner only, no dispatch to listeners."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.agent_requests import ledger
from core.mc_tools.tasks_adapter import TasksAdapter
from domains.cos.task_tools import CosTaskTools
from minimoi_portal import cos_progress
from minimoi_portal.guild_ui import agent_ask, conversations, handoff_continuity as hc, saved_handoff as cards
from floor_db_helpers import floor_db  # noqa: F401


CID = "c-1234567890ab"
OWNER = "synthetic"
QUESTION = "Why was Kafka deferred?"


@pytest.fixture
def trial(tmp_path, monkeypatch):
    fence = tmp_path / "fence"
    fence.touch()
    for name, value in dict(MINIMOI_HANDOFF_13="1", MINIMOI_HANDOFF_FENCE=str(fence),
                            MINIMOI_MC_TOOLS_PRINCIPAL=OWNER, MINIMOI_CARD_READS="1",
                            MINIMOI_ENV="staging", MINIMOI_ROLE="standby", COS_STORE_ENVIRONMENT="dev",
                            PARTNERSHIP_ENVIRONMENT="dev", MINIMOI_MC_TOOLS_ENV="dev",
                            BASE_URL="https://dev.minimoi.ai").items():
        monkeypatch.setenv(name, value)
    svc = agent_ask.AskService(str(tmp_path / "ledger"))
    tasks = SimpleNamespace(env="dev")
    rows = [dict(id=1, author_kind="owner", who=OWNER, record_mode="on_record", text=QUESTION)]

    def earlier(*args):
        return rows

    def act(code, op="preview", ticket=""):
        return cards.action(svc, tasks, OWNER, CID, code, op, "session", ticket, earlier=earlier)

    def send(code):
        ticket = act(code)["ticket"]
        assert act(code, "rendered", ticket)["state"] == "ready"
        result = act(code, "approve", ticket)
        assert result["state"] == "recorded"
        return result["request_id"]

    def propose(turn, words, recipient):
        return cards.proposal(svc, tasks, OWNER, CID, turn, words, [recipient], "answer", earlier=earlier)["id"]

    rid = send(propose("n1", "Ask Codex that question.", "codex"))
    ledger.receipt(svc.root, rid, "codex")

    def clarify():
        ledger.needs_you(svc.root, rid, "codex", "Which environment?")
        event = ledger.load(svc.root, rid)["needs_you"]["event_id"]
        return send(hc.reply_draft(svc, OWNER, CID, rid, event, "Staging only"))

    return SimpleNamespace(svc=svc, root=svc.root, rid=rid, act=act, send=send, propose=propose,
                           rows=rows, clarify=clarify)


def test_pr955_01_only_open_request_keeps_refreshing(trial, floor_db):
    floor = floor_db.store()
    def sync():
        return trial.svc.sync({"id": CID}, floor)
    ledger.needs_you(trial.root, trial.rid, "codex", "Which environment?")
    first = sync()
    assert first["custody"][0]["question_id"]
    assert first["outstanding"] == 1
    child = trial.send(hc.reply_draft(trial.svc, OWNER, CID, trial.rid,
                                      first["custody"][0]["question_id"], "Staging only"))
    ledger.result(trial.root, child, "codex", "Clarification received.")
    assert sync()["outstanding"] == 1
    ledger.result(trial.root, trial.rid, "codex", "Direct delivery suffices.")
    for _ in range(2):
        final = sync()
        assert final["outstanding"] == 0
        assert sum("Direct delivery suffices." in n["text"] for n in final["notes"]) == 1


def test_pr955_02_progress_by_id_matches_list(trial, monkeypatch):
    config = dict(agent_asks=trial.svc, services=object())
    chats = SimpleNamespace(get=lambda *a, **k: dict(id=CID, principal=OWNER))
    monkeypatch.setattr(conversations, "conversations_of", lambda _: chats)
    trial.clarify()
    for expected in ("reply recorded", "needs owner", "returned"):
        item = cos_progress.lookup(config, OWNER, trial.rid)
        recent = next(r for r in cos_progress.recent(config, OWNER) if r["id"] == trial.rid)
        assert item["state"] == recent["state"] == expected
        assert cos_progress.lookup(config, "someone-else", trial.rid) is None
        if expected == "reply recorded":
            ledger.needs_you(trial.root, trial.rid, "codex", "What deadline?")
        elif expected == "needs owner":
            ledger.result(trial.root, trial.rid, "codex", "Complete.")


def test_pr955_03_clarification_reaches_next_recipient(trial):
    child = trial.clarify()
    ledger.result(trial.root, child, "codex", "Direct delivery suffices.")
    code = trial.propose("n2", "What about Claude Code?", "claude-code")
    text = trial.act(code)["binding"]["text"]
    assert text.startswith(QUESTION) and "Direct delivery suffices." in text
    assert text.count("Staging only") == 1
    sent = ledger.load(trial.root, trial.send(code))["request"]
    assert sent["to"] == "claude-code" and sent["action"] == text


def test_pr955_04_expired_recovery_can_be_previewed_again(trial, monkeypatch):
    ledger.result(trial.root, trial.rid, "codex", "Acknowledged.")
    def retry():
        return hc.recover_draft(trial.svc, OWNER, CID, trial.rid)
    old = retry()
    preview = trial.act(old)
    expires = preview["binding"]["expires"]
    assert trial.act(old, "rendered", preview["ticket"])["state"] == "ready"
    monkeypatch.setattr(hc.time, "time", lambda: expires)
    fresh = retry()
    assert fresh != old and retry() == fresh
    assert cards.pending(trial.svc, CID, OWNER) == [fresh]
    assert trial.act(fresh)["binding"]["text"] == QUESTION
    with pytest.raises(ValueError):
        trial.act(old)
    with pytest.raises(ValueError):
        trial.act(old, "approve", preview["ticket"])
    assert len(ledger.for_conversation(trial.root, CID)) == 1


def test_pr955_05_identical_planning_scope(trial, monkeypatch):
    iid = "INIT-2026-0024"
    data = dict(initiative_id=iid, metadata={"source": "staging snapshot"})
    client = SimpleNamespace(planning_initiatives=lambda *a, **k: data)
    host = MagicMock()
    monkeypatch.setattr("core.minimoi_actions.receipts._cursor", lambda _: nullcontext(MagicMock()))
    binding = SimpleNamespace(origin="owner", scope="owner")
    for env, enabled in (("dev", "1"), ("prod", "1"), ("dev", "0")):
        monkeypatch.setenv("MINIMOI_HANDOFF_13", enabled)
        mc = TasksAdapter.planning_read(SimpleNamespace(client=client, env=env, scope="personal"),
                                        host, {"initiative_id": iid}, None)["data"]
        cos = CosTaskTools._planning(SimpleNamespace(cos=client, environment=env, scope="personal"),
                                     binding, "planning_read", {"planning_id": iid})["body"]
        assert ("decision_excerpt" in mc) == (env == "dev" and enabled == "1")
        for key in ("decision_excerpt", "record_limit"):
            assert mc.get(key) == cos.get(key) and key not in data


def test_pr955_01_cancel_stops_refresh(trial, floor_db):
    ledger.needs_you(trial.root, trial.rid, "codex", "Which environment?")
    ledger.cancel(trial.root, trial.rid, "mc")
    assert trial.svc.sync({"id": CID}, floor_db.store())["outstanding"] == 0


def test_pr955_03_update_invalidates_previous_preview(trial):
    code = trial.propose("n2", "What about Claude Code?", "claude-code")
    assert trial.act(code)["binding"]["text"] == QUESTION
    trial.act(code, "cancel")
    trial.clarify()
    second = trial.propose("n3", "What about Claude Code?", "claude-code")
    assert "Staging only" in trial.act(second)["binding"]["text"]
    assert hc.carried_context(trial.root, CID, QUESTION, "claude-code", source_note=2) == ("", False)
    assert hc.carried_context(trial.root, CID, QUESTION, "codex", source_note=1) == ("", False)
    ledger.result(trial.root, trial.rid, "codex", "A new report arrived.")
    with pytest.raises(ValueError):
        trial.act(second)


def test_pr955_03_large_report_never_discards_clarification(trial, monkeypatch):
    child = trial.clarify()
    ledger.result(trial.root, child, "codex", "Direct delivery. " * 40)
    monkeypatch.setattr(ledger, "ACTION_MAX", 300)
    code = trial.propose("n2", "What about Claude Code?", "claude-code")
    b = trial.act(code)["binding"]
    assert b["context_omitted"] and "Staging only" in b["text"]


def test_pr955_03_unconfirmed_reply_stays_private(trial):
    ledger.needs_you(trial.root, trial.rid, "codex", "Which environment?")
    event = ledger.load(trial.root, trial.rid)["needs_you"]["event_id"]
    draft = hc.reply_draft(trial.svc, OWNER, CID, trial.rid, event, "Unapproved")
    trial.act(draft, "cancel")
    block, omitted = hc.carried_context(trial.root, CID, QUESTION, "claude-code", source_note=1)
    assert not block and not omitted


def test_pr955_05_scheduler_needs_no_mc_authority(trial, monkeypatch):
    monkeypatch.delenv("MINIMOI_CARD_READS")
    monkeypatch.delenv("MINIMOI_MC_TOOLS_ENV")
    iid = "INIT-2026-0024"
    data = dict(initiative_id=iid, metadata={"source": "staging snapshot"})
    client = SimpleNamespace(planning_initiatives=lambda *a, **k: data)
    tools = SimpleNamespace(cos=client, environment="dev", scope="personal")
    binding = SimpleNamespace(origin="owner", scope="owner")
    def read():
        return CosTaskTools._planning(tools, binding, "planning_read", {"planning_id": iid})["body"]
    assert "decision_excerpt" in read()
    for name in ("MINIMOI_ENV", "MINIMOI_ROLE", "COS_STORE_ENVIRONMENT", "PARTNERSHIP_ENVIRONMENT", "BASE_URL"):
        with monkeypatch.context() as patch:
            patch.delenv(name)
            assert "decision_excerpt" not in read()
    monkeypatch.delenv("MINIMOI_HANDOFF_13")
    assert "decision_excerpt" not in read() and "record_limit" not in read()
