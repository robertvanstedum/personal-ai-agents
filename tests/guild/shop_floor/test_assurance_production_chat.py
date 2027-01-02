"""Production worker chats are marked as tests. The worker cannot open the queue."""
from __future__ import annotations

import hashlib
import json

from floor_helpers import write_headers
from floor_helpers import load_portal  # noqa: F401
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401

from minimoi_portal import assurance_signin

API = "/guild-next/api/v1"
TOKEN = "abcdef0123456789" * 4
PRODUCTION = {
    "MINIMOI_ENV": "prod",
    "MINIMOI_ROLE": "production",
    "BASE_URL": "https://minimoi.ai",
    "MINIMOI_ASSURANCE_SIGNIN_SHA256": hashlib.sha256(TOKEN.encode()).hexdigest(),
}


def _door(monkeypatch):
    for key, value in PRODUCTION.items():
        monkeypatch.setenv(key, value)


def test_production_worker_chat_is_marked_and_queue_stays_closed(floored, monkeypatch):
    _door(monkeypatch)
    client = floored.client()
    signed = client.post("/assurance/sign-in", headers={assurance_signin.HEADER: TOKEN})
    assert signed.status_code == 200
    created = client.post(f"{API}/conversations?assurance_run=run-20270101", json=keyed(), headers=write_headers(floored.csrf(client)))
    assert created.status_code == 200, created.get_json()
    cid = created.get_json()["conversation"]["id"]
    record = json.loads((floored.queue_path.parent / "conversations" / f"{cid}.json").read_text())
    assert record["uat"] is True
    queue = client.get(f"{API}/queue")
    assert queue.status_code == 403
