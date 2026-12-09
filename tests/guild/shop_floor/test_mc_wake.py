"""MC speaks up when handed-off work ends (mc_wake.py; chain breaks 5 and 11, 9 Dec).

The real portal mount, floor store, conversations, ledger gate, run_mc_turn and _voiced_turn, with a fake runtime behind
the real OpenClaw adapter and a stand-in turn ledger. No network, no model call."""
from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace

import pytest

from core import agent_requests as ar
from minimoi_portal.guild_ui import mc_wake
from minimoi_portal.guild_ui.agent_ask import AskService
from minimoi_portal.guild_ui.jobs import JobStore, result_request_id

from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored  # noqa: F401  (pytest fixtures)
from test_mc_turns import FakeRuntime, _keep, _openclaw, _turn_on
from test_mc_turn_ledger_routes import FakeLedger, _ledger_on, owner

NOW = time.time()


@pytest.fixture
def wake(floored, monkeypatch, tmp_path):
    runtime = FakeRuntime()
    services = _turn_on(floored, _openclaw(runtime))
    ledger = FakeLedger()
    _ledger_on(floored, ledger)
    client, token = owner(floored)
    principal = _keep(client, token, "first")["who"]
    if not getattr(getattr(services, "store", None), "folder", None):
        services.store.folder = str(tmp_path)
    mount = floored.app.extensions["guild_ui_next"]
    mount["feature_environ"] = {**mount["feature_environ"], mc_wake.FLAG: "1"}
    asks = AskService(str(tmp_path / "agent_requests"))
    asks.link_base = mount.get("url_prefix")
    mount["agent_asks"] = asks
    jobs = SimpleNamespace(store=JobStore(str(tmp_path / "jobstore")))
    mount["jobs"] = jobs
    from minimoi_portal.guild_ui.conversations import conversations_of
    conv, _ = conversations_of(services).create(principal, key="wake-test")
    floor = services.floor.for_floor(conv["notes_floor"])
    binds = []

    def recording_binder(*a, **kw):                  # any tool binding would be recorded here
        from minimoi_portal.guild_ui.mc_tools_wiring import NO_BINDING
        binds.append(kw)
        return NO_BINDING
    monkeypatch.setattr("minimoi_portal.guild_ui.mc_tools_wiring.binder", recording_binder)
    return SimpleNamespace(app=floored.app, mount=mount, services=services, runtime=runtime, ledger=ledger,
                           principal=principal, conv=conv, floor=floor, asks=asks, jobs=jobs, binds=binds)


def _waker(w, now=NOW):
    return mc_wake.Waker(app=w.app, mount=w.mount, services=w.services, clock=lambda: now)


def _jid():
    return "j-" + uuid.uuid4().hex[:16]        # unique: the dispatch guard (DISPATCHED) is process-wide


def _job(w, jid=None, state="completed", agent="claude-code", ended=NOW - 60, **extra):
    from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
    jid = jid or _jid()
    job = {"id": jid, "conversation_id": w.conv["id"], "principal": w.principal, "note_id": "n-1", "state": state,
           "agent": agent, "scope": "build", "title": "Fix the login page", "created_at": ended - 600,
           "t_" + state: ended, "finished_at": ended, "error_class": None,
           "result_detail": {"branch": "claude/login", "commit": "0123456789abcdef", "pr_url": "https://github.com/x/y/pull/9"},
           **extra}
    w.jobs.store.create(job)
    if state == "completed":
        w.floor.add_note(result_request_id(jid), "Found the bug in auth.py and fixed it.", MASTER_CRAFTSMAN)
    return job


def _request(w, rid=None, text="Review: two risks, see section 2."):
    rid = rid or "r-" + uuid.uuid4().hex[:20]
    ar.create_request(w.asks.root, request_id=rid, frm="mc", to="claude-code", action="Review the design",
                      conversation_id=w.conv["id"])
    ar.result(w.asks.root, rid, "claude-code", text)
    return rid


def _prompt(w, i=0):
    return json.dumps(w.runtime.sent[i]["body"])


# ── one wake per finished item ──────────────────────────────────────────────────────────────────────

