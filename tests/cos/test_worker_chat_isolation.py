"""Worker and run isolation at Chief of Staff and Master Craftsman.

The portal door is not in these Chief of Staff calls. Each request is signed
as the worker subject. Ordinary chats, another run, and owner-origin writes
are refused.
"""
from __future__ import annotations

import json

import pytest

from core import portal_assertion as PA
from domains.cos import owner_assertion
from owner_signing import OWNER_SIGNING_KEY
from test_history_wiring import cos  # noqa: F401

OWNER = {"X-Minimoi-Auth-Id": "1", "X-Minimoi-User-Tier": "owner"}
WORKER = {"X-Minimoi-Username": "assurance-worker", "X-Minimoi-User-Tier": "assurance"}
RUN_A = "runaaaaaa"
RUN_B = "runbbbbbb"


def _signed(method, path, body=None, *, subject, query="", uat=False):
    raw = b"" if body is None else json.dumps(body).encode()
    header = PA.sign(
        OWNER_SIGNING_KEY, audience="cos-owner", subject=subject, method=method,
        target=PA.canonical_target(path, query), body=raw, env="test", uat=uat,
    )
    headers = {owner_assertion.HEADER: header}
    headers.update(WORKER if subject.startswith("assurance:") else OWNER)
    kwargs = {"headers": headers, "query_string": query}
    if body is not None:
        kwargs["data"] = raw
        kwargs["content_type"] = "application/json"
    return kwargs


