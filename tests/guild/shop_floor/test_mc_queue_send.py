"""The server sends the owner's waiting message when no page does (mc_queue_send.py; issue 1064,
specs/in-flight-notes.md, section 17). The real portal, routes, floor store, conversations, ledger gate and turn path,
a fake runtime behind the real OpenClaw adapter, and the in-memory queue of test_mc_turn_queue_routes.py with the
ledger's own rule for what may go (TurnLedger.heads). The claim itself, raced on Postgres: test_mc_queue_send_postgres.py.
No network, no model call."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import threading
from types import SimpleNamespace

import pytest

from minimoi_portal.guild_ui import api as guild_api
from minimoi_portal.guild_ui import mc_queue_send as mqs
from minimoi_portal.guild_ui.mc import held_lines
from minimoi_portal.guild_ui.mc.turn_ledger import LedgerUnavailable, TurnLedger

from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401  (pytest fixtures)
from test_mc_streaming import StreamRuntime, _fresh_dispatch_state  # noqa: F401  (pytest fixture)
from test_mc_turn_ledger_routes import _ledger_on, owner
from test_mc_turn_queue_routes import FakeQueue, _dispatch, _queue
from test_mc_turns import API, FakeRuntime, Resp, _keep, _openclaw, _turn_on, write_headers
from test_mc_upload_reading import _doc, _new
from test_uat_chat_marker import _door


class Queue(FakeQueue):
    """FakeQueue with the sender's read, judged by the real rule; counts the looks."""

    def __init__(self, barrier=None, split=False):
        super().__init__(barrier)
        self.rule, self.looks, self.down = TurnLedger(lambda: None, split=split), 0, False
        self.lock = threading.RLock()

    def waiting_heads(self, principal):
        self.looks += 1
        if self.down:
            raise LedgerUnavailable("unavailable")
        with self.lock:
            mine = [{"kind": "typed", **r} for r in self.rows if r["principal"] == principal]
            waiting = [{"kind": "typed", **r} for r in self._waiting() if r["principal"] == principal]
        paused = {r["conversation_id"] for r in mine} if self.barrier else set()
        return self.rule.heads([r for r in mine if r["state"] == "claimed"], waiting, paused)

    def claim_queued(self, *a, **kw):
        with self.lock:                                     # the database decides one claim at a time
            admission = super().claim_queued(*a, **kw)
        if admission.entry is not None:
            admission.entry.setdefault("kind", "typed")
        return admission


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _setup(floored, runtime, q=None, **env):
    q = q or Queue()
    services = _turn_on(floored, _openclaw(runtime))
    _ledger_on(floored, q)
    client, token = owner(floored)
    principal = _keep(client, token, "first")["who"]
    mount = floored.app.extensions["guild_ui_next"]
    mount["feature_environ"] = {**mount["feature_environ"], mqs.FLAG: "1", mqs.OWNER: principal, **env}
    clock = Clock()

    def sender(spawn=lambda fn: fn()):
        return mqs.Sender(app=floored.app, mount=mount, services=services, principal=principal, clock=clock, spawn=spawn)
    return SimpleNamespace(portal=floored, app=floored.app, mount=mount, services=services, runtime=runtime, q=q, client=client,
                           token=token, principal=principal, clock=clock, sender=sender)


@pytest.fixture
def held(floored):
    return _setup(floored, FakeRuntime())


def _wait(h, text="And the budget?", **kw):
    where = {"conversation_id": kw["cid"]} if kw.get("cid") else {}
    r = _queue(h.client, h.token, _keep(h.client, h.token, text, **where)["request_id"], **kw)
    return r.get_json()["ledger_id"]


def _look(h, s, after=0.0):
    h.clock.now += after
    return s.run_once()


def _states(h):
    return [r["state"] for r in h.q.rows]


# ── the page is closed; an open page keeps priority ───────────────────────────

