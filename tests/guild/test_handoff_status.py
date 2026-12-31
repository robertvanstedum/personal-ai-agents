"""#585: at the start of MC's turn, the handoffs MC proposed that finished since Robert last spoke, in one line. Files
only; a finish is told once, and only after MC's answer is confirmed (``TurnState.mark``)."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from core import agent_requests as ar
from minimoi_portal.guild_ui import agent_ask, handoff_status as hs

HERE, THERE = "c-aaaaaaaaaaaa", "c-bbbbbbbbbbbb"


def ask(root, seed, *, frm="mc", to="claude-code", conversation=HERE):
    return ar.create_request(root, request_id=ar.request_id_for(seed), frm=frm, to=to, action=f"do {seed}",
                             conversation_id=conversation, origin="owner_message_via_mc" if frm == "mc" else "agent")[0]["request_id"]


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "agent_requests")


def test_nothing_finished_says_nothing(root):
    ask(root, "open")
    assert hs.line(root, conversation_id=HERE) == ("", [])


def test_a_finished_handoff_is_one_line_across_conversations_without_its_content(root):
    done = ask(root, "done", conversation=THERE)
    gone = ask(root, "gone", to="codex")
    still = ask(root, "still")
    ar.result(root, done, "claude-code", "SECRET REPORT TEXT")
    ar.cancel(root, gone, "mc")
    ar.receipt(root, still, "claude-code")
    text, ids = hs.line(root, conversation_id=HERE)
    finished = text.splitlines()[1]
    assert finished.startswith("Finished: ") and finished.count(";") == 1
    assert f"Claude Code returned a report on {done}" in finished and f"ANOTHER conversation, not this one: conversation {THERE}" in finished
    assert text.endswith(hs.ELSEWHERE)
    assert f"Codex was cancelled on {gone}" in finished and "this conversation" in finished
    assert "Still open, with activity in the last 3 days: 1." in finished
    assert "SECRET" not in text and "do done" not in text                     # ids and outcomes only, never the report
    assert len(ids) == 2


def test_only_mcs_own_handoffs_count(root):
    other = ask(root, "theirs", frm="codex")
    ar.result(root, other, "claude-code", "report")
    assert hs.line(root, conversation_id=HERE) == ("", [])


def test_told_once_after_mark_and_old_finishes_are_history(root):
    rid = ask(root, "done")
    ar.result(root, rid, "claude-code", "report")
    text, ids = hs.line(root)
    assert text and hs.line(root)[1] == ids                                   # building the line alone consumes nothing
    hs.mark_seen(root, ids)
    assert hs.line(root) == ("", [])
    rid2 = ask(root, "later")
    ar.result(root, rid2, "claude-code", "report")
    assert hs.line(root, now=time.time() + hs.WINDOW_S + 60) == ("", [])        # older than the window: not news


def test_more_than_named_max_are_counted_and_named_next_turn(root):
    for n in range(hs.NAMED_MAX + 2):
        ar.result(root, ask(root, f"r{n}"), "claude-code", "report")
    text, ids = hs.line(root)
    assert "and 2 more" in text and len(ids) == hs.NAMED_MAX
    hs.mark_seen(root, ids)
    text, ids = hs.line(root)
    assert len(ids) == 2 and "more" not in text


def test_turn_state_carries_the_line_and_mark_consumes_it(root):
    rid = ask(root, "done", conversation=THERE)
    ar.result(root, rid, "claude-code", "report")
    told = []
    svc = SimpleNamespace(root=root, status_block=lambda cid, teach=True: ("[status of THIS conversation]", ["e-1"]),
                          mark_told=lambda cid, ids: told.append(list(ids)))
    with mock.patch.object(agent_ask, "service", lambda: svc), \
            mock.patch("minimoi_portal.guild_ui.api._tools_own_actions", lambda principal: True):
        state = agent_ask.turn_state({"id": HERE})
        assert state.text.startswith("[status of THIS conversation]\n\n" + hs.HEAD)
        state.mark()
        assert told == [["e-1"]]
        assert "Finished" not in agent_ask.turn_state({"id": HERE}).text


def test_an_unreadable_ledger_leaves_the_turn_as_before(root):
    svc = SimpleNamespace(root=root, status_block=lambda cid, teach=True: ("", []), mark_told=lambda cid, ids: None)
    with mock.patch.object(agent_ask, "service", lambda: svc), \
            mock.patch("minimoi_portal.guild_ui.api._tools_own_actions", lambda principal: True), \
            mock.patch.object(hs, "line", side_effect=OSError("disk")):
        assert agent_ask.turn_state({"id": HERE}) is None


def test_one_from_another_conversation_reads_as_such_and_one_from_here_does_not(root):
    """What Master Craftsman opened a new conversation with on staging: a finish from another thread, not said to be one."""
    rid = ar.create_request(root, request_id=ar.request_id_for("there"), frm="mc", to="claude-code", action="add up", thread="T-1a2b3c4d",
                            conversation_id=THERE, origin="owner_message_via_mc")[0]["request_id"]
    ar.result(root, rid, "claude-code", "5")
    away, ids = hs.line(root, conversation_id=HERE)
    assert f"ANOTHER conversation, not this one: work thread T-1a2b3c4d, conversation {THERE}" in away
    assert "say so in the line, with the work thread" in away and len(ids) == 1
    here, _ = hs.line(root, conversation_id=THERE)
    assert "this conversation)" in here and "ANOTHER" not in here and hs.ELSEWHERE not in here


# ── finishes on work threads: one read of the thread store for the whole scan, and the same decisions ──

class Store:
    """The thread store as the portal calls it. ``reads`` counts what would each be a new database connection."""
    def __init__(self, states, broken=()):
        self.states, self.broken, self.reads = states, broken, []

    def find(self, actor, kind, cid):
        self.reads.append("find")
        assert (actor, kind) == ("owner", "conversation")
        return cid if self.states.get(cid) else None

    def outcome(self, work, actor):
        self.reads.append("outcome")
        if work in self.broken:
            raise ConnectionError
        return self.states[work]


class BatchStore(Store):
    def outcomes(self, actor, kind, cids):
        self.reads.append("outcomes")
        assert (actor, kind) == ("owner", "conversation") and len(set(cids)) == len(cids) and all(cids)
        if set(cids) & set(self.broken):
            raise ConnectionError
        return {cid: self.states.get(cid) for cid in cids}


def threads():
    """(states by conversation, [(conversation, attachment name, held)])"""
    def cid(n):
        return f"c-{n:012x}"
    states = {cid(1): {"state": "open", "reopened_no": 0}, cid(2): {"state": "concluded", "reopened_no": 0},
              cid(3): {"state": "stopped", "reopened_no": 0}, cid(4): {"state": "open", "reopened_no": 7}}
    states.update({cid(n): {"state": "concluded", "reopened_no": 0} for n in range(20, 50)})
    t = "thread-T-12345678-to-{}.txt".format
    cases = [(cid(1), t(3), False), (cid(2), t(3), True), (cid(3), t(3), True), (cid(4), t(6), True), (cid(4), t(7), False),
             (cid(5), t(3), True), (cid(1), "thread-T-12345678.txt", True), (cid(6), "notes.txt", False), (cid(2), None, False)]
    return states, cases + [(cid(n), t(3), True) for n in range(20, 50)]


def finish_all(root, cases):
    """Every case as a finished request; returns the ids that may be told."""
    told = set()
    for n, (cid, name, held) in enumerate(cases):
        rid = ar.create_request(root, request_id=ar.request_id_for(f"case {n}"), frm="mc", to="codex", action="Review", conversation_id=cid,
                                origin="owner_message_via_mc", **({"attachment": {"name": name, "text": "x"}} if name else {}))[0]["request_id"]
        ar.result(root, rid, "codex", "report")
        if not held:
            told.add(rid)
    return told


def test_many_finishes_on_many_threads_are_one_read_with_the_same_decisions(root, monkeypatch):
    from minimoi_portal.guild_ui import mc_wake, work_threads as wt
    states, cases = threads()
    told = finish_all(root, cases)
    seen = {}
    for kind in (Store, BatchStore):
        store = kind(states)
        monkeypatch.setattr(wt, "client", lambda: store)
        text, ids = hs.line(root)
        line_reads, store.reads = store.reads, []
        woken = [i.facts["request"]["request_id"] for i in mc_wake.request_items(root, time.time())]
        seen[kind] = text, ids, woken
        assert set(woken) == told and all(rid in text for rid in told) and len(ids) == len(told) == 4
        assert (line_reads == store.reads == ["outcomes"]) if kind is BatchStore else len(line_reads) > 60
    assert seen[Store] == seen[BatchStore]


def test_a_thread_that_cannot_be_read_holds_only_its_own_reports(root, monkeypatch):
    from minimoi_portal.guild_ui import mc_wake, work_threads as wt
    states, cases = threads()
    told = finish_all(root, cases)
    monkeypatch.setattr(wt, "client", lambda: BatchStore(states, broken={cases[3][0]}))      # reopened: one of its two may be told
    left = {i.facts["request"]["request_id"] for i in mc_wake.request_items(root, time.time())}
    assert left < told and len(left) == len(told) - 1
    assert len(hs.line(root)[1]) == len(left)

    def offline():
        raise ConnectionError
    monkeypatch.setattr(wt, "client", offline)
    assert len(hs.line(root)[1]) == 2                                          # only the two that are on no thread


def test_a_resumed_thread_is_told_on_the_next_turn(root, monkeypatch):
    from minimoi_portal.guild_ui import work_threads as wt
    states = {HERE: {"state": "stopped", "reopened_no": 0}}
    finish_all(root, [(HERE, "thread-T-12345678-to-3.txt", True)])
    monkeypatch.setattr(wt, "client", lambda: BatchStore(states))
    assert hs.line(root) == ("", [])
    states[HERE] = {"state": "open", "reopened_no": 0}
    assert len(hs.line(root)[1]) == 1


@pytest.mark.parametrize("kind,reads", [(Store, ["find", "outcome"]), (BatchStore, ["outcomes"])])
def test_one_request_by_itself_is_decided_the_same(monkeypatch, kind, reads):
    from minimoi_portal.guild_ui import work_threads as wt
    states, cases = threads()
    for cid, name, held in cases[:9]:
        store = kind(states)
        monkeypatch.setattr(wt, "client", lambda: store)
        assert wt.chat_held({"conversation_id": cid, **({"attachment": {"name": name}} if name else {})}) is held
        assert store.reads == ([] if not (name or "").startswith("thread-") else reads if cid in states else reads[:1])
    for request in ({"attachment": "bad"}, {"attachment": {"name": "thread-T-12345678-to-3.txt"}}):
        assert wt.chat_held(request)
