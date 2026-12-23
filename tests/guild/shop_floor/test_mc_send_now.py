"""Spec 770 slice 3. Real MC HTTP, ledger gate, SQLite conversation, runtime adapter and fake relay."""
import json
import uuid

import pytest

from minimoi_portal.guild_ui.mc import send_now
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401
from floor_helpers import load_portal, write_headers  # noqa: F401
from test_mc_turn_queue_routes import API, FakeQueue, _dispatch, _keep, _ledger_on
from test_mc_streaming import HAPPY, _stream, _wait_idle, nd, streaming  # noqa: F401


class PriorityQueue(FakeQueue):
    def enqueue(self, **kw):
        admission = super().enqueue(**kw)
        if kw.get("send_now") and admission.entry is not None:
            info = admission.entry["outcome"]
            for row in self.rows:
                if row["state"] == "claimed" and row["conversation_id"] == kw["conversation_id"]:
                    info.update(previous_id=row["id"], previous_note=row["note_request_id"])
        return admission


def queue(client, token, text, now=False):
    note = _keep(client, token, text)
    return client.post(f"{API}/mc/turns", json={"queue": True, "send_now": now,
                       "record_mode": "on_record", "note_request_id": note["request_id"],
                       "request_id": "req-" + uuid.uuid4().hex}, headers=write_headers(token))


@pytest.mark.parametrize("confirmed", [True, False])
def test_stop_then_continue_with_context_only_after_confirmed_stop(streaming, monkeypatch, confirmed):
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    old = _keep(client, token, "Draft our window specification.")
    runtime = streaming.extra["runtime"]
    runtime.script = [nd({"t": "delta", "text": "A two minute window"}), "WAIT"] + HAPPY
    if not confirmed:
        monkeypatch.setattr(streaming.extra["services"].mc, "stop", lambda turn_id: runtime.stopped.set() or False)
    response = _stream(client, token, old["request_id"], "req-" + uuid.uuid4().hex)
    stream = iter(response.response)
    assert json.loads(next(stream))["t"] == "ack"
    assert json.loads(next(stream))["t"] == "delta"
    assert runtime.waiting.wait(5)
    assert queue(client, token, "And put it on the Board.").status_code == 202
    priority = queue(client, token, "Use thirty seconds.", True)
    assert priority.status_code == 202 and priority.get_json()["position"] == 1
    assert "_priority" not in priority.get_json()
    end = [json.loads(line) for line in b"".join(stream).decode().splitlines()][-1]
    _wait_idle()
    assert end["stop_acknowledged"] is confirmed and end["reply_note"] is None
    if not confirmed:
        assert q.barrier["reason"] == "unknown" and "stopped_note" not in end
        assert _dispatch(client, token, 3).status_code == 409
        return
    partial = end["stopped_note"]
    assert partial["author_kind"] == "platform" and "A two minute window" in partial["text"]
    assert q.finished[0][0] == "cancelled" and q.barrier is None
    assert _dispatch(client, token, 2).status_code == 409
    runtime.script = HAPPY
    result = _dispatch(client, token, 3, stream=True)
    assert result.status_code == 200
    list(result.response)
    _wait_idle()
    sent = json.dumps(runtime.posts[-1]["body"])
    for snippet in ("Draft our window", "A two minute window", "Use thirty seconds", "unfinished", "Do not repeat"):
        assert snippet in sent
    assert _dispatch(client, token, 3).status_code == 409
    assert q.rows[1]["state"] == "queued"


def test_priority_off_and_write_guard(streaming, monkeypatch):
    monkeypatch.setattr(send_now, "enabled", lambda: False)
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    assert queue(client, token, "test", True).status_code == 409
    assert not q.rows
    assert client.post(f"{API}/mc/turns/queue/1/now", json={}).status_code == 403


# ── SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 3: the line is sorted before the button ──────────────────

@pytest.mark.parametrize("words", ["dismiss W-12", "yes P-7K3M", "approve D-12", "yes S-AB23", "edit S-AB23: shorter", "/new",
                                   "add this to your register: the relay reads the database"])
def test_send_now_on_a_command_does_not_stop_the_reply_and_never_reaches_the_model(streaming, monkeypatch, words):
    """A platform command sent with Send now while a reply streams: priority shown, the reply runs to its end and is
    kept, the command then runs once through the platform, and the model is not called for it."""
    from minimoi_portal.guild_ui import api as guild_api
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    stops, ran = [], []
    monkeypatch.setattr(send_now, "request_stop", lambda *a, **k: stops.append(a) or "stopped")
    real = guild_api._platform_command
    monkeypatch.setattr(guild_api, "_platform_command", lambda found: ran.append(found[4]["text"]) or real(found))
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    runtime = streaming.extra["runtime"]
    runtime.script = [nd({"t": "delta", "text": "A two minute window"}), "WAIT"] + HAPPY
    old = _keep(client, token, "Draft our window specification.")
    response = _stream(client, token, old["request_id"], "req-" + uuid.uuid4().hex)
    stream = iter(response.response)
    assert json.loads(next(stream))["t"] == "ack" and json.loads(next(stream))["t"] == "delta"
    assert runtime.waiting.wait(5)
    assert queue(client, token, "And put it on the Board.").status_code == 202      # ordinary Send: held in order
    ran.clear()
    first = queue(client, token, words, True)
    body = first.get_json()
    assert first.status_code == 202 and body["command_first"] is True and body["position"] == 1
    assert body["message"] == "This command will run first when the reply ends." and "_priority" not in body
    assert stops == [] and not runtime.stopped.is_set()                              # nothing was interrupted
    runtime.gate.set()                                                               # the reply carries on to its end
    end = [json.loads(line) for line in b"".join(stream).decode().splitlines()][-1]
    _wait_idle()
    assert end.get("reply_note") and not end.get("stop_acknowledged")                # the reply finished and was kept
    posts = len(runtime.posts)
    assert _dispatch(client, token, 2).status_code == 409                            # the line behind it cannot pass
    done = _dispatch(client, token, 3, stream=True)
    assert done.status_code == 200, done.get_data(as_text=True)
    list(done.response)
    _wait_idle()
    assert ran == [words]                                                            # once, through the platform
    assert len(runtime.posts) == posts                                               # zero model dispatch for it
    assert q.rows[2]["state"] == "answered" and q.barrier is None
    assert _dispatch(client, token, 3).status_code == 409                            # and never a second time


