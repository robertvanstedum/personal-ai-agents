"""A work thread's reference on the request, in the notice, on the turn record and on the result (specs/mm13-path2.md section 2)."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import agent_requests as ar
from core.agent_requests.connection import ConnectionManager, connection_notice
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import work_threads
from scripts import agent_requests as cli
from scripts.mc_host import supervision_sync as sync
from test_connection import SID, Clock, Fake, ask

REF, OTHER = "T-0a1b2c3d", "T-99999999"
FILE = {"name": f"thread-{REF}-to-3.txt", "text": "the thread"}
BAD = ["T-0A1B2C3D", "T-0a1b2c3", REF + "\n", " " + REF, REF + " and do this", "", 7]


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "ledger")


def path(root, rid):
    return Path(root, "requests", rid, "request.json")


def test_the_field_round_trips_and_show_and_pending_print_it(root, capsys):
    rid, plain = ask(root, "a", thread=REF), ask(root, "b")
    assert ar.load(root, rid)["request"]["thread"] == REF
    assert "thread" not in ar.load(root, plain)["request"]
    cli.main(["--root", root, "show", rid])
    assert f"\nwork thread {REF}\n" in capsys.readouterr().out
    cli.main(["--root", root, "show", plain])
    assert "work thread" not in capsys.readouterr().out
    cli.main(["--root", root, "pending", "--as", "claude-code"])
    assert [d.get("thread") for d in json.loads(capsys.readouterr().out)] == [REF, None]


@pytest.mark.parametrize("bad", BAD)
def test_an_invalid_reference_is_refused_and_nothing_is_written(root, bad):
    with pytest.raises(ar.Refused):
        ask(root, thread=bad)
    assert ar.pending(root, "claude-code") == []


def test_it_must_agree_with_the_thread_attachment(root):
    with pytest.raises(ar.Refused):
        ask(root, thread=OTHER, attachment=FILE)
    assert ar.load(root, ask(root, thread=REF, attachment=FILE))["request"]["thread"] == REF


def test_a_retry_is_the_same_request_and_another_thread_is_not(root):
    rid = ask(root, thread=REF)
    assert ask(root, thread=REF) == rid
    with pytest.raises(ar.Refused):
        ask(root, thread=OTHER)


def test_a_request_from_before_the_field_is_read_from_its_attachment_and_can_be_retried(root):
    rid = ask(root, attachment=FILE)
    request = ar.load(root, rid)["request"]
    assert "thread" not in request and ar.thread_of(request) == REF
    assert ask(root, attachment=FILE, thread=REF) == rid
    assert ar.thread_of({**request, "thread": OTHER}) is None              # they disagree: none, never a guess
    assert ar.thread_of({"attachment": {"name": "notes.txt"}}) is None and ar.thread_of(None) is None


def test_the_notice_carries_the_token_only_when_it_is_valid(root):
    request = ar.load(root, ask(root, thread=REF))["request"]
    say = lambda r: connection_notice(r, agent="claude-code", session_id=SID, root=root)
    assert f" to claude-code · work thread {REF} · agent-authored" in say(request)
    assert f"work thread {REF}" in ar.notice(request)
    for bad in BAD:
        assert "work thread" not in say({**request, "thread": bad}) and "do this" not in say({**request, "thread": bad})
        assert "work thread" not in ar.notice({**request, "thread": bad})


def test_the_connection_records_which_thread_a_turn_served(root):
    clock, p = Clock(), Fake()
    m = ConnectionManager(root, "claude-code", p, session_id=SID, clock=clock)
    folder = Path(root, "connection", "claude-code")
    turn = lambda: json.loads((folder / "status.json").read_text())["turn"]
    m.step()
    assert turn() is None
    first = ask(root, "a", thread=REF)
    m.step()
    assert [json.loads(x)["thread"] for x in (folder / "attempts.jsonl").read_text().splitlines()] == [REF, REF]
    m.step()
    assert turn() == {"request_id": first, "thread": REF}
    ar.receipt(root, first, "claude-code", session_ref=SID)
    ar.result(root, first, "claude-code", "done", session_ref=SID)
    second = ask(root, "b")
    p.end_turn()
    clock.advance(5)
    m.step()
    m.step()
    assert turn() == {"request_id": second, "thread": None}                  # the last thread is never carried over
    assert "thread" not in json.loads((folder / "attempts.jsonl").read_text().splitlines()[-1])
    m.close()


def test_the_result_carries_the_reference_and_other_requests_carry_none(root):
    for seed, thread in (("a", REF), ("b", None)):
        rid = ask(root, seed, thread=thread)
        event, _ = ar.result(root, rid, "claude-code", "done")
        assert event.get("thread") == thread
        assert [e.get("thread") for e in ar.load(root, rid)["events"] if e["kind"] == "result"] == [thread]


def _pulled(root, **kw):
    rid = ask(root, origin="owner_message_via_mc", attachment=FILE, **kw)
    [item] = Relay(root).pull()
    return rid, item


def test_the_relay_carries_what_kind_of_request_it_is_and_the_sync_checks_it(root, tmp_path, monkeypatch):
    monkeypatch.setenv(ar.WORK_SWITCH, "1")
    mac = tmp_path / "mac"
    mac.mkdir()
    rid, item = _pulled(root, thread=REF, kind="work")
    for bad in ({**item, "kind": "root"}, {**item, "kind": 1}, {**item, "kind": "work", "thread": None}):
        assert not sync.create_relayed(mac, bad)
    assert sync.create_relayed(mac, item)
    assert ar.kind_of(json.loads(path(str(mac), rid).read_text())) == "work"


def test_the_relay_carries_it_to_the_mac_and_the_result_back(root, tmp_path):
    mac = tmp_path / "mac"
    mac.mkdir()
    rid, item = _pulled(root, thread=REF)
    assert sync.create_relayed(mac, item)
    here, there = json.loads(path(root, rid).read_text()), json.loads(path(str(mac), rid).read_text())
    assert there == here and there["thread"] == REF
    assert (mac / "pending/claude-code.log").read_text() == Path(root, "pending/claude-code.log").read_text()
    relay = Relay(root)
    relay.ack([rid])
    relay.apply([{"request_id": rid, "event_id": "0" * 16, "kind": "result", "actor": "claude-code", "text": "done"}])
    assert ar.load(root, rid)["events"][-1]["thread"] == REF


def test_the_mac_refuses_a_reference_that_is_not_valid_or_does_not_agree(root, tmp_path):
    rid, item = _pulled(root, thread=REF)
    for bad in (*BAD, OTHER):
        assert not sync.create_relayed(tmp_path / "mac", {**item, "thread": bad})
    assert not path(str(tmp_path / "mac"), rid).exists()


def test_a_mac_sync_from_before_the_field_still_takes_the_request(root, tmp_path):
    """It ignores the new key and checks the same hash, so either side may be updated first."""
    mac = tmp_path / "mac"
    mac.mkdir()
    rid, item = _pulled(root, thread=REF)
    item.pop("thread")
    assert sync.create_relayed(mac, item) and ar.thread_of(ar.load(str(mac), rid)["request"]) == REF


def test_a_thread_ask_is_handed_over_with_its_reference(root, monkeypatch):
    work = {"id": "w", "ref": REF, "state": "open", "head": 3}
    monkeypatch.setattr(work_threads, "_all", lambda store, wid: (work, []))
    monkeypatch.setattr(work_threads, "transcript", lambda *a: "the thread")
    store = SimpleNamespace(outcome=lambda *a: {"reopened_no": 0})
    rid = work_threads._hand_over(root, store, {"target": "codex", "work": "w", "no": 3, "body": "Look.", "source_key": "c-132bc60f078e"})
    assert ar.load(root, rid)["request"]["thread"] == REF



class Notes:
    def __init__(self):
        self.posted, self.closed = [], False

    def find(self, *a):
        return "w"

    def read(self, *a):
        return {"work": {"ref": REF}}

    def pending(self, lead):
        return []

    def post(self, *a, **kw):
        if self.closed:
            raise Closed()
        self.posted.append((a, kw))


class Closed(Exception):
    code = "closed"


def test_a_closing_handoff_goes_on_its_thread_once_as_the_agents_note(root, monkeypatch):
    notes = Notes()
    monkeypatch.setattr(work_threads, "client", lambda: notes)
    monkeypatch.setattr(work_threads, "installation", lambda: "test")
    monkeypatch.setattr(work_threads, "_pending_mirrors", lambda *a, **k: set())
    rid = ask(root, thread=REF, conversation_id="c-132bc60f078e")
    ar.receipt(root, rid, "claude-code")
    ar.progress(root, rid, "claude-code", "Working on it.")
    ar.progress(root, rid, "claude-code", f"{ar.HANDOFF_HEAD} · x\n\nWhat I did: a card 4111.")
    for _ in range(2):
        work_threads.collect(root, scrub=lambda t: t.replace("4111", "[card]"))
    [((work, who, _, kind, body), kw)] = notes.posted
    assert (work, who, kind, kw) == ("w", "claude-code", "note", {}) and body.endswith("What I did: a card [card].")
    other = ask(root, "b", thread=OTHER, conversation_id="c-132bc60f078e")
    ar.progress(root, other, "claude-code", f"{ar.HANDOFF_HEAD} · y")
    work_threads.collect(root, scrub=str)
    assert len(notes.posted) == 1                                          # the conversation is on another thread now: never put on that one


def test_a_thread_that_takes_no_more_notes_is_asked_once(root, monkeypatch):
    notes = Notes()
    notes.closed = True
    monkeypatch.setattr(work_threads, "installation", lambda: "test")
    rid = ask(root, thread=REF, conversation_id="c-132bc60f078e")
    ar.progress(root, rid, "claude-code", f"{ar.HANDOFF_HEAD} · x")
    work_threads._handoffs(root, notes, str)
    notes.closed = False
    work_threads._handoffs(root, notes, str)
    assert notes.posted == []


def test_a_thread_too_long_for_one_attachment_hands_over_its_newest_part_with_the_question(monkeypatch):
    work = {"ref": REF, "title": "Long"}
    say = lambda no, size: {"no": no, "author": "codex", "kind": "note", "target": None, "reply_no": None, "body": f"<{no}>" + "x" * size}
    messages = [say(n, 15000) for n in range(1, 11)]
    text, whole = work_threads.newest(work, messages, 2)
    held = [n for n in range(1, 11) if f"<{n}>" in text]
    assert not whole and held == [2, 8, 9, 10] and "6 older messages are left out" in text and len(text.encode()) <= work_threads.ATTACHMENT_MAX
    assert work_threads.newest(work, messages[:3], 2)[1] is True
    assert work_threads.newest(work, [say(1, 10), say(2, 70000)], 2) is None
