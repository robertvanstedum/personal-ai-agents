"""#882: the owner can change any Build Log item's status, including cancelling one opened by mistake, and comment on
it, from the Build Log page itself (the legacy /guild/build page and the Shop floor's). Every write goes through the
queue store's verified, journaled write with a receipt, behind the item's digest, with the existing guards."""
from __future__ import annotations

import json

import pytest

from domains.guild import queue_store as qs

from floor_helpers import write_headers
from floor_helpers import load_portal, staging  # noqa: F401  (pytest fixtures)

API = "/guild-next/api/v1"


# ── the queue store ───────────────────────────────────────────────────────────

@pytest.fixture
def queue(tmp_path):
    folder = tmp_path / "state" / "guild"
    folder.mkdir(parents=True)
    path = folder / "build_queue.json"
    path.write_bytes(qs.serialize([{"id": 169, "spec_title": "Opened by mistake", "status": "idea",
                                    "blocked_reason": None}]))
    return path


def _store(queue):
    return qs.QueueStore(queue, in_container=False, code_root=queue.parent.parent.parent / "code")


def _item(queue):
    return json.loads(queue.read_text())[0]


def test_a_comment_is_a_verified_journaled_write_and_leaves_the_status(queue):
    s = _store(queue)
    saved = s.add_comment(169, "  Opened by mistake; the bug is issue 881.  ", expect_item_digest=qs.item_digest(_item(queue)),
                          principal="robert", via="test", idempotency_key="comment-0001")
    assert saved.result == "saved" and saved.verified and saved.receipt_id
    item = _item(queue)
    assert item["status"] == "idea"
    assert [(c["text"], c["by"], c["via"]) for c in item["comments"]] == [
        ("Opened by mistake; the bug is issue 881.", "robert", "test")]
    again = s.add_comment(169, "Opened by mistake; the bug is issue 881.", expect_item_digest="0" * 64,
                          principal="robert", via="test", idempotency_key="comment-0001")
    assert again.repeated and again.receipt_id == saved.receipt_id and len(_item(queue)["comments"]) == 1
    entry = s.item_journal(169)[-1]
    assert entry["op"] == "comment" and entry["comment"] == "Opened by mistake; the bug is issue 881."
    assert entry["receipt_id"] == saved.receipt_id and entry["principal"] == "robert"


def test_a_second_comment_keeps_the_first_and_a_stale_page_changes_nothing(queue):
    s = _store(queue)
    seen = qs.item_digest(_item(queue))
    s.add_comment(169, "first", expect_item_digest=seen, principal="robert", idempotency_key="comment-a001")
    stale = s.add_comment(169, "from an old page", expect_item_digest=seen, principal="robert",
                          idempotency_key="comment-a002")
    assert stale.result == "conflict" and [c["text"] for c in _item(queue)["comments"]] == ["first"]
    s.add_comment(169, "second", expect_item_digest=qs.item_digest(_item(queue)), principal="robert",
                  idempotency_key="comment-a003")
    assert [c["text"] for c in _item(queue)["comments"]] == ["first", "second"]


@pytest.mark.parametrize("text", ["", "   ", None, "x" * (qs.COMMENT_MAX + 1)])
def test_an_empty_or_overlong_comment_is_refused_and_nothing_is_written(queue, text):
    before = queue.read_bytes()
    out = _store(queue).add_comment(169, text, expect_item_digest=qs.item_digest(_item(queue)), principal="robert")
    assert out.result == "invalid" and queue.read_bytes() == before


def test_a_mistaken_item_can_be_cancelled_from_any_status(queue):
    s = _store(queue)
    saved = s.save_status(169, "cancelled", expect_item_digest=qs.item_digest(_item(queue)), principal="robert",
                          idempotency_key="cancel-169-01")
    assert saved.result == "saved" and _item(queue)["status"] == "cancelled"


# ── the legacy Build Log page (/guild/build) ──────────────────────────────────

