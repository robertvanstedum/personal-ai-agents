"""Spec 770 cases 10–14, real signed send route with a held fake stream."""
import json
import threading
import time
from uuid import uuid4

import pytest
from test_history_wiring import cos
from test_cos_signed_writes_gate import signed, OWNER
from domains.cos import send_now, history
from domains.cos.files import CosFiles


def post(app, body):
    path = "/ui/send"
    data = json.dumps(body).encode()
    return app.app.test_client().post(path, headers={**OWNER, **signed("owner:1", path, data)}, data=data)


@pytest.fixture
def dev(cos, monkeypatch, tmp_path):
    for k,v in dict(MINIMOI_ENV="staging", MINIMOI_ROLE="standby", MINIMOI_COS_FLOW="1").items():
        monkeypatch.setenv(k,v)
    cos.cid = cos._history.ensure_default()["conversation_id"]
    cos.fences = []
    monkeypatch.setattr(cos, "_stop_history_turn", cos.fences.append)
    for name in ("inbox","outbox"):
        (tmp_path/name).mkdir()
    monkeypatch.setattr(cos,"_cos_files",CosFiles(tmp_path/"inbox",tmp_path/"outbox","/in","/out"))
    return cos


def command(app, text, **fields):
    return dict(request_id=str(uuid4()), conversation_id=app.cid, text=text, **fields)


