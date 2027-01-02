"""The server sends the owner's held line when no page does (domains/cos/queue_send.py; issue 1064,
specs/in-flight-notes.md, section 18). The real CoS app, routes, signature check, history and queue files, with a fake
backend that records each turn (test_history_wiring.py). No network, no model call. Content is synthetic."""
from __future__ import annotations

import json
import logging
import multiprocessing
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import has_request_context

from core import portal_assertion as PA
from domains.cos import held_lines, owner_assertion, queue_send
from domains.cos.backends import openclaw_backend
from domains.cos.history import History, HistoryRefused, turn_id_for
from owner_signing import OWNER_SIGNING_KEY
from tests.cos.test_history_wiring import OWNER, _load

RID = "11111111-1111-4111-8111-11111111111{}"
ME = "1"                              # the id the test portal signs for OWNER
REPO = Path(__file__).resolve().parents[2]
WORDS = "And the budget?"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _start(monkeypatch, tmp_path):
    """CoS as it starts, with one inbox and outbox, an actions folder, and a backend that also records what it ran in."""
    tmp_path.mkdir(exist_ok=True)
    for name in ("inbox", "outbox", "voice"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv(held_lines.SWITCH, "1")
    monkeypatch.setenv("COS_VOICE_DIR", str(tmp_path / "voice"))
    monkeypatch.delenv(queue_send.FLAG, raising=False)
    cos = _load(monkeypatch, tmp_path, history_on=True)
    from domains.cos import files
    cos._cos_files = files.from_environ({"COS_FILES_INBOX": str(tmp_path / "inbox"), "COS_FILES_OUTBOX": str(tmp_path / "outbox"),
                                         "COS_FILES_AGENT_INBOX": "/in", "COS_FILES_AGENT_OUTBOX": "/out"})
    assert cos._cos_files is not None
    cos._cos_files.isolate_turns = True
    cos._test_notes, cos._test_ran = [], []
    monkeypatch.setattr(cos, "_save_explicit_note",
                        lambda text, op: cos._test_notes.append((text, op)) or {"saved": True, "deduplicated": False})
    answer = cos._backend.call_backend

    def recorded(prompt, context, tool_policy):
        cos._test_ran.append({"timeout": openclaw_backend.turn_timeout_seconds.get(), "in_request": has_request_context(),
                              "progress": openclaw_backend.turn_progress.get() is not None, "policy": tool_policy})
        return answer(prompt, context, tool_policy)
    monkeypatch.setattr(cos._backend, "call_backend", recorded, raising=False)
    return cos


@pytest.fixture
def h(monkeypatch, tmp_path):
    cos = _start(monkeypatch, tmp_path)
    clock = Clock()

    def sender(spawn=lambda fn: fn(), history=None):
        return queue_send.Sender(history or cos._history, ME, why_not=cos._held_line_waits, send=cos._send_held_for_owner,
                                 clock=clock, spawn=spawn)
    yield SimpleNamespace(cos=cos, hist=cos._history, client=cos.app.test_client(), clock=clock, sender=sender,
                          cid=cos._history.ensure_default()["conversation_id"], folder=tmp_path / "conversations")
    sys.modules.pop("domains.cos.chief_of_staff", None)


def _hold(h, n, text=WORDS, cid=None, **extra):
    r = h.client.post("/ui/queue", json={"conversation_id": cid or h.cid, "request_id": RID.format(n), "text": text, **extra},
                      headers=OWNER)
    assert r.status_code == 200, r.get_json()


def _page(client, cid, n, text=WORDS, rest=(), files=()):
    """What the open page does: the background send, then its polling."""
    r = client.post("/ui/send", headers=OWNER, json={
        "text": text, "channel": "html_text", "conversation_id": cid, "device": "d", "request_id": RID.format(n),
        "attachments": list(files), "from_queue": True, "background": True,
        **({"together": [{"request_id": RID.format(m), "text": t, "attachments": []} for m, t in rest]} if rest else {})})
    assert r.status_code == 202
    for _ in range(500):
        got = client.get("/ui/turn/" + r.get_json()["turn"])
        if got.get_json()["state"] == "done":
            return got
        time.sleep(0.01)
    raise AssertionError("the page's turn did not end")


def _look(h, s, after=0.0):
    h.clock.now += after
    return s.run_once()


def _go(h, s):
    """First seen able to go, then the grace."""
    s.run_once()
    return _look(h, s, queue_send.GRACE_S)


def _turns(h, cid=None):
    return h.hist.turns(cid or h.cid)["items"]


def _running(h, text="Write the long specification"):
    turn, _ = h.hist.begin({"schema": "minimoi.cos.send/1", "conversation_id": h.cid, "turn_id": turn_id_for(RID.format(9)),
                            "text": text, "channel": "web"})
    return turn


# ---- the page is closed; an open page goes first --------------------------------------------------------------------

def test_with_no_page_the_held_lines_go_in_order_one_at_a_time_and_the_answers_are_kept(h, monkeypatch):
    monkeypatch.setenv(held_lines.SWITCH, "0")                # one reply per line
    _hold(h, 1, "What about cost?")
    _hold(h, 2, "And timing?")
    s = h.sender()
    assert _look(h, s) == "waiting" and h.cos._test_sent == []
    assert _look(h, s, queue_send.GRACE_S) == "sending"
    assert [t["user_text"] for t in _turns(h)] == ["What about cost?"] and [i["text"] for i in h.hist.queue(ME)] == ["And timing?"]
    assert _look(h, s) == "waiting"                          # the next one has its own grace
    assert _look(h, s, queue_send.GRACE_S) == "sending" and _look(h, s) == "idle"
    page = h.client.get(f"/ui/history/conversations/{h.cid}/turns", headers=OWNER).get_json()["items"]
    assert [(t["user_text"], t["status"], t["reply_text"]) for t in page] == [
        ("What about cost?", "answered", "Reply 1."), ("And timing?", "answered", "Reply 2.")]


def test_a_page_that_sends_within_the_grace_goes_first(h):
    _hold(h, 1)
    s = h.sender()
    _look(h, s)
    assert _look(h, s, queue_send.GRACE_S - 0.1) == "waiting" and h.cos._test_sent == []
    assert _page(h.client, h.cid, 1).get_json()["history"]["status"] == "answered"
    assert _look(h, s, 60) == "idle" and len(h.cos._test_sent) == 1


def test_the_grace_starts_when_the_running_turn_ends(h):
    running = _running(h)
    _hold(h, 1)
    s = h.sender()
    assert _look(h, s) == "waiting" and _look(h, s, 60) == "waiting" and h.cos._test_sent == []
    h.hist.answer(h.cid, running["turn_id"], "The specification.")
    assert _look(h, s) == "waiting" and _look(h, s, queue_send.GRACE_S - 1) == "waiting"
    assert _look(h, s, 1) == "sending" and len(h.cos._test_sent) == 1


def test_a_busy_or_paused_chat_does_not_hold_another(h):
    other = h.hist.create("Other")["conversation_id"]
    _running(h)
    _hold(h, 1)
    _hold(h, 2, "elsewhere", cid=other)
    assert _go(h, h.sender()) == "sending"
    assert [t["user_text"] for t in _turns(h, other)] == ["elsewhere"] and [i["text"] for i in h.hist.queue(ME)] == [WORDS]


# ---- the owner's own turn ------------------------------------------------------------------------------------------

STAGING = dict(MINIMOI_COS_FLOW="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai",
               COS_OWNER_PRINCIPAL=ME)
STAMP = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d[^\s\"',)]*|\w+day, \w+ \d\d, \d{4} \d\d:\d\d|\b\d\d:\d\d\b")


@pytest.mark.parametrize("case", ["alone", "with_a_file", "together", "continues_an_objective"])
def test_chief_of_staff_receives_the_same_from_the_server_as_from_the_page(monkeypatch, tmp_path, case):
    """The words, the whole context, the binding, the route's owner and what the turn runs in. Another chat, an earlier
    answer and a pending action stand around it, so that lost context would show."""
    for name, value in STAGING.items():
        monkeypatch.setenv(name, value)
    seen = {}
    for way in ("page", "server"):
        cos = _start(monkeypatch, tmp_path / way)
        h = SimpleNamespace(cos=cos, hist=cos._history, client=cos.app.test_client(), clock=Clock(),
                            cid=cos._history.ensure_default()["conversation_id"])
        other = h.hist.create("Other")["conversation_id"]
        for n, chat, text in ((7, h.cid, "Where do we stand?"), (8, other, "The launch moves to spring.")):
            h.client.post("/ui/send", headers=OWNER, json={"text": text, "conversation_id": chat, "request_id": RID.format(n)})
        owners, marked = [], []
        real = cos.model_route.for_turn
        monkeypatch.setattr(cos.model_route, "for_turn", lambda *a, _r=real, _o=owners, **k: _o.append(k.get("owner")) or _r(*a, **k))
        from core.pending_actions.store import Store
        real_mark = Store.mark_owner_line
        monkeypatch.setattr(Store, "mark_owner_line", lambda self, c, _r=real_mark, _m=marked: _m.append(c) or _r(self, c))
        text = "Continue the plan and recommend a decision" if case == "continues_an_objective" else WORDS
        files, rest = [], []
        if case == "with_a_file":
            up = cos._cos_files.save_upload("budget.txt", b"Forty thousand.")
            files = [{"file_id": up["file_id"], "name": "budget.txt"}]
        _hold(h, 1, text, attachments=files)
        if case == "together":
            _hold(h, 2, "And timing?")
            rest = [(2, "And timing?")]
        marked.clear()
        cos._test_sent.clear(), cos._test_ran.clear()
        if way == "page":
            assert _page(h.client, h.cid, 1, text, rest, [f["file_id"] for f in files]).status_code == 200
        else:
            s = queue_send.Sender(h.hist, ME, why_not=cos._held_line_waits, send=cos._send_held_for_owner, clock=h.clock,
                                  spawn=lambda fn: fn())
            assert _go(h, s) == "sending"
        [(prompt, context)] = cos._test_sent
        last = _turns(h)[-1]
        folded = json.dumps([prompt, context, cos._test_ran, owners, marked, last], default=str, sort_keys=True)
        folded = STAMP.sub("<when>", folded.replace(other, "<other>").replace(str(tmp_path / way), "<here>"))
        for f in files:
            folded = folded.replace(f["file_id"], "<file>")
        seen[way] = folded
        assert last["status"] == "answered" and h.hist.queue(ME) == []
        assert context["binding"] == {"origin": "owner", "principal": ME, "owner_request_id": RID.format(1),
                                      "history": {"conversation_id": h.cid, "turn_id": last["turn_id"]},
                                      **({"held_context": held_lines.context(2)} if rest else {})}
        assert "The launch moves to spring." in context["catch_up"]          # his other chats came along
        assert cos._test_ran[0]["timeout"] == openclaw_backend.BACKGROUND_TURN_TIMEOUT_SECONDS
        assert not cos._test_ran[0]["in_request"] and owners == [int(ME)] and marked == [h.cid]
        if files:
            assert "Forty thousand." in prompt
        if case == "continues_an_objective":
            assert "Act as accountable lead" in context["system_prompt"]     # evidence that needs his binding (flow_context)
        sys.modules.pop("domains.cos.chief_of_staff", None)
    assert seen["page"] == seen["server"]


def test_the_senders_turn_leaves_nothing_behind_in_its_thread(h):
    _hold(h, 1)
    before = openclaw_backend.turn_timeout_seconds.get(), openclaw_backend.turn_progress.get()
    _go(h, h.sender())
    assert (openclaw_backend.turn_timeout_seconds.get(), openclaw_backend.turn_progress.get()) == before


@pytest.mark.parametrize("text", ["/note buy milk", "/new", "/remind 2099-01-01T09:00Z call the bank"])
def test_a_platform_command_is_carried_out_once_by_the_platform_and_never_reaches_her(h, monkeypatch, text):
    resets, reminders = [], []
    monkeypatch.setattr(h.cos._backend, "reset_conversation", lambda c: resets.append(c) or True, raising=False)
    monkeypatch.setattr(h.cos, "_save_reminder", lambda due, words, op: reminders.append((words, op)) or {
        "saved": True, "reminder": {"id": "r1", "due_utc": "2099-01-01T09:00:00Z", "text": words}})
    _hold(h, 1, text)
    _hold(h, 2, "after it")
    s = h.sender()
    assert _go(h, s) == "sending"
    assert (h.cos._test_notes, resets, reminders) == {
        "/note": ([("buy milk", RID.format(1))], [], []), "/new": ([], [h.cid], []),
        "/remind": ([], [], [("call the bank", RID.format(1))])}[text.split()[0]]
    assert h.cos._test_sent == [] and _turns(h) == [] and [i["text"] for i in h.hist.queue(ME)] == ["after it"]
    assert h.hist.held(ME, h.cid)["pause"] is None
    assert _go(h, s) == "sending" and [t["user_text"] for t in _turns(h)] == ["after it"]


def test_a_document_command_is_carried_out_from_the_server(h, monkeypatch):
    """It needs the owner's own binding and leaves its receipt in the chat (work_files.handle)."""
    for name, value in STAGING.items():
        monkeypatch.setenv(name, value)
    _hold(h, 1, "/file write plan.md\nShip it in spring.")
    assert _go(h, h.sender()) == "sending"
    [turn] = _turns(h)
    assert turn["status"] == "answered" and turn["reply_text"].startswith("Verified plan.md@1") and h.cos._test_sent == []


@pytest.mark.parametrize("way", ["page", "server"])
def test_a_held_yes_approves_nothing_from_the_page_or_from_the_server(h, monkeypatch, way):
    """She takes an approval only when it is typed while the action waits (/ui/pending/reply). A held yes is conversation."""
    from core.pending_actions.roots import cos_store
    from core.pending_actions import store as actions
    at = iter(f"2026-12-31T12:00:{n:02d}Z" for n in range(1, 60))               # its stamps are whole seconds
    monkeypatch.setattr(actions, "_now", lambda: next(at))
    _hold(h, 1, "yes")
    row = cos_store().save(conversation=h.cid, owner="owner", kind="send", text="Tell Codex to deploy", addressee="codex")
    assert cos_store().is_latest(h.cid, row)
    if way == "page":
        _page(h.client, h.cid, 1, "yes")
    else:
        assert _go(h, h.sender()) == "sending"
    assert [r["state"] for r in cos_store().list_rows(h.cid)] == ["pending"]
    assert h.cos._test_sent[0][0] == "yes" and _turns(h)[0]["status"] == "answered"
    assert not cos_store().is_latest(h.cid, row)             # his line came after it: a later bare yes is not this action


@pytest.mark.parametrize("on,turns", [("1", ["one\n\ntwo", "/note x"]), ("0", ["one", "two", "/note x"])])
def test_lines_are_answered_together_only_as_from_the_page(h, monkeypatch, on, turns):
    monkeypatch.setenv(held_lines.SWITCH, on)
    for n, text in ((1, "one"), (2, "two"), (3, "/note x"), (4, "three")):
        _hold(h, n, text)
    s = h.sender()
    for _ in turns:
        assert _go(h, s) == "sending"
    assert [t["user_text"] for t in _turns(h)] == turns[:-1] and [t for t, _ in h.cos._test_notes] == ["x"]
    assert [i["text"] for i in h.hist.queue(ME)] == ["three"]


def test_the_offer_stops_where_the_page_stops():
    plain, other = {"plain": True, "n": 1}, {"plain": False, "n": 2}
    assert queue_send.together_with(plain, [plain, other, plain]) == [plain]
    assert queue_send.together_with(other, [plain]) == []


# ---- once, whoever competes ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [WORDS, "/note buy milk"])
def test_a_page_and_two_senders_at_once_send_it_once(h, text):
    """The second sender has a store object of its own, as another process has. All three pass every check first."""
    second = History(h.folder, "dev")
    second.recover()
    for n in range(1, 6):
        _hold(h, n, text)
        gate, threads = threading.Barrier(3), []

        def spawn(fn):
            threads.append(threading.Thread(target=lambda: (gate.wait(), fn())))
        for s in (h.sender(spawn), h.sender(spawn, second)):
            assert _go(h, s) == "sending"
        page = h.cos.app.test_client()
        threads.append(threading.Thread(target=lambda: (gate.wait(), _page(page, h.cid, n, text))))
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        assert h.hist.held(ME, h.cid) == {"items": [], "pause": None}
        done = h.cos._test_notes if text.startswith("/") else h.cos._test_sent
        assert len(done) == n
    assert len(_turns(h)) == (0 if text.startswith("/") else 5)


def _claim_from_a_process(folder, cid, gate, out):
    store = History(folder, "dev")
    store.recover()
    gate.wait()
    won = []
    for n in range(1, 6):
        line = {"request_id": RID.format(n), "text": f"line {n}", "words": f"line {n}", "file_ids": [], "names": []}
        try:
            _, replayed = store.begin({"schema": "minimoi.cos.send/1", "conversation_id": cid, "text": f"line {n}", "channel": "web",
                                       "turn_id": turn_id_for(RID.format(n))}, lines=[line], owner=ME, from_queue=True, priority=True)
            won += [] if replayed else [n]
        except HistoryRefused:
            pass
    out.put(won)


def test_two_real_processes_never_take_the_same_line(tmp_path):
    (tmp_path / "c").mkdir()
    store = History(tmp_path / "c", "dev")
    cid = store.ensure_default()["conversation_id"]
    for n in range(1, 6):
        store.queue_add(ME, conversation_id=cid, request_id=RID.format(n), text=f"line {n}", plain=True)
    context = multiprocessing.get_context("spawn")
    gate, out = context.Barrier(2), context.Queue()
    workers = [context.Process(target=_claim_from_a_process, args=(tmp_path / "c", cid, gate, out)) for _ in range(2)]
    [w.start() for w in workers]
    won = out.get(timeout=60) + out.get(timeout=60)
    [w.join(30) for w in workers]
    assert sorted(won) == [1, 2, 3, 4, 5] and len(store.turns(cid)["items"]) == 5 and store.queue(ME) == []


def test_one_process_never_starts_a_second_send_in_the_same_chat(h):
    _hold(h, 1)
    kept = []
    s = h.sender(kept.append)
    assert _go(h, s) == "sending" and _look(h, s, 600) == "waiting" and len(kept) == 1
    kept[0]()
    assert _look(h, s) == "idle" and len(h.cos._test_sent) == 1


def test_taken_back_just_before_the_claim_is_not_sent(h):
    _hold(h, 1)
    kept = []
    assert _go(h, h.sender(kept.append)) == "sending"
    r = h.client.post("/ui/queue/cancel", json={"request_id": RID.format(1)}, headers=OWNER)
    assert r.get_json() == {"removed": True}
    kept[0]()
    assert h.cos._test_sent == [] and _turns(h) == []


def test_a_command_somebody_is_carrying_out_is_not_ready_and_a_false_alarm_about_it_goes_when_it_succeeds(h):
    _hold(h, 1, "/note x")
    assert h.hist.command_begin(ME, h.cid, RID.format(1)) == "go"
    assert [head["can"] for head in h.hist.waiting_heads(ME)] == ["started"]
    s = h.sender()
    assert _go(h, s) == "paused" and h.cos._test_notes == []
    with pytest.raises(HistoryRefused):                        # another page tries it meanwhile, and the chat is paused
        h.hist.command_begin(ME, h.cid, RID.format(1))
    assert h.hist.held(ME, h.cid)["pause"]["reason"] == "unknown"
    h.hist.command_end(ME, h.cid, RID.format(1), "done")
    assert h.hist.held(ME, h.cid) == {"items": [], "pause": None}


# ---- pause, failure, restart ---------------------------------------------------------------------------------------

def test_a_failed_answer_stops_the_line_until_the_owner_resolves_it(h):
    _hold(h, 1, "/note first")                                # a command, so the two lines behind it are their own turns
    _hold(h, 2, "one")
    _hold(h, 3, "/note last")
    s = h.sender()
    _go(h, s)
    h.cos._TestBackend.fail = True
    assert _go(h, s) == "sending" and _turns(h)[0]["status"] == "failed"
    h.cos._TestBackend.fail = False
    assert _go(h, s) == "paused" and _look(h, s, 3600) == "paused"
    assert len(h.cos._test_sent) == 1 and [i["text"] for i in h.hist.queue(ME)] == ["/note last"]
    assert h.client.post("/ui/queue/resume", json={"conversation_id": h.cid, "action": "send_rest"}, headers=OWNER).status_code == 200
    assert _go(h, s) == "sending" and [t for t, _ in h.cos._test_notes] == ["first", "last"]


def test_a_command_that_failed_pauses_as_from_the_page(h, monkeypatch):
    _hold(h, 1, "/note x")
    _hold(h, 2, "after")
    monkeypatch.setattr(h.cos, "_save_explicit_note", lambda *a: {"saved": False})
    s = h.sender()
    assert _go(h, s) == "sending"
    view = h.hist.held(ME, h.cid)
    assert view["pause"]["reason"] == "failed" and len(view["items"]) == 2 and _go(h, s) == "paused"


def test_a_try_that_did_not_send_it_is_repeated_more_and_more_slowly(h):
    _hold(h, 1)
    s = h.sender()
    tries = []
    s.send = lambda *a: tries.append(h.clock.now) or ({"history": {"refused": "history_unavailable"}}, 503)
    s.run_once()
    for _ in range(300):
        _look(h, s, 4)
    gaps = [round(b - a) for a, b in zip(tries, tries[1:])]
    assert gaps[:5] == [16, 32, 60, 120, 240] and set(gaps[5:]) <= {300} and h.hist.queue(ME) != []


def test_after_a_restart_what_waits_is_sent_once_and_what_ran_is_not_sent_again(h, monkeypatch):
    _hold(h, 1)
    again = History(h.folder, "dev")
    again.recover()
    monkeypatch.setattr(h.cos, "_history", again)
    s = h.sender(history=again)
    assert _go(h, s) == "sending" and _look(h, s) == "idle" and len(h.cos._test_sent) == 1
    _running(h)
    _hold(h, 2, "behind it")
    third = History(h.folder, "dev")
    third.recover()                                           # the turn was running when that process went away
    assert _go(h, h.sender(history=third)) == "paused" and len(h.cos._test_sent) == 1


def test_a_store_that_cannot_be_read_sends_nothing_and_the_grace_starts_again(h, monkeypatch):
    _hold(h, 1)
    s = h.sender()
    _look(h, s)
    with monkeypatch.context() as broken:
        broken.setattr(h.hist, "_queue_doc_locked", lambda *_: (_ for _ in ()).throw(OSError("disk")))
        assert _look(h, s, 5) == "unavailable"
    assert _look(h, s, 5) == "waiting" and _look(h, s, queue_send.GRACE_S) == "sending"


# ---- never more permissive than the page ----------------------------------------------------------------------------

def _refused(h, caplog, why):
    s = h.sender()
    with caplog.at_level(logging.INFO, logger="cos.queue_send"):
        _go(h, s)
        for _ in range(40):
            _look(h, s, 60)
    lines = [r.getMessage() for r in caplog.records if r.name == "cos.queue_send"]
    assert lines == [f"cos queue {RID.format(1)}: not sent by the server ({why}); it stays held for the page"]
    assert h.cos._test_sent == [] and [i["request_id"] for i in h.hist.queue(ME)] == [RID.format(1)]


def test_a_private_chat_is_left_to_the_page(h, caplog):
    h.cid = h.hist.create("New conversation", private=True)["conversation_id"]
    _hold(h, 1)
    _refused(h, caplog, "chat_not_on_record")


@pytest.mark.parametrize("how,why", [
    ("missing", "chat_unavailable"), ("damaged", "chat_unreadable"), ("closed", "signed_writes_closed"),
    ("agent", "agent_not_answering"), ("no_backend", "not_running"), ("file", "files_unavailable"),
    ("no_files", "files_unavailable")])
def test_what_cannot_be_established_leaves_it_held(h, caplog, monkeypatch, how, why):
    files = []
    if "file" in how:
        up = h.cos._cos_files.save_upload("a.txt", b"synthetic")
        files = [{"file_id": up["file_id"], "name": "a.txt"}]
    _hold(h, 1, attachments=files)
    record = h.hist._conversation_path(h.cid)
    if how == "missing":
        record.unlink()
    elif how == "damaged":
        record.write_text("{")
    elif how == "closed":
        monkeypatch.delenv("COS_OWNER_ASSERTION_KEY_FILE")
    elif how == "agent":
        monkeypatch.setattr(h.cos._backend, "healthy", lambda: False, raising=False)
    elif how == "no_backend":
        monkeypatch.setattr(h.cos, "_backend", None)
    elif how == "file":
        (h.cos._cos_files.inbox / files[0]["file_id"] / "a.txt").write_bytes(b"changed")
    elif how == "no_files":
        monkeypatch.setattr(h.cos, "_cos_files", None)
    _refused(h, caplog, why)


def _signed(path, body, uat):
    raw = json.dumps(body).encode()
    header = PA.sign(OWNER_SIGNING_KEY, audience="cos-owner", subject=f"owner:{ME}", method="POST",
                     target=PA.canonical_target(path, ""), body=raw, env="test", uat=uat)
    return {"data": raw, "content_type": "application/json", "headers": {**OWNER, owner_assertion.HEADER: header}}


@pytest.mark.parametrize("marked", ["chat", "line"])
def test_a_test_sessions_line_goes_only_while_its_session_could_send_it(h, caplog, monkeypatch, marked):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setenv("MINIMOI_ROLE", "standby")
    if marked == "chat":
        h.cid = h.hist.create("uat", uat=True)["conversation_id"]
    for n in (1, 2):
        r = h.client.post("/ui/queue", **_signed("/ui/queue", {"conversation_id": h.cid, "request_id": RID.format(n), "uat": True,
                                                              "text": "/note x" if n == 1 else WORDS}, uat=marked == "line"))
        assert r.status_code == 200
    assert [i.get("uat") for i in h.hist.queue(ME)] == ([True, True] if marked == "line" else [None, None])
    assert _go(h, h.sender()) == "sending" and len(h.cos._test_notes) == 1
    doc = h.hist._queue_doc_locked(ME)
    old = datetime.now(timezone.utc) - timedelta(seconds=h.cos._UAT_SESSION_S + 5)
    doc["items"][0].update(queued_at=old.isoformat(), request_id=RID.format(1)[:-1] + "8")
    h.hist._write_queue_locked(ME, doc)
    assert h.cos._held_line_waits(doc["items"][0]) == "uat_session_over"
    s = h.sender()
    _go(h, s)
    assert h.cos._test_sent == [] and "uat_session_over" in caplog.text and WORDS not in caplog.text
    fresh = dict(doc["items"][0], queued_at=datetime.now(timezone.utc).isoformat())
    assert h.cos._held_line_waits(fresh) is None
    monkeypatch.setenv("MINIMOI_ENV", "production")
    assert h.cos._held_line_waits(fresh) == "uat_session_over"


def test_an_ordinary_line_takes_no_line_of_an_ended_test_session_with_it(h):
    _hold(h, 1, "one")
    _hold(h, 2, "two")
    doc = h.hist._queue_doc_locked(ME)
    doc["items"][1]["uat"] = True                             # and this is not the staging standby
    h.hist._write_queue_locked(ME, doc)
    s = h.sender()
    assert _go(h, s) == "sending" and _go(h, s) == "sending"
    assert [t["user_text"] for t in _turns(h)] == ["one"] and [i["text"] for i in h.hist.queue(ME)] == ["two"]


def test_the_test_sessions_length_is_the_portals():
    from minimoi_portal import uat_signin
    text = (REPO / "domains/cos/chief_of_staff.py").read_text()
    assert uat_signin.MAX_AGE_S == eval(re.search(r"^_UAT_SESSION_S = ([\d *]+)", text, re.M)[1])


def test_another_owners_line_is_never_read_or_sent(h, caplog):
    s = h.sender()
    h.hist.on_waiting = s.waits
    r = h.client.post("/ui/queue", json={"conversation_id": h.cid, "request_id": RID.format(1), "text": WORDS},
                      headers={"X-Minimoi-Auth-Id": "2"})
    assert r.status_code == 200 and not s.poked.is_set()
    assert _go(h, s) == "idle" and h.cos._test_sent == [] and len(h.hist.queue("2")) == 1
    assert "another owner" in caplog.text and WORDS not in caplog.text


def test_a_page_cannot_claim_the_facts_the_server_establishes(h, monkeypatch):
    seen = []
    monkeypatch.setattr(h.cos, "_ui_turn", lambda body, binding=None: seen.append((dict(body), binding)) or ({"reply": "x"}, 200))
    h.client.post("/ui/send", headers=OWNER, json={"text": "hi", "conversation_id": h.cid, "_owner": "2", "_uat": True,
                                                   "_held": {"owner": "2"}, "_user_id": "2"})
    [(body, binding)] = seen
    assert body == {"text": "hi", "conversation_id": h.cid, "_owner": 1} and binding["principal"] == ME


# ---- the thread, its cost and the switch ----------------------------------------------------------------------------

def test_a_look_reads_a_chats_turns_only_when_they_changed(h, monkeypatch):
    from core import durable_files
    running = _running(h)
    _hold(h, 1)
    reads, real = [], durable_files.read_stream
    monkeypatch.setattr(durable_files, "read_stream", lambda p: reads.append(p) or real(p))
    for _ in range(5):
        assert [x["can"] for x in h.hist.waiting_heads(ME)] == ["busy"]
    assert len(reads) == 1
    h.hist.answer(h.cid, running["turn_id"], "Done.")
    reads.clear()
    assert [x["can"] for x in h.hist.waiting_heads(ME)] == ["ready"] and len(reads) == 1


def _until(what):
    for _ in range(500):
        if what():
            return True
        time.sleep(0.01)
    return False


def test_the_thread_looks_once_then_sleeps_until_something_waits(h, monkeypatch):
    monkeypatch.setattr(queue_send, "GRACE_S", 0.05)
    monkeypatch.setattr(queue_send, "INTERVAL_S", 0.02)
    looks, real = [], h.hist.waiting_heads
    monkeypatch.setattr(h.hist, "waiting_heads", lambda owner: looks.append(1) or real(owner))
    thread = queue_send.start({queue_send.FLAG: "1", queue_send.OWNER: ME}, h.hist, why_not=h.cos._held_line_waits,
                              send=h.cos._send_held_for_owner)
    try:
        assert _until(lambda: looks)
        time.sleep(0.2)
        assert len(looks) == 1                                # nothing waits: no second look
        _hold(h, 1)
        assert _until(lambda: _turns(h) and _turns(h)[0]["status"] == "answered")
        time.sleep(0.2)
        settled = len(looks)
        time.sleep(0.2)
        assert len(looks) == settled and len(h.cos._test_sent) == 1
    finally:
        thread.stop()
        thread.join(5)
    assert not thread.is_alive()


@pytest.mark.parametrize("env", [{}, {queue_send.FLAG: "0"}, {queue_send.FLAG: "true"}, {queue_send.FLAG: "1"}])
def test_off_or_without_an_owner_there_is_no_thread_and_nothing_is_read(env):
    class Untouched:
        def __setattr__(self, *_):
            raise AssertionError("touched")
        __getattr__ = __setattr__
    assert queue_send.start({queue_send.OWNER: ME, **env} if env.get(queue_send.FLAG) != "1" else env, Untouched(),
                            why_not=None, send=None) is None
    assert queue_send.start({queue_send.FLAG: "1", queue_send.OWNER: ME}, None, why_not=None, send=None) is None
    assert not [t for t in threading.enumerate() if t.name == "cos-queue-send"]


def test_chief_of_staff_starts_it_only_with_the_switch(h, monkeypatch):
    assert h.hist.on_waiting is None and h.cos._start_queue_send() is None
    monkeypatch.setenv(queue_send.FLAG, "1")
    monkeypatch.setenv(queue_send.OWNER, ME)
    thread = h.cos._start_queue_send()
    try:
        assert thread.is_alive() and h.hist.on_waiting is not None and thread.sender.principal == ME
    finally:
        thread.stop()
        thread.join(5)


def test_the_switch_is_in_the_staging_file_and_in_no_production_file():
    named = {p.name for p in REPO.glob("docker-compose*.yml") if queue_send.FLAG in p.read_text()}
    assert named == {"docker-compose.staging.yml"}
    text = (REPO / "docker-compose.staging.yml").read_text()
    service = text.split("\n  cos-scheduler:\n")[1].split("\n  vault-ask:\n")[0]
    assert "- COS_QUEUE_SEND=${COS_QUEUE_SEND:-0}" in service and text.count("COS_QUEUE_SEND=") == 1


def test_a_held_request_among_other_words_is_asked_from_the_server_and_only_a_later_yes_answers_it(h, monkeypatch):
    """Issue 1109. Held lines run with no page: the question is the platform's, and a yes held before it was asked is not its answer."""
    from core.model_routes import CATALOGUE_VAR, load_catalogue
    from domains.cos import model_route
    catalogue = load_catalogue()
    for route in catalogue["routes"]:
        if route["route_id"] in ("plan-openai-strong", "plan-openai-mid"):
            route["offered"]["cos"] = "available"
    catalogue["roles"]["cos-conversation"]["route"] = "plan-openai-strong"
    (h.folder.parent / "routes.json").write_text(json.dumps(catalogue))
    monkeypatch.setenv(CATALOGUE_VAR, str(h.folder.parent / "routes.json"))
    _hold(h, 1, "ok, let's switch to Sol and try that out")
    _hold(h, 2, "yes")
    s = h.sender()
    assert _go(h, s) == "sending" and _turns(h)[0]["reply_text"].startswith("Switch this conversation to GPT-6 Sol")
    assert h.cos._test_sent == []
    assert _go(h, s) == "sending" and h.cos._test_sent[-1][0] == "yes"            # written before the question: ordinary words
    assert not model_route.selection(h.hist, h.cid).get("chosen")
    _hold(h, 3, "Switch to Sol - Robert approves")
    assert _go(h, s) == "sending"
    time.sleep(1.1)                                                               # the record's stamps are whole seconds
    _hold(h, 4, "yes")
    assert _go(h, s) == "sending" and "now uses GPT-6 Sol" in _turns(h)[-1]["reply_text"]
    assert model_route.selection(h.hist, h.cid)["route_id"] == "plan-openai-mid"
