"""Exercise the signed CoS route, durable history and the real standing socket."""
import json
from uuid import uuid4
from test_cos_signed_writes_gate import signed
from test_work_files import chat,cos,folders,HEADERS
from tests.assurance.partner_rig import rig, verify


def test_cos_assurance_receipt(chat,monkeypatch):
    app,_,cid=chat
    client=app.app.test_client()
    def ask(text):
        raw=json.dumps(dict(conversation_id=cid, request_id=str(uuid4()), text=text)).encode()
        result=client.post("/ui/send",data=raw,headers={**HEADERS,**signed("owner:robert","/ui/send",raw)})
        assert result.status_code==200,result.json
        assert result.json["history"]["reply_saved"]
        return result.json["reply"]
    with rig(monkeypatch,"CoS") as calls:
        verify(ask,calls)
    assert not app._test_sent