def test_interrupt_keeps_partial_and_prioritizes_without_overlap(dev,monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []
    def chat(prompt, context, tools):
        calls.append((prompt,context))
        if len(calls)==1:
            send_now.fragment("Unfinished two-minute specification")
            started.set()
            assert release.wait(6)
            return "late reply"
        return "Left to finish the decision. Continue with 30 seconds."
    monkeypatch.setattr(dev._backend,"call_backend",chat)
    old = command(dev,"Write the timing specification",background=True)
    old_tid = history.turn_id_for(old["request_id"])
    original = post(dev,old)
    assert original.status_code == 202 and started.wait(3)
    upload=dev._cos_files.save_upload("window.txt", b"30 seconds")
    queued = [command(dev,"First note"), command(dev,"Second note"), command(dev,"Use 30 seconds")]
    for i,q in enumerate(queued):
        dev._history.queue_add(1, **q, attachments=[upload] if i==2 else [])
    data = dict(queued[-1],send_now=True,from_queue=True,interrupt_turn=old_tid,
                attachments=[upload["file_id"]],background=True)
    try:
        assert post(dev,dict(data,background=False,text="changed words")).status_code==400
        assert post(dev,dict(data,background=False,interrupt_turn="t-"+"a"*32)).status_code==400
        assert post(dev,dict(data,background=False,attachments=[])).status_code==400
        assert not dev.fences
        now = post(dev,data)
        assert now.status_code == 202
        for _ in range(120):
            if len(dev._history.queue(1))==2:break
            time.sleep(.01)
        assert [r["text"] for r in dev._history.queue(1)]==["First note","Second note"]
        stopped,new=dev._history.turns(dev.cid)["items"]
        assert stopped["failure_code"]=="owner_stop" and "Unfinished two-minute" in stopped["reply_text"]
        assert new["status"]=="pending" and new["user_text"]=="Use 30 seconds"
        assert dev.fences==[old_tid] and len(calls)==1
    finally:
        release.set()
    for _ in range(160):
        answer=dev.app.test_client().get("/ui/turn/"+now.json["turn"]).json
        if answer.get("state")=="done":break
        time.sleep(.01)
    assert answer["history"]["reply_saved"]
    assert len(calls)==2 and "window.txt" in calls[1][0]
    assert "Unfinished two-minute" in calls[1][1]["catch_up"] and "Write the timing" in calls[1][1]["catch_up"]
    assert calls[1][1]["binding"]["read_only"]
    assert "late reply" not in str(dev._history.turns(dev.cid))
    assert post(dev,dict(data,background=False)).json["history"]["replayed"]
    assert len(calls)==2 and dev.fences==[old_tid]


def test_voice_and_pending_approval_untouched(dev):
    voice = dict(schema="minimoi.cos.send/1", conversation_id=dev.cid, turn_id="t-"+"d"*32,channel="voice",text="speaking")
    dev._history.begin(voice)
    assert post(dev,command(dev,"yes",send_now=True)).status_code==200
    assert dev._history.turn(dev.cid,voice["turn_id"])["status"]=="pending"
    assert dev._test_sent[-1][1]["binding"]["read_only"] and not dev.fences
    # SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 3: a command sent with Send now is no longer refused. It is held
    # first, the reply is not stopped, and the platform carries it out when the reply ends (tests/cos/test_held_lines.py).
    for text in ["/new", "/file write bad.md\nhello", "/note save this"]:
        held = post(dev,command(dev,text,send_now=True))
        assert held.status_code==200 and held.get_json()["command_first"] is True
    assert not dev.fences and dev._history.turn(dev.cid,voice["turn_id"])["status"]=="pending"


def test_stop_during_generation_records_owner_stop_without_late_answer(dev, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(dev, "_bindings", SimpleNamespace(revoke=lambda *a: True))
    started, release = threading.Event(), threading.Event()
    calls = []

    def chat(prompt, context, tools):
        calls.append(prompt)
        send_now.fragment("Unfinished generation fragment")
        started.set()
        assert release.wait(6)
        return "late saved reply that must not become the answer"

    monkeypatch.setattr(dev._backend, "call_backend", chat)
    body = command(dev, "Write the long answer", background=True)
    tid = history.turn_id_for(body["request_id"])
    pending = post(dev, body)
    assert pending.status_code == 202 and started.wait(3)
    assert send_now.partial_for(dev.cid, tid) == "Unfinished generation fragment"
    path = f"/ui/history/conversations/{dev.cid}/turns/{tid}/stop"
    data = b"{}"
    stopped = dev.app.test_client().post(path, headers={**OWNER, **signed("owner:1", path, data)}, data=data)
    assert stopped.status_code == 200 and stopped.json["stop_requested"] is True
    assert stopped.json["turn"]["failure_code"] == "owner_stop"
    assert "Unfinished generation fragment" in (stopped.json["turn"].get("reply_text") or "")
    release.set()
    handle = pending.json["turn"]
    for _ in range(160):
        answer = dev.app.test_client().get("/ui/turn/" + handle).json
        if answer.get("state") == "done":
            break
        time.sleep(.01)
    assert answer.get("state") == "done"
    assert answer.get("history", {}).get("failure_code") == "owner_stop"
    assert answer.get("history", {}).get("reply_saved") is False
    assert "late saved reply" not in str(answer.get("reply") or "")
    recorded = dev._history.turn(dev.cid, tid)
    assert recorded["failure_code"] == "owner_stop" and recorded["status"] == "failed"
    assert recorded["user_text"] == "Write the long answer"
    assert "late saved reply" not in (recorded.get("reply_text") or "")
    assert "Unfinished generation fragment" in (recorded.get("reply_text") or "")
    again = post(dev, dict(body, background=False))
    assert again.status_code == 409
    assert len(calls) == 1


def test_completed_turn_wins_and_feature_is_dev_only(dev,monkeypatch):
    first=post(dev,command(dev,"hello")).json
    ask=command(dev,"Correction",interrupt_turn=first["history"]["turn_id"], send_now=True)
    assert post(dev,ask).status_code==200 and not dev.fences
    monkeypatch.setenv("MINIMOI_ENV","production")
    assert post(dev,command(dev,"never",send_now=True)).status_code==400


def test_signed_default_chat_wait_does_not_block_other_chat(dev, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from core.lead_wake import lane

    waiting = threading.Event()

    class ObservedLane(lane.Lane):
        def hold(self, *, blocking, conversation_id=None, review=False):
            if blocking and conversation_id == dev.cid:
                waiting.set()
            return super().hold(blocking=blocking, conversation_id=conversation_id, review=review)

    slot = ObservedLane(tmp_path / "locks", environment="dev", lead="cos", split=True)
    monkeypatch.setattr(lane, "configured_cos_lane", lambda: slot)
    assert history.backend_session(dev.cid) == "owner"
    b = dev._history.create("Other")["conversation_id"]
    first = command(dev, "Question in A")
    second = dict(command(dev, "Question in B"), conversation_id=b)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with slot.hold(blocking=False, conversation_id=dev.cid, review=True) as held:
            assert held
            pending = pool.submit(post, dev, first)
            assert waiting.wait(4)
            reply = pool.submit(post, dev, second).result(timeout=5)
            assert reply.status_code == 200
            assert dev._history.turn(b, history.turn_id_for(second["request_id"]))["status"] == "answered"
            assert not pending.done()
        assert pending.result(timeout=5).status_code == 200
    assert dev._history.turn(dev.cid, history.turn_id_for(first["request_id"]))["status"] == "answered"


@pytest.mark.parametrize("others", [0, 1, 5])
def test_send_now_stops_its_chat_and_leaves_lines_waiting_in_other_chats(dev, monkeypatch, others):
    """specs/in-flight-notes.md, section 16: the twin of Master Craftsman's tests (test_mc_send_now.py)."""
    started, release = threading.Event(), threading.Event()
    calls = []

    def chat(prompt, context, tools):
        calls.append(prompt)
        if len(calls) == 1:
            started.set()
            assert release.wait(6)
            return "late reply"
        return "Thirty seconds."

    monkeypatch.setattr(dev._backend, "call_backend", chat)
    old = command(dev, "Write the timing specification", background=True)
    old_tid = history.turn_id_for(old["request_id"])
    assert post(dev, old).status_code == 202 and started.wait(3)
    for i in range(others):
        cid = dev._history.create(f"Other {i}")["conversation_id"]
        dev._history.queue_add(1, **dict(command(dev, f"Waiting {i}"), conversation_id=cid), attachments=[])
    try:
        now = post(dev, command(dev, "Use 30 seconds", send_now=True, interrupt_turn=old_tid, background=True))
        assert now.status_code == 202
        for _ in range(200):
            if dev.fences:
                break
            time.sleep(.01)
        assert dev.fences == [old_tid] and len(calls) == 1          # stopped while the reply was still being written
    finally:
        release.set()
    for _ in range(200):
        answer = dev.app.test_client().get("/ui/turn/" + now.json["turn"]).json
        if answer.get("state") == "done":
            break
        time.sleep(.01)
    assert answer["history"]["reply_saved"] and len(calls) == 2 and "Use 30 seconds" in calls[1]
    assert [q["text"] for q in dev._history.queue(1)] == [f"Waiting {i}" for i in range(others)]
