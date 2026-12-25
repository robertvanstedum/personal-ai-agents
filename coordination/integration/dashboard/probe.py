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