def test_a_finished_job_wakes_mc_once_with_a_platform_note_and_no_tools(wake):
    job = _job(wake)
    assert _waker(wake).run_once() == "woken"
    assert len(wake.runtime.sent) == 1
    prompt = _prompt(wake)
    assert "work you handed off has ended" in prompt and "NO tools" in prompt
    assert "claude/login" in prompt and "pull/9" in prompt and "Found the bug in auth.py" in prompt
    note = wake.floor.get_note(mc_wake.note_id_for(f"job:{job['id']}:completed"))
    assert note["author_kind"] == "platform" and note["who"] == "guild_platform"
    assert note["text"].startswith("Platform notice, not from the owner: Claude Code's build job")
    assert [s for s, _ in wake.ledger.finished] == ["answered"]
    assert wake.binds == []                           # the binder was never asked: NO_BINDING, no tools
    # A second pass: nothing new (and MC's own reply is not a job or request end, so it never wakes anything).
    assert _waker(wake).run_once() == "idle" and len(wake.runtime.sent) == 1


def test_a_returned_report_wakes_mc_once(wake):
    rid = _request(wake)
    now = time.time()
    assert _waker(wake, now).run_once() == "woken"
    assert len(wake.runtime.sent) == 1
    prompt = _prompt(wake)
    assert f"returned its report on request {rid}" in prompt and "two risks" in prompt
    assert f"/api/v1/conversations/{wake.conv['id']}/agent-requests/{rid}/report" in prompt
    doc = ar.load(wake.asks.root, rid)
    key = f"req:{rid}:{[e for e in doc['events'] if e['kind'] == 'result'][0]['event_id']}"
    note = wake.floor.get_note(mc_wake.note_id_for(key))
    assert note["author_kind"] == "platform" and "Open the whole report" in note["text"]
    assert wake.binds == []
    assert _waker(wake, now + 30).run_once() == "idle" and len(wake.runtime.sent) == 1


def test_a_report_named_in_an_earlier_wake_turn_is_not_woken_again(wake):
    # The job's wake turn carries the finished-handoffs line (handoff_status) naming the report too; once MC's answer is
    # kept that report counts as told, so it gets no second turn of its own.
    _job(wake)
    rid = _request(wake)
    now = time.time()
    assert _waker(wake, now).run_once() == "woken"
    assert f"returned a report on {rid}" in _prompt(wake)
    assert _waker(wake, now).run_once() == "idle"
    assert len(wake.runtime.sent) == 1


def test_one_wake_turn_per_pass(wake):
    _job(wake)
    _job(wake, ended=NOW - 30)
    assert _waker(wake).run_once() == "woken" and len(wake.runtime.sent) == 1
    assert _waker(wake).run_once() == "woken" and len(wake.runtime.sent) == 2
    assert _waker(wake).run_once() == "idle"


# ── waits, skips and limits ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("result", ["busy", "paused", "queue_pending"])
def test_a_turn_in_flight_makes_the_wake_wait_for_a_later_pass(wake, result):
    job = _job(wake)
    wake.ledger.result = result
    assert _waker(wake).run_once() == "wait"
    assert wake.runtime.sent == []
    assert wake.floor.get_note(mc_wake.note_id_for(f"job:{job['id']}:completed")) is None
    wake.ledger.result = "claimed"
    assert _waker(wake).run_once() == "woken" and len(wake.runtime.sent) == 1


def test_switch_off_does_nothing(wake, tmp_path):
    _job(wake)
    wake.mount["feature_environ"] = {k: v for k, v in wake.mount["feature_environ"].items() if k != mc_wake.FLAG}
    waker = _waker(wake)
    assert waker.run_once() == "off"
    assert wake.runtime.sent == [] and wake.ledger.events == []
    import os
    assert not os.path.exists(waker.woken.path)
    assert mc_wake.attach(wake.app, "guild_ui_next", wake.services) is None


def test_the_ledger_off_starts_nothing(wake):
    _job(wake)
    _ledger_on(SimpleNamespace(app=wake.app), wake.ledger, on=False)
    wake.mount["feature_environ"] = {**wake.mount["feature_environ"], mc_wake.FLAG: "1"}
    assert _waker(wake).run_once() == "ledger_off" and wake.runtime.sent == []