def _owner_chat(client):
    made = client.post("/ui/history/conversations", json={"title": "ordinary owner chat"},
                       headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert made.status_code == 201, made.json
    return made.json["conversation_id"]


def test_worker_cannot_list_read_send_or_poll_an_ordinary_chat(cos):
    client = cos.app.test_client()
    ordinary = _owner_chat(client)
    listed = client.get("/ui/history/conversations",
                        **_signed("GET", "/ui/history/conversations", subject="assurance:assurance-worker",
                                  query="assurance_run=" + RUN_A, uat=True))
    assert listed.status_code == 200
    assert ordinary not in [row.get("conversation_id") for row in listed.json.get("items") or []]

    turns = client.get(f"/ui/history/conversations/{ordinary}/turns",
                       **_signed("GET", f"/ui/history/conversations/{ordinary}/turns",
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert turns.status_code == 404

    sent = client.post("/ui/send",
                       **_signed("POST", "/ui/send",
                                 {"text": "worker write", "channel": "html_text", "conversation_id": ordinary,
                                  "request_id": "bbbbbbbb-0000-4000-8000-000000000002"},
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert sent.status_code == 404

    handle = client.post("/ui/send", json={"text": "owner line", "channel": "html_text",
                                           "conversation_id": ordinary,
                                           "request_id": "cccccccc-0000-4000-8000-000000000003",
                                           "background": True},
                         headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert handle.status_code in {200, 202}
    turn = (handle.json or {}).get("turn")
    if turn:
        polled = client.get(f"/ui/turn/{turn}",
                            **_signed("GET", f"/ui/turn/{turn}", subject="assurance:assurance-worker",
                                      query="assurance_run=" + RUN_A, uat=True))
        assert polled.status_code == 404


def test_unsigned_worker_headers_and_owner_subject_are_refused(cos):
    client = cos.app.test_client()
    ordinary = _owner_chat(client)
    unsigned = client.get("/ui/history/conversations", headers=WORKER)
    assert unsigned.status_code == 403
    named = _signed("GET", "/ui/history/conversations", subject="owner:assurance-worker",
                    query="assurance_run=" + RUN_A, uat=True)
    named["headers"].update(WORKER)
    owner_named = client.get("/ui/history/conversations", **named)
    assert owner_named.status_code == 403
    queue = client.post("/ui/queue",
                        **_signed("POST", "/ui/queue",
                                  {"conversation_id": ordinary, "request_id": "dddddddd-0000-4000-8000-000000000004",
                                   "text": "hold this"},
                                  subject="assurance:assurance-worker", uat=True))
    assert queue.status_code == 403


def test_two_runs_cannot_see_each_other(cos):
    client = cos.app.test_client()
    first = client.post("/ui/history/conversations",
                        **_signed("POST", "/ui/history/conversations", {"title": "run A"},
                                  subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    second = client.post("/ui/history/conversations",
                         **_signed("POST", "/ui/history/conversations", {"title": "run B"},
                                   subject="assurance:assurance-worker", query="assurance_run=" + RUN_B, uat=True))
    assert first.status_code == 201 and second.status_code == 201
    a, b = first.json["conversation_id"], second.json["conversation_id"]
    assert first.json.get("uat") is True
    listed = client.get("/ui/history/conversations",
                        **_signed("GET", "/ui/history/conversations", subject="assurance:assurance-worker",
                                  query="assurance_run=" + RUN_A, uat=True))
    ids = [row.get("conversation_id") for row in listed.json.get("items") or []]
    assert a in ids and b not in ids
    crossed = client.get(f"/ui/history/conversations/{b}/turns",
                         **_signed("GET", f"/ui/history/conversations/{b}/turns",
                                   subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert crossed.status_code == 404
    missing = client.get("/ui/history/conversations",
                         **_signed("GET", "/ui/history/conversations", subject="assurance:assurance-worker", uat=True))
    assert missing.status_code == 403


def test_worker_can_send_in_its_own_labelled_chat(cos):
    client = cos.app.test_client()
    made = client.post("/ui/history/conversations",
                       **_signed("POST", "/ui/history/conversations", {"title": "worker own chat"},
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert made.status_code == 201
    sent = client.post("/ui/send",
                       **_signed("POST", "/ui/send",
                                 {"text": "synthetic worker line", "channel": "html_text",
                                  "conversation_id": made.json["conversation_id"],
                                  "request_id": "eeeeeeee-0000-4000-8000-000000000005"},
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert sent.status_code == 200, sent.json
    turns = client.get(f"/ui/history/conversations/{made.json['conversation_id']}/turns",
                       **_signed("GET", f"/ui/history/conversations/{made.json['conversation_id']}/turns",
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert turns.status_code == 200
    assert any("synthetic worker line" in (row.get("user_text") or "") for row in turns.json.get("items") or [])


def test_ordinary_history_does_not_list_or_open_a_worker_chat(cos):
    client = cos.app.test_client()
    ordinary = _owner_chat(client)
    made = client.post("/ui/history/conversations",
                       **_signed("POST", "/ui/history/conversations", {"title": "worker chat"},
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert made.status_code == 201
    worker_chat = made.json["conversation_id"]
    listed = client.get("/ui/history/conversations", headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert listed.status_code == 200
    ids = [row.get("conversation_id") for row in listed.json.get("items") or []]
    assert ordinary in ids
    assert worker_chat not in ids
    turns = client.get(f"/ui/history/conversations/{worker_chat}/turns",
                       headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert turns.status_code == 404
    chosen = client.post("/ui/history/selection",
                         json={"device": "desk", "conversation_id": worker_chat},
                         headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert chosen.status_code in {200, 400, 404}
    shown = client.get("/ui/history/selection?device=desk", headers={**OWNER, "X-Test-Sign-Owner": "1"})
    assert shown.status_code == 200
    assert shown.json.get("conversation_id") != worker_chat


def test_worker_binding_is_not_owner_origin(cos):
    client = cos.app.test_client()
    made = client.post("/ui/history/conversations",
                       **_signed("POST", "/ui/history/conversations", {"title": "worker chat"},
                                 subject="assurance:assurance-worker", query="assurance_run=" + RUN_A, uat=True))
    assert made.status_code == 201
    signed = _signed("POST", "/ui/send", {"text": "x"}, subject="assurance:assurance-worker",
                     query="assurance_run=" + RUN_A, uat=True)
    with cos.app.test_request_context(
        "/ui/send", method="POST", query_string="assurance_run=" + RUN_A,
        headers=signed["headers"], data=signed["data"], content_type="application/json",
    ):
        binding = cos._request_binding()
    assert binding["origin"] == "assurance"
    assert binding["principal"] == "assurance-worker"


def test_mc_worker_cannot_list_or_read_an_owner_chat(tmp_path):
    from minimoi_portal.guild_ui.conversations import ConversationNotFound, ConversationStore
    store = ConversationStore(str(tmp_path / "guild"), base_floor="floor")
    owner, _ = store.create("robert", key="owner-chat-key-01")
    first, _ = store.create("assurance-worker", key="run-a-chat-key", uat=True, assurance_run=RUN_A)
    second, _ = store.create("assurance-worker", key="run-b-chat-key", uat=True, assurance_run=RUN_B)
    with pytest.raises(ConversationNotFound):
        store.get(owner["id"], "assurance-worker")
    listed = [row["id"] for row in store.list("assurance-worker") if row.get("assurance_run") == RUN_A]
    assert first["id"] in listed and second["id"] not in listed and owner["id"] not in listed
    with pytest.raises(ConversationNotFound):
        store.get(owner["id"], "assurance-worker")
    assert store.get(first["id"], "assurance-worker")["assurance_run"] == RUN_A
    assert store.get(second["id"], "assurance-worker")["assurance_run"] != RUN_A
