"""F3 (partnership v1.1 B0-2; spec A02): every CoS write needs the portal's signed assertion, default deny. On the
real CoS app: a write with forwarded owner headers but no signature is refused on every browser route and on /chat;
Master Craftsman's service:mc signature is accepted on /chat only; a signed owner must match the forwarded owner;
token-authenticated /internal/ routes are untouched; /event admits only Guild's Design/Dev agent, by its own key."""
import io
import sys

import pytest

from core import portal_assertion as PA
from owner_signing import OWNER_SIGNING_KEY
from test_history_wiring import _load

OWNER = {"X-Minimoi-Auth-Id": "1", "X-Minimoi-User-Tier": "owner"}
UNSIGNED = {**OWNER, "X-Minimoi-Voice-Write-Verified": "1", "X-Test-Unsigned": "1"}


@pytest.fixture
def cos(monkeypatch, tmp_path):
    yield _load(monkeypatch, tmp_path, history_on=True)
    sys.modules.pop("domains.cos.chief_of_staff", None)


def signed(subject, path, body):
    return {"X-Portal-Owner-Assertion": PA.sign(OWNER_SIGNING_KEY, audience="cos-owner", subject=subject,
                                                method="POST", target=path, body=body, env="test"),
            "Content-Type": "application/json", "X-Test-Unsigned": "1"}


@pytest.mark.parametrize("path,kwargs", [
    ("/ui/send", {"json": {"text": "Delete the old room."}}),
    ("/chat", {"json": {"text": "Delete the old room."}}),
    ("/ui/upload", {"data": {"file": (io.BytesIO(b"x"), "a.txt")}, "content_type": "multipart/form-data"}),
    ("/ui/transcribe", {"data": {"audio": (io.BytesIO(b"x"), "a.webm")}, "content_type": "multipart/form-data"}),
    ("/ui/history/conversations", {"json": {"title": "x"}}),
    ("/ui/history/preferences", {"json": {"device": "desk", "picture": "faded"}}),
    ("/ui/history/partner-settings", {"json": {"voice": "xai", "revision": 0}}),
    ("/ui/history/selection", {"json": {"device": "desk", "conversation_id": "owner"}}),
    ("/ui/history/conversations/owner/turns/t-aaaaaaaa000040008000000000000001/stop", {"json": {}}),
    ("/ui/queue", {"json": {"conversation_id": "owner", "request_id": "bbbbbbbb-0000-4000-8000-000000000001", "text": "x"}}),
    ("/ui/queue/cancel", {"json": {"request_id": "bbbbbbbb-0000-4000-8000-000000000001"}}),
    ("/ui/queue/resume", {"json": {"conversation_id": "owner", "action": "send_rest"}}),
    ("/ui/pending/reply", {"json": {"conversation_id": "owner", "text": "approved"}}),
    ("/ui/pending/a-1/approve", {"json": {"conversation_id": "owner"}}),
    ("/ui/pending/a-1/drop", {"json": {"conversation_id": "owner"}}),
    ("/ui/pending/a-1/edit", {"json": {"conversation_id": "owner", "text": "x"}}),
])
def test_forwarded_owner_headers_alone_never_make_a_cos_write(cos, path, kwargs):
    r = cos.app.test_client().post(path, headers=UNSIGNED, **kwargs)
    assert r.status_code == 403 and r.get_json()["error"] == "not_allowed", (path, r.status_code)
    assert cos._test_sent == []                                       # no model turn ran


def test_mc_signed_chat_is_accepted_and_only_on_chat(cos):
    client = cos.app.test_client()
    body = b'{"text": "hello", "conversation_id": "guild-abc"}'
    assert client.post("/chat", data=body, headers=signed("service:mc", "/chat", body)).status_code == 200
    assert len(cos._test_sent) == 1
    send = b'{"text": "hello"}'
    assert client.post("/ui/send", data=send, headers=signed("service:mc", "/ui/send", send)).status_code == 403


def test_a_signed_owner_must_be_the_forwarded_owner(cos):
    client = cos.app.test_client()
    body = b'{"text": "hello"}'
    other = {**signed("owner:2", "/ui/send", body), **OWNER}
    assert client.post("/ui/send", data=body, headers=other).status_code == 403
    same = {**signed("owner:1", "/ui/send", body), **OWNER}
    assert client.post("/ui/send", data=body, headers=same).status_code == 200


def test_reads_and_internal_token_routes_are_not_gated(cos):
    client = cos.app.test_client()
    assert client.get("/ui/confer", headers={**OWNER, "X-Test-Unsigned": "1"}).status_code == 200
    receipt = client.post("/internal/model-gateway/receipt", json={}, headers={"X-Test-Unsigned": "1"})
    assert receipt.status_code == 401 and receipt.get_json() == {"error": "unauthorized"}   # its own token check