def test_old_items_are_skipped(wake):
    _job(wake, ended=NOW - mc_wake.WINDOW_S - 60)
    assert _waker(wake).run_once() == "idle" and wake.runtime.sent == []


def test_daily_cap(wake):
    for i in range(mc_wake.DAILY_MAX + 1):
        _job(wake, ended=NOW - 600 + i)
    for _ in range(mc_wake.DAILY_MAX):
        assert _waker(wake).run_once() == "woken"
    assert _waker(wake).run_once() == "capped"
    assert len(wake.runtime.sent) == mc_wake.DAILY_MAX
    assert _waker(wake, NOW + 86400).run_once() == "idle"      # the eleventh is a day old by tomorrow: skipped, not queued


def test_reserve_counts_once_and_caps(tmp_path):
    woken = mc_wake.Woken(str(tmp_path))
    assert woken.reserve("a", NOW) and not woken.reserve("a", NOW)
    for i in range(mc_wake.DAILY_MAX - 1):
        assert woken.reserve(f"k{i}", NOW)
    assert not woken.reserve("late", NOW) and woken.spent_today(NOW) == mc_wake.DAILY_MAX
    assert woken.spent_today(NOW + 86400) == 0 and woken.reserve("late", NOW + 86400)


def test_owner_stops_mc_own_jobs_and_told_reports_are_not_news(wake):
    _job(wake, state="stopped", stop_reason="owner", stop_outcome="confirmed")
    _job(wake, agent="mc-agent")
    rid = _request(wake)
    doc = ar.load(wake.asks.root, rid)
    from minimoi_portal.guild_ui.handoff_status import mark_seen
    mark_seen(wake.asks.root, [e["event_id"] for e in doc["events"] if e["kind"] == "result"])
    assert _waker(wake, time.time()).run_once() == "idle" and wake.runtime.sent == []


def test_a_deadline_stop_and_a_failure_are_news(wake):
    _job(wake, state="stopped", stop_reason="deadline", stop_outcome="confirmed")
    _job(wake, state="failed", error_class="relay_unreachable")
    assert _waker(wake).run_once() == "woken" and _waker(wake).run_once() == "woken"
    prompts = _prompt(wake, 0) + _prompt(wake, 1)
    assert "stopped at its time limit" in prompts and "the relay could not be reached" in prompts


def test_an_archived_conversation_is_skipped_for_good(wake):
    from minimoi_portal.guild_ui.conversations import conversations_of
    _job(wake)
    conversations_of(wake.services).set_archived(wake.conv["id"], wake.principal, True)
    assert _waker(wake).run_once() == "idle" and wake.runtime.sent == [] and wake.ledger.events == []


def test_mc_overstating_gets_the_platform_line_beside_it(wake):
    from test_mc_turns import Resp
    wake.runtime.answer = lambda body, headers: Resp(200, json.dumps({
        "id": "x", "object": "chat.completion", "model": "openclaw/mc-agent",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "Done. I've started the next build."},
                     "finish_reason": "stop"}], "usage": {}}), {"X-MC-Correlation-Id": headers.get("X-MC-Correlation-Id")})
    job = _job(wake)
    assert _waker(wake).run_once() == "woken"
    said = wake.floor.get_note(mc_wake.note_id_for(f"job:{job['id']}:completed") + "-said")
    assert said is not None and said["author_kind"] == "platform" and "Nothing was started" in said["text"]


# ── the no-tools rule holds in a worker ─────────────────────────────────────────────────────────────

def test_tool_binder_gives_no_binding_in_a_worker_while_a_platform_outcome_is_set(wake):
    from flask import g
    from minimoi_portal.guild_ui import _worker_config, api
    from minimoi_portal.guild_ui.mc_tools_wiring import NO_BINDING
    with wake.app.app_context(), _worker_config(wake.app, wake.mount):
        api._tool_binder(wake.services, None, wake.conv, wake.principal, "n-1")
        assert len(wake.binds) == 1                    # control: an ordinary worker turn does ask the binder
        g.mc_platform_outcome = object()
        try:
            assert api._tool_binder(wake.services, None, wake.conv, wake.principal, "n-2") is NO_BINDING
        finally:
            g.mc_platform_outcome = None
        assert len(wake.binds) == 1