def test_with_no_page_the_waiting_messages_are_sent_in_order_one_at_a_time_and_kept(held):
    for words in ("What about cost?", "And timing?"):
        _wait(held, words)
    s = held.sender()
    assert _look(held, s) == "waiting" and held.runtime.sent == []
    assert _look(held, s, mqs.GRACE_S) == "sending" and _states(held) == ["answered", "queued"]
    assert _look(held, s) == "waiting"                                       # the next one has its own grace
    assert _look(held, s, mqs.GRACE_S) == "sending" and _states(held) == ["answered", "answered"]
    assert _look(held, s) == "idle"
    asked = [post["body"]["messages"][0]["content"] for post in held.runtime.sent]
    assert len(asked) == 2 and "What about cost?" in asked[0] and "And timing?" in asked[1]
    notes = held.client.get(f"{API}/notes").get_json()["notes"]
    assert len([n for n in notes if n["author_kind"] == "agent"]) == 2       # the answers are there when he opens the page


def test_a_page_that_sends_within_the_grace_goes_first(held):
    lid, s = _wait(held), held.sender()
    _look(held, s)
    assert _look(held, s, mqs.GRACE_S - 0.1) == "waiting" and held.runtime.sent == []
    assert _dispatch(held.client, held.token, lid).get_json()["status"] == "answered"
    assert _look(held, s, 60) == "idle" and len(held.runtime.sent) == 1


def test_the_grace_starts_when_the_running_turn_ends_not_when_the_message_was_queued(held):
    held.q.rows.append({"id": 1, "state": "claimed", "queued_at": None, "principal": held.principal, "note_request_id": "n-run",
                        "conversation_id": "c-aaaaaaaaaaaa", "turn_request_id": "t-run", "kind": "typed", "claim_generation": 1})
    _wait(held)
    s = held.sender()
    for _ in range(5):
        assert _look(held, s, 60) == "waiting"
    held.q.rows[0]["state"] = "answered"
    assert _look(held, s, 1) == "waiting" and _look(held, s, mqs.GRACE_S - 1) == "waiting"
    assert held.runtime.sent == [] and _look(held, s, 1) == "sending" and len(held.runtime.sent) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_the_server_sends_what_the_page_would_have_sent(floored, monkeypatch, stream):
    """The same words, context, tools and session: a context block that reads the request would silently vanish in a
    worker, and a tool binder that saw no owner turn would bind none."""
    seen, binds = [], []
    real = guild_api._fresh_kept_owner_conversation

    def fresh(*a, **kw):
        seen.append(real(*a, **kw))
        return seen[-1]
    monkeypatch.setattr(guild_api, "_fresh_kept_owner_conversation", fresh)

    def binder(*a, **kw):
        from minimoi_portal.guild_ui.mc_tools_wiring import NO_BINDING
        binds.append({k: v for k, v in kw.items() if k in ("principal", "conversation_id")})
        return NO_BINDING
    monkeypatch.setattr("minimoi_portal.guild_ui.mc_tools_wiring.binder", binder)
    h = _setup(floored, StreamRuntime() if stream else FakeRuntime(), MINIMOI_GUILD_REGISTERS="1")
    h.services.mc_stream = stream
    cid = _new(h.client, h.token)
    doc = _doc(h.client, h.token, cid, b"Total is 4200 EUR.")
    doc = doc if isinstance(doc, str) else doc["id"]
    # The first is only so that what a chat is told once (what was said elsewhere) has been told.
    for i, lid in enumerate([_wait(h, "Summarise the file", cid=cid, ids=[doc]) for _ in range(3)][:2]):
        _dispatch(h.client, h.token, lid, stream=stream).get_data()
        _wait_finished(h, i + 1)
    s = h.sender()
    _look(h, s)
    assert _look(h, s, mqs.GRACE_S) == "sending"
    _wait_finished(h, 3)
    posts = (h.runtime.posts if stream else h.runtime.sent)[1:]
    binds, seen = binds[1:], seen[-2:]
    assert len(posts) == 2 and posts[0]["url"] == posts[1]["url"] and "4200 EUR" in json.dumps(posts[1]["body"])
    page, server = (re.sub(r"boundary: [0-9a-f]{12}", "boundary", json.dumps(p["body"])) for p in posts)   # random per turn
    assert page == server
    assert set(posts[0]["headers"]) == set(posts[1]["headers"])
    assert len(binds) == 2 and binds[0] == binds[1] == {"principal": h.principal, "conversation_id": cid}
    assert len(seen) >= 2 and all(c and c["record_mode"] == "on_record" for c in seen)
    assert [f[0] for f in h.q.finished] == ["answered"] * 3


