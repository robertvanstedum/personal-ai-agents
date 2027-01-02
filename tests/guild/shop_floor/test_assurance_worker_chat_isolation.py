"""Master Craftsman refuses the worker ordinary chats and other runs."""
from floor_helpers import load_portal, write_headers  # noqa: F401

RUN_A = "runaaaaaa"
RUN_B = "runbbbbbb"


def test_mc_worker_api_refuses_owner_chat_and_other_run(load_portal, monkeypatch):
    from minimoi_portal import assurance_signin
    monkeypatch.setattr(
        assurance_signin, "is_worker",
        lambda user, environ=None, now=None: isinstance(user, dict) and user.get("username") == "assurance-worker",
    )
    portal = load_portal()
    owner = portal.owner()
    token = portal.csrf(owner)
    made = owner.post("/guild-next/api/v1/conversations",
                      json={"idempotency_key": "owner-chat-key-01", "record_mode": "on_record"},
                      headers=write_headers(token))
    assert made.status_code in {200, 201}, made.data
    owner_id = made.get_json()["conversation"]["id"]

    worker = portal.client(assurance_signin.worker_session_user())
    listed = worker.get("/guild-next/api/v1/conversations?assurance_run=" + RUN_A)
    assert listed.status_code == 200, listed.data
    assert owner_id not in [row.get("id") for row in listed.get_json().get("conversations") or []]
    notes = worker.get("/guild-next/api/v1/notes?conversation=" + owner_id + "&assurance_run=" + RUN_A)
    assert notes.status_code == 404
    bare = worker.get("/guild-next/api/v1/conversations")
    assert bare.status_code == 403

    worker_token = portal.csrf(worker)
    first = worker.post("/guild-next/api/v1/conversations?assurance_run=" + RUN_A,
                        json={"idempotency_key": "worker-run-a-key", "record_mode": "on_record"},
                        headers=write_headers(worker_token))
    second = worker.post("/guild-next/api/v1/conversations?assurance_run=" + RUN_B,
                         json={"idempotency_key": "worker-run-b-key", "record_mode": "on_record"},
                         headers=write_headers(worker_token))
    assert first.status_code in {200, 201} and second.status_code in {200, 201}, (first.data, second.data)
    a = first.get_json()["conversation"]["id"]
    b = second.get_json()["conversation"]["id"]
    only_a = worker.get("/guild-next/api/v1/conversations?assurance_run=" + RUN_A).get_json()["conversations"]
    ids = [row.get("id") for row in only_a]
    assert a in ids and b not in ids
    crossed = worker.get("/guild-next/api/v1/notes?conversation=" + b + "&assurance_run=" + RUN_A)
    assert crossed.status_code == 404
    wrote = worker.post("/guild-next/api/v1/notes?assurance_run=" + RUN_A,
                        json={"conversation_id": owner_id, "text": "worker write",
                              "idempotency_key": "worker-owner-write-01"},
                        headers=write_headers(worker_token))
    assert wrote.status_code == 404
    owner_list = owner.get("/guild-next/api/v1/conversations")
    assert owner_list.status_code == 200
    owner_ids = [row.get("id") for row in owner_list.get_json().get("conversations") or []]
    assert owner_id in owner_ids
    assert a not in owner_ids and b not in owner_ids
