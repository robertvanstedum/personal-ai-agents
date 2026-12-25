"""Smoke test inside a network-isolated copy of the portal image."""
from pathlib import Path
from minimoi_portal import auth
import json

auth.AUTH_DIR = Path("/tmp")
(auth.AUTH_DIR / "users.json").write_text(json.dumps({"users":[{"username":"fixture","tier":"owner"}]}))
from minimoi_portal.app import app
client = app.test_client()
url = "https://dev.minimoi.ai"
assert client.get("/app/handoffs",base_url=url).status_code==302
for tier in ("family","owner"):
    with client.session_transaction(base_url=url) as session:
        session["user"]={"username":"fixture","tier":tier,"display_name":"Fixture"}
    response=client.get("/app/handoffs",base_url=url)
    if tier=="family":
        assert response.status_code in (302,403,404)
    else:
        assert response.status_code==200 and response.data.count(b"Audit reference")==8
        assert b"/app/handoffs" in client.get("/dashboard",base_url=url).data
        assert client.post("/app/handoffs",base_url=url).status_code==405
print("PASS exact portal image, owner access, family denial, dashboard, eight receipts, write denied")
from core.mc_tools import card_reads, staging_receipt
from types import SimpleNamespace as NS
from minimoi_portal.guild_ui import custody
assert card_reads.enabled() and staging_receipt.read() is None
claim=NS(ledger_id=1,generation=1)
assert card_reads.restrict(NS(claim=claim),dict(author_kind="owner"),NS(result=dict(
    operation=dict(type="send_card",state="proposed",cards=["synthetic"]))))==(1,1)
assert card_reads.allowed(claim,"minimoi_live_status") and not card_reads.allowed(claim,"minimoi_issue_create")
from minimoi_portal.guild_ui import card_context, send_cards
assert card_context.candidate("yes edit it and say read the chat")
assert hasattr(send_cards.Store, "revise_context")

from core.partner_work import drill
from core.mc_tools import tasks_adapter,host_files,vault_search,technical_partner
import tempfile
with tempfile.TemporaryDirectory() as folder:
    result=drill(Path(folder)/"drill.sqlite")
    assert result["passed"] and len(result["cases"])>=11
    print("PASS isolated checkpoint and evidence scenarios",len(result["cases"]))