def _wait_finished(h, count):
    import time
    end = time.monotonic() + 5
    while len(h.q.finished) < count and time.monotonic() < end:
        time.sleep(0.01)
    assert len(h.q.finished) == count


def test_a_platform_command_is_carried_out_as_from_the_page(held, monkeypatch):
    """A command the platform answers itself: its author is the owner under the name his note carries, no model."""
    got = []
    monkeypatch.setattr(guild_api, "_platform_command", lambda found: got.append((found[1], guild_api._author()))
                        or (guild_api.jsonify(status="answered", backend_kind="platform", reply_note=None, message="Done"), 200))
    _wait(held, "dismiss W-12")
    s = held.sender()
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    [(principal, author)] = got
    note = held.services.floor.get_note(held.q.rows[0]["note_request_id"])
    assert principal == held.principal
    assert author == guild_api.Author(held.principal, "owner", note["author_label"])
    assert _states(held) == ["answered"] and held.runtime.sent == []


def test_a_held_yes_to_a_proposal_is_carried_out_from_the_server(held, monkeypatch):
    """The owner's written yes, held and then sent with no page open, reaches the proposal it names, once."""
    from minimoi_portal.guild_ui import mc_tools_wiring
    done = []

    class Handler:
        def has_pending(self, cid, note_id):
            return True

        def handle(self, kind, *, conversation, turn_key, code=None):
            done.append((kind, code))
            return {"reply": f"Done: {code}.", "operation": {"type": "mc_tool_proposal", "state": "verified",
                                                             "operation_id": "op-1"}}

    def proposals(environ, **kw):
        assert kw["runner_away"]("codex") is None                    # it can be asked without a request
        return Handler()
    monkeypatch.setattr(mc_tools_wiring, "settings", lambda environ: {"principal": held.principal})
    monkeypatch.setattr(mc_tools_wiring, "proposals", proposals)
    monkeypatch.setattr(mc_tools_wiring, "proposal_reader", lambda services, principal: None)
    _wait(held, "yes P-7K3M")
    s = held.sender()
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert done == [("confirm", "P-7K3M")] and _states(held) == ["answered"]


@pytest.mark.parametrize("on", [False, True])
def test_held_lines_are_answered_together_only_as_from_the_page(held, on):
    if on:
        held.mount["feature_environ"][held_lines.SWITCH] = "1"
    for words in ("Delete the old branch", "Wait, keep it", "And tell me what is on it"):
        _wait(held, words)
    s = held.sender()
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert _states(held) == (["answered", "joined", "joined"] if on else ["answered", "queued", "queued"])


def test_the_offer_stops_where_the_page_stops():
    row = lambda i, cid="c-1", **marks: {"id": i, "conversation_id": cid, "outcome": marks or None}
    head = row(1)
    assert mqs._together(head, [row(2), row(3), row(4, first=True), row(5)]) == [2, 3]
    assert mqs._together(head, [row(2, "c-2"), row(3)]) == []
    assert mqs._together(head, [row(i) for i in range(2, 9)]) == [2, 3, 4, 5]


def test_with_one_line_per_chat_a_busy_or_paused_chat_does_not_hold_the_others():
    """Split and pair admission: what is ready is judged chat by chat, as the claim judges it."""
    row = lambda i, cid, kind="typed": {"id": i, "conversation_id": cid, "kind": kind, "outcome": None}
    can = lambda rule, active, paused=(): [(h["entry"]["id"], h["can"], len(h["rest"])) for h in rule.heads(
        active, [row(5, "a"), row(6, "b"), row(7, "a"), row(8, "c")], set(paused))]
    pair = TurnLedger(lambda: None, split=True, pair=True)
    assert can(pair, [row(1, "a")], ["b"]) == [(6, "paused", 0), (8, "ready", 0), (5, "busy", 1)]
    assert {c for _, c, _ in can(pair, [row(1, "a"), row(2, "z")])} == {"busy"}          # both places are taken
    assert can(TurnLedger(lambda: None), []) == [(5, "ready", 3)]                        # one line for the owner
    assert can(TurnLedger(lambda: None), [], ["a"]) == [(5, "paused", 3)]


# ── once only ─────────────────────────────────────────────────────────────────

