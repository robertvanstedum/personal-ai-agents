"""Use the existing signed Flask write gate, not just the application service."""
import json
from uuid import uuid4

from test_cos_signed_writes_gate import signed
from test_work_files import chat, cos, folders, HEADERS


def test_signed_owner_route_and_lost_acknowledgement(chat):
    app, _, cid = chat
    client = app.app.test_client()
    send = dict(conversation_id=cid, request_id=str(uuid4()), text="/file write approved.txt\nBound owner text")
    body = json.dumps(send).encode()
    assert client.post("/ui/send", data=body, headers={**HEADERS, **signed("owner:someone-else", "/ui/send", body)}).status_code == 403
    def post(raw):
        return client.post("/ui/send", data=raw, headers={**HEADERS, **signed("owner:robert", "/ui/send", raw)})
    first = post(body)
    assert first.status_code==200, first.json
    second=post(body)
    assert second.json["history"]["replayed"]
    assert first.json["files"]==second.json["files"]
    assert client.get("/ui/"+second.json["files"][0]["url"], headers=HEADERS).data==b"Bound owner text"
    assert post(json.dumps(dict(send,text=send["text"]+" ")).encode()).status_code==409
    url = "/ui/files?conversation_id=" + cid
    assert first.json["files"][0] in client.get(url, headers=HEADERS).json["files"]
    assert first.json["files"][0] not in client.get(url+"x", headers=HEADERS).json["files"]
    assert not app._test_sent
