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
    def _waiting(self):
        return sorted(super()._waiting(), key=lambda row: not row.get("send_now"))

    def enqueue(self, **kw):
        admission = super().enqueue(**kw)
        if kw.get("send_now"):
            info = admission.entry["outcome"] = {"send_now": True}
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