def test_a_page_and_two_servers_at_once_send_it_once(held):
    lid = _wait(held)
    jobs = []
    senders = [held.sender(jobs.append), held.sender(jobs.append)]           # two processes see the same head
    for s in senders:
        _look(held, s)
    held.clock.now += mqs.GRACE_S
    assert [s.run_once() for s in senders] == ["sending", "sending"]
    page = held.portal.app.test_client()
    with held.client.session_transaction() as mine, page.session_transaction() as theirs:
        theirs.update(mine)
    jobs.append(lambda: _dispatch(page, held.token, lid))
    gate = threading.Barrier(3)
    threads = [threading.Thread(target=lambda j=j: (gate.wait(), j())) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(held.runtime.sent) == 1 and _states(held) == ["answered"]
    assert len([e for e in held.q.events if e[0] == "claim_queued"]) == 3


def test_one_process_never_starts_a_second_send_in_the_same_chat(held):
    _wait(held)
    s = held.sender(lambda fn: None)                          # started, and slow to claim
    _look(held, s)
    assert _look(held, s, mqs.GRACE_S) == "sending"
    assert _look(held, s, 1000) == "waiting"


def test_cancelled_just_before_the_claim_is_not_sent(held):
    lid, jobs = _wait(held), []
    s = held.sender(jobs.append)
    _look(held, s)
    assert _look(held, s, mqs.GRACE_S) == "sending"
    r = held.client.post(f"{API}/mc/turns/queue/{lid}/cancel", json={}, headers=write_headers(held.token))
    assert r.status_code == 200
    jobs.pop()()
    assert held.runtime.sent == [] and _states(held) == ["cancelled"] and held.q.finished == []


# ── pause and refusals ────────────────────────────────────────────────────────

def test_a_pause_stops_the_line_until_continue(held):
    held.q.barrier = {"ledger_id": 41, "reason": "unknown"}
    _wait(held)
    s = held.sender()
    assert _look(held, s) == "paused" and _look(held, s, 1000) == "paused" and held.runtime.sent == []
    held.q.barrier = None
    assert _look(held, s) == "waiting" and _look(held, s, mqs.GRACE_S) == "sending" and _states(held) == ["answered"]


def test_a_failed_answer_pauses_and_the_next_message_is_not_sent(floored):
    h = _setup(floored, FakeRuntime(answer=lambda body, headers: Resp(500, "{}")))
    _wait(h), _wait(h)
    s = h.sender()
    _look(h, s)
    _look(h, s, mqs.GRACE_S)
    assert h.q.rows[0]["state"] in ("failed", "unknown") and h.q.rows[1]["state"] == "queued"
    assert _look(h, s, 1000) == "paused" and len(h.runtime.sent) == 1


def test_a_passing_refusal_keeps_it_first_and_it_is_tried_again_more_and_more_slowly(floored):
    class Away(FakeRuntime):
        def get(self, url, **kw):
            return Resp(503, "{}")
    held = _setup(floored, Away())
    _wait(held)
    s, sent = held.sender(), []
    for _ in range(200):
        if _look(held, s, mqs.INTERVAL_S) == "sending":
            sent.append(held.clock.now)
    assert _states(held) == ["queued"] and held.runtime.sent == [] and held.q.barrier is None and held.q.finished == []
    assert 4 <= len(sent) <= 7 and sent[2] - sent[1] > sent[1] - sent[0] >= mqs.RETRY_FIRST_S


def test_a_lasting_refusal_is_recorded_failed_and_pauses(held):
    _wait(held)
    held.q.rows[0]["note_request_id"] = "note-that-is-gone"
    s = held.sender()
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert _states(held) == ["failed"] and held.q.barrier and held.runtime.sent == []


# ── never more permissive than the page ───────────────────────────────────────

def _held_back(h, caplog, why):
    s = h.sender()
    with caplog.at_level("INFO"):
        _look(h, s)
        _look(h, s, mqs.GRACE_S)
        _look(h, s, 1000)
    lines = [r.getMessage() for r in caplog.records if "not sent by the server" in r.getMessage()]
    assert len(lines) == 1 and f"({why})" in lines[0] and "secret budget" not in caplog.text
    assert _states(h) == ["queued"] and h.runtime.sent == [] and not [e for e in h.q.events if e[0] == "claim_queued"]


def _edit_chat(h, cid, **fields):
    path = h.portal.queue_path.parent / "conversations" / f"{cid}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


@pytest.mark.parametrize("fields", [{"record_mode": "off_record"}, {"record_mode": None}, {"private": True}])
def test_a_chat_that_is_not_on_the_record_is_left_to_the_page(held, caplog, monkeypatch, fields):
    from minimoi_portal.guild_ui.conversations import conversations_of
    cid = _new(held.client, held.token)
    _wait(held, "the secret budget", cid=cid)
    store = type(conversations_of(held.services))
    real = store.get
    monkeypatch.setattr(store, "get", lambda self, *a, **kw: {**real(self, *a, **kw), **fields})
    _held_back(held, caplog, "chat_not_on_record")


def test_a_note_that_is_not_on_the_record_is_left_to_the_page(held, caplog, monkeypatch):
    _wait(held, "the secret budget")
    store = type(held.services.floor)
    real = store.get_note
    monkeypatch.setattr(store, "get_note", lambda self, rid: {**real(self, rid), "record_mode": None})
    _held_back(held, caplog, "note_not_on_record")


def test_unreadable_records_turns_off_or_a_reply_that_needs_a_page_leave_it_in_line(held, caplog, monkeypatch):
    _wait(held, "the secret budget")
    store = type(held.services.floor)
    with monkeypatch.context() as m:
        m.setattr(store, "get_note", lambda self, rid: (_ for _ in ()).throw(OSError("down")))
        _held_back(held, caplog, "note_unreadable")
    caplog.clear()
    held.services.mc_turns = False
    _held_back(held, caplog, "mc_turns_off")
    caplog.clear()
    held.services.mc_turns = True
    held.mount["jobs"] = object()                             # jobs without MC's tools: a reply line may need the request
    _held_back(held, caplog, "reply_may_need_a_page")


def test_another_principals_line_is_never_read_or_sent(held):
    _wait(held)
    held.q.rows[0]["principal"] = "someone"
    assert _look(held, held.sender()) == "idle"


def test_a_server_turn_is_refused_off_the_record_and_inside_a_request(held):
    for bad in (("", None, "on_record"), ("robert", None, "off_record"), ("robert", None, None)):
        with pytest.raises(ValueError):
            guild_api.ServerTurn(*bad)
    sent = guild_api.ServerTurn("someone-else", None, "on_record")
    with held.app.test_request_context("/"):
        guild_api.g.mc_server_turn = sent
        assert guild_api._server_turn() is None               # a request always speaks for itself
        with pytest.raises(RuntimeError):
            guild_api.send_waiting_for_owner(held.services, sent, 1, [])


def test_a_uat_chat_goes_only_while_its_session_could_and_keeps_its_mark(held, caplog, monkeypatch):
    cid = _new(held.client, held.token)
    _edit_chat(held, cid, uat=True)
    _wait(held, "the secret budget", cid=cid)
    held.q.rows[0]["queued_at"] = datetime.now(timezone.utc).isoformat()
    _held_back(held, caplog, "uat_session_over")              # the door is closed here, as in production
    caplog.clear()
    _door(monkeypatch)
    held.q.rows[0]["queued_at"] = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    _held_back(held, caplog, "uat_session_over")
    held.q.rows[0]["queued_at"] = datetime.now(timezone.utc).isoformat()
    marks = []
    monkeypatch.setattr(guild_api, "_stream_turn", lambda found, turn: pytest.fail("streaming is off here"))
    answer = guild_api._answer_turn
    monkeypatch.setattr(guild_api, "_answer_turn", lambda found, turn: marks.append(found[2].get("uat")) or answer(found, turn))
    s = held.sender()
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert marks == [True] and _states(held) == ["answered"]


# ── restart, cost and the switch ──────────────────────────────────────────────

def test_after_a_restart_what_waits_is_sent_once(held):
    _wait(held)
    before = held.sender()
    _look(held, before)
    after = held.sender()                                     # a new process: it remembers nothing
    assert _look(held, after, mqs.GRACE_S) == "waiting" and held.runtime.sent == []
    assert _look(held, after, mqs.GRACE_S) == "sending" and _look(held, after) == "idle" and len(held.runtime.sent) == 1


def test_a_ledger_that_does_not_answer_sends_nothing_and_the_grace_starts_again(held):
    _wait(held)
    s = held.sender()
    _look(held, s)
    held.q.down = True
    assert _look(held, s, mqs.GRACE_S) == "unavailable"
    held.q.down = False
    assert _look(held, s) == "waiting" and held.runtime.sent == []


def test_the_thread_looks_once_then_sleeps_until_something_waits(held, monkeypatch):
    monkeypatch.setattr(mqs, "INTERVAL_S", 0.02)
    monkeypatch.setattr(mqs, "GRACE_S", 0.05)
    done = threading.Event()
    s = mqs.Sender(app=held.app, mount=held.mount, services=held.services, principal=held.principal,
                   spawn=lambda fn: (fn(), done.set()))
    thread = mqs.SenderThread(s)
    thread.start()
    try:
        assert not done.wait(0.3) and held.q.looks == 1       # nothing waits: no second look
        _wait(held)
        s.poked.set()                                         # TurnLedger.on_waiting (on Postgres in the other file)
        assert done.wait(10) and len(held.runtime.sent) == 1
    finally:
        thread.stop()
        thread.join(5)
    assert not thread.is_alive()


def test_switched_off_there_is_no_thread_and_nothing_is_read(held):
    before = {t.name for t in threading.enumerate()}
    for value in ("", "0", "off", None):
        held.mount["feature_environ"][mqs.FLAG] = value
        assert mqs.attach(held.app, "guild_ui_next", held.services) is None
        assert held.sender().run_once() == "off"
    assert held.q.looks == 0 and "mc_queue_sender" not in held.mount and {t.name for t in threading.enumerate()} == before


def test_switched_on_without_the_ledger_or_an_owner_nothing_runs(held):
    from minimoi_portal.guild_ui.mc import ledger_gate
    env = dict(held.mount["feature_environ"])
    for missing in (mqs.OWNER, ledger_gate.FLAG):
        held.mount["feature_environ"] = {k: v for k, v in env.items() if k != missing}
        assert mqs.attach(held.app, "guild_ui_next", held.services) is None
    assert held.q.looks == 0


def test_switched_on_the_mount_starts_it_and_the_ledger_can_wake_it(held):
    s = mqs.attach(held.app, "guild_ui_next", held.services)
    try:
        assert s.principal == held.principal and held.services.turn_ledger.on_waiting == s.poked.set
    finally:
        held.mount["mc_queue_send_thread"].stop()
        held.mount["mc_queue_send_thread"].join(5)


def test_the_switch_is_in_the_staging_file_and_in_no_production_file():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    assert f"{mqs.FLAG}=${{{mqs.FLAG}:-0}}" in (root / "docker-compose.staging.yml").read_text()
    for path in root.glob("docker-compose*.yml"):
        assert "prod" not in path.name or mqs.FLAG not in path.read_text()


def test_a_held_request_among_other_words_is_asked_from_the_server_and_only_a_later_yes_answers_it(held, monkeypatch, tmp_path):
    """Issue 1109. Waiting lines run with no page: the platform asks, and a yes kept before its question is not the answer."""
    import json
    from core.model_routes import CATALOGUE_VAR, load_catalogue
    doc = load_catalogue()
    next(r for r in doc["routes"] if r["route_id"] == "api-xai-mid")["offered"]["mc"] = "available"
    (tmp_path / "routes.json").write_text(json.dumps(doc))
    monkeypatch.setenv(CATALOGUE_VAR, str(tmp_path / "routes.json"))
    _wait(held, "ok, let's switch to Grok 4.6 and try that out")
    _wait(held, "yes")
    s = held.sender()

    def last():
        return held.services.floor.list_notes(limit=1).data["notes"][0]["text"]
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert last().startswith("Switch this conversation to Grok 4.6, paid per use (API)?") and held.runtime.sent == []
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert _states(held) == ["answered", "answered"] and "now uses" not in last()          # an ordinary message to MC
    _wait(held, "Switch to Grok 4.6 - Robert approves")
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    _wait(held, "yes")
    _look(held, s)
    _look(held, s, mqs.GRACE_S)
    assert "now uses Grok 4.6, paid per use (API)" in last()