MC_ITEM = {"id": 169, "spec_title": "Opened by mistake", "spec_file": None, "status": "idea", "blocked_reason": None,
           "last_transition_at": "2026-12-09T20:30:00+00:00", "summary": "Robert's words: x\n\nMaster Craftsman's first pass: y",
           "source": {"conversation": "c-1", "note": "n-1", "sha256": "0" * 64, "chars": 1, "via": "typed"},
           "owner_words": "x", "first_pass": {"by": "master-craftsman", "revision": 1, "text": "y"}}


@pytest.fixture
def legacy(tmp_path, monkeypatch, portal_client):
    import minimoi_portal.app as portal_app
    folder = tmp_path / "runtime" / "guild"
    folder.mkdir(parents=True)
    path = folder / "build_queue.json"
    path.write_bytes(qs.serialize([dict(MC_ITEM)]))
    monkeypatch.setattr(portal_app, "_GUILD_QUEUE_PATH", str(path))
    monkeypatch.setattr(qs, "_running_in_container", lambda: False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(portal_app._requests, "post", lambda *a, **k: None)
    with portal_client.session_transaction() as session:
        session["user"] = {"username": "owner", "tier": "owner", "display_name": "Robert", "auth_id": 1}
    yield path
    with portal_client.session_transaction() as session:
        session.clear()


def _fields(page: str, action: str) -> dict:
    import html as _html
    import re
    start = page.index(f'action="{action}"')
    chunk = page[start:page.index("</form>", start)]
    return {n: _html.unescape(v) for n, v in re.findall(r'<input type="hidden" name="(\w+)"[^>]*value="([^"]*)"', chunk)}


def _result(response):
    from urllib.parse import parse_qs, urlparse
    assert response.status_code == 302
    return {k: v[0] for k, v in parse_qs(urlparse(response.headers["Location"]).query).items()}


def test_the_build_log_page_offers_status_and_comment_for_an_item_mc_opened(portal_client, legacy):
    page = portal_client.get("/guild/build?status=all").data.decode()
    status = _fields(page, "/guild/build/items/169/status")
    comment = _fields(page, "/guild/build/items/169/comment")
    assert status["expect_item_digest"] == comment["expect_item_digest"] == qs.item_digest(MC_ITEM)
    assert status["csrf_token"] and status["idempotency_key"] and comment["idempotency_key"]
    assert '<option value="cancelled"' in page and 'name="comment"' in page


def test_the_owner_cancels_and_comments_from_the_build_log_page(portal_client, legacy):
    page = portal_client.get("/guild/build?status=all").data.decode()
    referer = {"Referer": "http://localhost/guild/build?status=all"}
    said = portal_client.post("/guild/build/items/169/comment", headers=referer,
                              data={**_fields(page, "/guild/build/items/169/comment"),
                                    "comment": "Opened by mistake; tracked as issue 881."})
    assert _result(said)["save"] == "saved" and _result(said)["receipt"]
    page = portal_client.get("/guild/build?status=all").data.decode()
    assert "Opened by mistake; tracked as issue 881." in page and "data-item-comment" in page
    done = portal_client.post("/guild/build/items/169/status", headers=referer,
                              data={**_fields(page, "/guild/build/items/169/status"), "status": "cancelled", "note": ""})
    result = _result(done)
    assert result["save"] == "saved" and result["item"] == "169" and result["receipt"]
    item = json.loads(legacy.read_text())[0]
    assert item["status"] == "cancelled" and item["owner_words"] == "x"            # MC's capture kept whole
    assert [c["text"] for c in item["comments"]] == ["Opened by mistake; tracked as issue 881."]


def test_a_comment_without_the_form_token_or_with_no_words_changes_nothing(portal_client, legacy):
    page = portal_client.get("/guild/build?status=all").data.decode()
    fields = _fields(page, "/guild/build/items/169/comment")
    before = legacy.read_bytes()
    assert _result(portal_client.post("/guild/build/items/169/comment",
                                      data={**fields, "csrf_token": "wrong", "comment": "hi"}))["save"] == "csrf"
    assert _result(portal_client.post("/guild/build/items/169/comment", data={**fields, "comment": "  "}))["save"] == "invalid"
    assert _result(portal_client.post("/guild/build/items/169/comment",
                                      data={**fields, "expect_item_digest": "", "comment": "hi"}))["save"] == "stale"
    assert legacy.read_bytes() == before


def test_a_guest_cannot_comment(portal_client, legacy):
    with portal_client.session_transaction() as session:
        session["user"] = {"username": "guest1", "tier": "guest"}
    before = legacy.read_bytes()
    r = portal_client.post("/guild/build/items/169/comment", data={"comment": "hi"})
    assert r.status_code in (302, 403) and legacy.read_bytes() == before


# ── the Shop floor Build Log (/guild-next) ────────────────────────────────────

def _items(portal):
    return {i["id"]: i for i in json.loads(portal.queue_path.read_text())}


def _comment(portal, client, token, item_id, text, key, digest=None, mode="on_record"):
    body = {"comment": text, "expect_item_digest": digest or qs.item_digest(_items(portal)[item_id]),
            "idempotency_key": key}
    return client.post(f"{API}/queue/items/{item_id}/comment", json=body, headers=write_headers(token, mode=mode))


def test_a_comment_through_the_api_is_saved_with_a_receipt_and_shown(staging):
    client = staging.owner()
    token = staging.csrf(client)
    r = _comment(staging, client, token, 12, "Opened by mistake.", "cmt-api-0001")
    body = r.get_json()
    assert r.status_code == 200 and body["result"] == "saved" and body["receipt_id"] and body["verified"]
    assert body["item"]["comments"][0]["text"] == "Opened by mistake." and body["item"]["status"] == "in_build"
    again = _comment(staging, client, token, 12, "Opened by mistake.", "cmt-api-0001", digest="0" * 64).get_json()
    assert again["repeated"] and again["receipt_id"] == body["receipt_id"]
    listed = next(i for i in client.get(f"{API}/queue?scope=all").get_json()["items"] if i["id"] == 12)
    assert [c["text"] for c in listed["comments"]] == ["Opened by mistake."]
    j = client.get(f"{API}/queue/items/12/journal").get_json()["journal"]
    assert j[-1]["op"] == "comment" and j[-1]["comment"] == "Opened by mistake." and j[-1]["via"] == "guild-next"


def test_api_comment_writes_keep_every_guard(staging):
    client = staging.owner()
    token = staging.csrf(client)
    before = staging.queue_path.read_bytes()
    assert _comment(staging, client, "wrong-token", 12, "hi there", "cmt-guard-001").status_code == 403
    assert _comment(staging, client, token, 12, "hi there", "cmt-guard-002", mode="off_record").status_code == 409
    assert _comment(staging, client, token, 12, "   ", "cmt-guard-003").status_code == 422
    assert _comment(staging, client, token, 12, "x" * (qs.COMMENT_MAX + 1), "cmt-guard-004").status_code == 422
    assert _comment(staging, client, token, 12, "hi there", "cmt-guard-005", digest="0" * 64).status_code == 409
    assert _comment(staging, client, token, 999, "hi there", "cmt-guard-006", digest="0" * 64).status_code == 404
    assert staging.queue_path.read_bytes() == before
    for other in (staging.guest(), staging.client()):
        r = other.post(f"{API}/queue/items/12/comment", json={"comment": "x", "idempotency_key": "cmt-guard-007"},
                       headers=write_headers(token))
        assert r.status_code in (302, 401, 403)
    assert staging.queue_path.read_bytes() == before


def test_the_shop_floor_build_log_drawer_has_status_and_comment_controls():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[3] / "minimoi_portal/guild_ui/static/js/build_log.js").read_text()
    assert "statusBlock(r), commentBlock(r)" in js
    assert "`/queue/items/${r.id}/comment`" in js and "expect_item_digest: r.item_digest" in js
