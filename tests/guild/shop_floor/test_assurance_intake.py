"""Exercise the kept MC note through the real platform handler and standing socket."""
from floor_helpers import load_portal
from floor_db_helpers import floor_db, floored, keyed
from test_mc_turns import turned, _keep, _ask
from tests.assurance.partner_rig import rig, verify


def test_mc_assurance_receipt(turned, monkeypatch):
    client=turned.owner()
    token=turned.csrf(client)
    def ask(text):
        note=_keep(client,token,text)
        response=_ask(client,token,note["request_id"])
        assert response.status_code==200,response.json
        assert response.json["backend_kind"]=="platform",response.json
        return response.json["reply_note"]["text"]
    with rig(monkeypatch,"MC") as calls:
        verify(ask,calls)
