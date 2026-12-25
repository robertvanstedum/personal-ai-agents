"""T10g: two Confer chats overlap under split. Codex inbox/test_interactive_pair.py."""
import pytest, owner_signing
@pytest.fixture(autouse=True)
def signer(monkeypatch, tmp_path):
    owner_signing.install(monkeypatch, tmp_path / "signer")
from test_send_now import dev, cos, post, command, history, send_now, signed, OWNER
from core.lead_wake import lane
from types import SimpleNamespace
import threading, time


def test_independent_interactive_pair(dev, monkeypatch, tmp_path):
    slot = lane.Lane(tmp_path / "locks", environment="dev", lead="cos", split=True)
    monkeypatch.setattr(lane, "configured_cos_lane", lambda: slot)
    monkeypatch.setattr(dev, "_bindings", SimpleNamespace(revoke=lambda *a: True))
    a = dev._history.create("A", private=True)["conversation_id"]
    b = dev._history.create("B", private=True)["conversation_id"]
    start, other, release = threading.Event(), threading.Event(), threading.Event()
    def chat(prompt, context, tools):
        if "markerAAA" in prompt:
            send_now.fragment("A unfinished")
            start.set()
            assert release.wait(10)
            return "A late"
        other.set()
        return "B success"
    monkeypatch.setattr(dev._backend, "call_backend", chat)
    first = dict(command(dev, "markerAAA", background=True), conversation_id=a)
    second = dict(command(dev, "markerBBB", background=True), conversation_id=b)
    tid = history.turn_id_for(first["request_id"])
    try:
        assert post(dev, first).status_code == 202 and start.wait(3)
        assert post(dev, second).status_code == 202
        overlap = other.wait(2)
        path = f"/ui/history/conversations/{a}/turns/{tid}/stop"
        res = dev.app.test_client().post(path, headers={**OWNER, **signed("owner:1", path, b"{}")}, data=b"{}")
        assert res.status_code == 200 and res.json["stop_requested"]
    finally:
        release.set()
    for _ in range(100):
        rows = dev._history.turns(b)["items"]
        if rows and rows[0]["status"] != "pending":
            break
        time.sleep(.04)
    old = dev._history.turn(a, tid)
    print("overlap", overlap, "A", old["failure_code"], "B", rows[0]["status"])
    assert old["failure_code"] == "owner_stop" and "A late" not in str(old.get("reply_text"))
    assert rows[0]["reply_text"] == "B success"
    assert overlap, "B did not enter the backend before Stop A"