def test_event_takes_only_the_design_dev_agents_own_signature(cos, monkeypatch, tmp_path):
    """Cube slice 1: closed with no key; open to service:design-dev by its own key, which opens nothing else."""
    from domains.guild.agents import dev_agent
    client, body = cos.app.test_client(), b'{"source": "design_dev", "event_type": "ping"}'
    unsigned = {"Content-Type": "application/json", "X-Test-Unsigned": "1"}
    assert client.post("/event", data=body, headers=unsigned).status_code == 403
    assert client.post("/event", data=body, headers=signed("service:design-dev", "/event", body)).status_code == 403  # the portal's key
    monkeypatch.delenv("COS_EVENT_ASSERTION_KEY_FILE", raising=False)
    assert "X-Portal-Owner-Assertion" not in dev_agent._cos_event_headers(body)
    key = tmp_path / "event.key"
    key.write_text("event-1:" + "k" * 40)
    monkeypatch.setenv("COS_EVENT_ASSERTION_KEY_FILE", str(key))
    monkeypatch.setenv("COS_OWNER_ASSERTION_ENV", "test")
    headers = {**dev_agent._cos_event_headers(body), "X-Test-Unsigned": "1"}
    assert client.post("/event", data=body, headers=headers).status_code == 200
    assert client.post("/event", data=body, headers=headers).status_code == 403                       # a replay
    chat = b'{"text": "hello"}'
    stolen = PA.sign(PA.load_key(key), audience="cos-owner", subject="service:design-dev", method="POST", target="/chat",
                     body=chat, env="test")
    assert client.post("/chat", data=chat, headers={**unsigned, "X-Portal-Owner-Assertion": stolen}).status_code == 403
    assert cos._test_sent == []


# Every write route on the real CoS app, and how it is authorised. A new write route fails this test until it is
# placed here deliberately, so nothing new can slip under an exempt prefix unseen (F3 re-review N3).
KNOWN_WRITES = {
    "/ui/history/conversations/<conversation_id>/turns/<turn_id>/stop": "signed owner; durable tool fence and late-answer suppression",
    "/chat": "signed: owner, service:mc, or service:telegram (Telegram channel + owner session only)",
    "/ui/send": "signed owner", "/ui/upload": "signed owner", "/ui/transcribe": "signed owner",
    "/ui/history/conversations": "signed owner", "/ui/history/selection": "signed owner",
    "/ui/history/preferences": "signed owner", "/ui/history/partner-settings": "signed owner (#661: the owner's Voice for CoS)",
    "/event": "signed: service:design-dev, by its own key",
    "/internal/model-gateway/receipt": "own token",
    "/internal/cos/v1/mc-reply": "signed service:mc, this exact path, by the portal's key only (test_cos_send_to_mc.py)",
    "/api/realtime-voice/confer/bootstrap": "signed owner",
    "/ui/queue": "signed owner; a message is held; it goes from his page, or from the server when COS_QUEUE_SEND is on (test_queue_send.py)",
    "/ui/queue/cancel": "signed owner",
    "/ui/queue/resume": "signed owner; he resolves a pause on his held lines (retry, drop, send the rest)",
    # Saved for approval (spec 770, slice 1): his typed approval, drop or edit of an action that waits.
    "/ui/pending/reply": "signed owner", "/ui/pending/<action_id>/approve": "signed owner",
    "/ui/pending/<action_id>/drop": "signed owner", "/ui/pending/<action_id>/edit": "signed owner",
}
SELF_GATED = ("/api/realtime-voice/managed/", "/api/realtime-voice/direct/", "/ui/api/in-flight/")


def test_every_write_route_on_the_real_cos_app_is_accounted_for(cos):
    writes = sorted({rule.rule for rule in cos.app.url_map.iter_rules()
                     if set(rule.methods or ()) - {"GET", "HEAD", "OPTIONS"}})
    unknown = [w for w in writes if w not in KNOWN_WRITES and not w.startswith(SELF_GATED)]
    assert unknown == [], f"new CoS write routes need a deliberate F3 decision: {unknown}"


def test_stop_requires_matching_signed_owner_and_fences_exact_turn(cos,monkeypatch):
    from types import SimpleNamespace
    cid=cos._history.ensure_default()['conversation_id'];tid='t-aaaaaaaa000040008000000000000001'
    cos._history.begin({'schema':'minimoi.cos.send/1','conversation_id':cid,'turn_id':tid,'text':'Synthetic','channel':'web'})
    calls=[];monkeypatch.setattr(cos,'_bindings',SimpleNamespace(revoke=lambda *a:calls.append(a)))
    path=f'/ui/history/conversations/{cid}/turns/{tid}/stop';body=b'{}';client=cos.app.test_client()
    assert client.post(path,data=body,headers={**signed('owner:2',path,body),**OWNER}).status_code==403
    assert calls==[]
    result=client.post(path,data=body,headers={**signed('owner:1',path,body),**OWNER})
    assert result.status_code==200 and result.json['stop_requested']
    assert calls==[('aaaaaaaa-0000-4000-8000-000000000001','owner_stop')]