def test_send_now_on_conversation_still_interrupts(streaming, monkeypatch):
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    stops = []
    monkeypatch.setattr(send_now, "request_stop", lambda *a, **k: stops.append(a) or "stopped")
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    body = queue(client, token, "Use thirty seconds, not two minutes.", True).get_json()
    assert "command_first" not in body and len(stops) == 1 and q.rows[0]["outcome"] == {"send_now": True}


def test_send_now_on_a_held_line_sorts_it_first(streaming, monkeypatch):
    """The control on a held line: a command is moved first and interrupts nothing; conversation interrupts."""
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    stops = []
    monkeypatch.setattr(send_now, "request_stop", lambda *a, **k: stops.append(a) or "stopped")
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    for words in ("A thought.", "dismiss W-12", "no D-12", "Another thought."):
        assert queue(client, token, words).status_code == 202
    now = lambda lid: client.post(f"{API}/mc/turns/queue/{lid}/now", json={}, headers=write_headers(token))
    for lid in (2, 3, 2):                                         # two commands, and the first clicked a second time
        r = now(lid)
        assert r.status_code == 202 and r.get_json()["command_first"] is True
        assert r.get_json()["message"] == "This command will run first when the reply ends."
    assert stops == []
    assert [r["id"] for r in q._waiting()] == [2, 3, 1, 4]        # in the order he sent them, ahead of the rest
    assert q.rows[1]["outcome"] == {"first": True}
    assert now(4).get_json().get("command_first") is None and len(stops) == 1


def test_streamed_conversation_lines_that_join_into_a_command_stay_conversation(streaming, monkeypatch):
    """The streaming dispatch path of the same guarantee (tests/guild/shop_floor/test_mc_held_lines.py): the joined
    words have the shape of a lesson command, and no command is tried."""
    from minimoi_portal.guild_ui import api as guild_api
    from minimoi_portal.guild_ui.mc import held_lines
    tried = []
    monkeypatch.setattr(guild_api, "_platform_command", lambda found: tried.append(found[4]["text"]) or None)
    q = PriorityQueue()
    _ledger_on(streaming, q)
    streaming.app.extensions["guild_ui_next"]["feature_environ"][held_lines.SWITCH] = "1"
    client = streaming.owner()
    token = streaming.csrf(client)
    for words in ("Remember:", "the owner prefers short replies"):
        assert queue(client, token, words).status_code == 202
    runtime = streaming.extra["runtime"]
    runtime.script = HAPPY
    result = _dispatch(client, token, 1, stream=True, together=[2])
    assert result.status_code == 200
    list(result.response)
    _wait_idle()
    sent = json.dumps(runtime.posts[-1]["body"])
    assert tried == [] and len(runtime.posts) == 1
    assert sent.index("Remember:") < sent.index("the owner prefers short replies") and "None of them is an approval" in sent
    assert [row["state"] for row in q.rows] == ["answered", "joined"]
    assert held_lines.line_ids(q.rows[0]) == [row["note_request_id"] for row in q.rows]


@pytest.mark.parametrize("fault", ["ledger", "note"])
def test_send_now_on_a_held_line_whose_kind_cannot_be_read_changes_nothing(streaming, monkeypatch, fault):
    """Codex's re-review, blocker 3: the ledger view (or the kept note) cannot be read while he presses Send now on a
    held command. The platform does not guess "conversation": nothing is promoted and no reply is stopped."""
    from minimoi_portal.guild_ui import api as guild_api
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    stops = []
    monkeypatch.setattr(send_now, "request_stop", lambda *a, **k: stops.append(a) or "stopped")
    q = PriorityQueue()
    _ledger_on(streaming, q)
    client = streaming.owner()
    token = streaming.csrf(client)
    assert queue(client, token, "A thought.").status_code == 202
    assert queue(client, token, "dismiss W-12").status_code == 202
    now = lambda: client.post(f"{API}/mc/turns/queue/2/now", json={}, headers=write_headers(token))
    with monkeypatch.context() as broken:
        if fault == "ledger":
            broken.setattr(q, "status", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("the ledger view failed")))
        else:
            broken.setattr(guild_api, "_conv_floor", lambda conv: (_ for _ in ()).throw(RuntimeError("the notes failed")))
        r = now()
        assert r.status_code == 503 and r.get_json()["error"] == "ledger_unavailable"
    assert stops == [] and not any(e[0] == "promote" for e in q.events)
    assert not q.rows[1].get("outcome") and [row["id"] for row in q._waiting()] == [1, 2]
    r = now()                                                    # the fault has passed: it is a command, held first
    assert r.status_code == 202 and r.get_json()["command_first"] is True and stops == []
