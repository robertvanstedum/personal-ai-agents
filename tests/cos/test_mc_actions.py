"""specs/guild-actions.md: one Actions table for both partners. The desk field, MC as a second actor of the actions
tool, and MC's signed door on the CoS side."""
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

from domains.cos import in_flight, mc_actions
from domains.cos.store import actions_v2 as v2
from domains.cos.store.writer import StoreWriter

AT = datetime(2026, 12, 25, 7, 0, tzinfo=timezone.utc)


@pytest.fixture
def writer(tmp_path):
    return StoreWriter(tmp_path / "store", "dev")


def call(n=1):
    return v2.BoundCall(environment="dev", scope="owner", call_id=f"run-1:tool-{n}", at=AT)


def test_mc_opens_a_row_as_his_own_draft_on_his_desk(writer):
    out = v2.serve(writer, call(1), "open", {"title": "Morning work plan", "detail": "Job health notes first."},
                   actor="mc")
    assert out["status"] == 200, out
    row = out["body"]["row"]
    assert (row["opened_by"], row["with"], row["desk"], row["title_provenance"]) == ("mc", "mc", "mc", "agent_draft")
    assert row["comments"][0]["author"] == "mc" and row["comments"][0]["text"] == "Job health notes first."
    assert "cmd-mc-v2-" in (writer.root / "journal" / "journal.jsonl").read_text()


def test_a_row_without_a_desk_is_on_cos_desk_and_writes_no_field(writer):
    row = v2.serve(writer, call(1), "open", {"title": "Hers"})["body"]["row"]
    assert "desk" not in row and in_flight.desk_of(row) == "cos"
    listed = v2.serve(writer, call(2), "list", {})["body"]["items"]
    assert listed[0]["desk"] == "cos"


def test_the_model_cannot_choose_a_desk_or_an_actor(writer):
    assert v2.serve(writer, call(1), "open", {"title": "x", "desk": "cos"}, actor="mc")["body"]["error"] == "unexpected_fields"
    assert v2.serve(writer, call(2), "open", {"title": "x"}, actor="robert")["status"] == 403


def test_each_partner_reads_and_comments_everywhere_and_changes_only_its_own_desk(writer):
    hers = v2.serve(writer, call(1), "open", {"title": "Hers"})["body"]["row"]
    his = v2.serve(writer, call(2), "open", {"title": "His"}, actor="mc")["body"]["row"]
    assert v2.serve(writer, call(3), "get", {"item_id": hers["item_id"]}, actor="mc")["status"] == 200
    commented = v2.serve(writer, call(4), "comment", {"item_id": hers["item_id"], "revision": 1, "text": "Seen."}, actor="mc")
    assert commented["status"] == 200 and commented["body"]["row"]["comments"][0]["author"] == "mc"
    for actor, row, n in (("mc", hers, 5), ("cos", his, 6)):
        refused = v2.serve(writer, call(n), "update", {"item_id": row["item_id"], "revision": 2, "status": "doing"}, actor=actor)
        assert refused["status"] == 403 and refused["body"]["error"] == "other_desk"
        refused = v2.serve(writer, call(n + 10), "close", {"item_id": row["item_id"], "revision": 2, "outcome": "done"}, actor=actor)
        assert refused["body"]["error"] == "other_desk"
    assert v2.serve(writer, call(7), "close", {"item_id": his["item_id"], "revision": 1, "outcome": "done"}, actor="mc")["status"] == 200


def test_list_filters_by_desk_and_refuses_an_unknown_one(writer):
    v2.serve(writer, call(1), "open", {"title": "Hers"})
    v2.serve(writer, call(2), "open", {"title": "His"}, actor="mc")
    titles = lambda desk: [r["title"] for r in v2.serve(writer, call(3), "list", {"open_only": True, **desk})["body"]["items"]]
    assert sorted(titles({})) == ["Hers", "His"] and titles({"desk": "mc"}) == ["His"] and titles({"desk": "cos"}) == ["Hers"]
    assert v2.serve(writer, call(4), "list", {"desk": "guild"})["body"]["error"] == "invalid_desk"


# ---- the owner's page -------------------------------------------------------------------------------------------

def page(writer):
    app = Flask(__name__)
    app.register_blueprint(in_flight.create_blueprint(lambda: writer, is_owner=lambda: True, write_verified=lambda: True,
                                                      clock=lambda: AT))
    return app.test_client()


def test_the_owner_adds_a_row_on_mc_desk_from_the_guild_page_and_may_move_it(writer):
    c = page(writer)
    at = AT.isoformat()
    made = c.post("/ui/api/in-flight/open", json={"op_id": "op-aaaaaaaa", "at": at, "title": "Ask MC about backups", "desk": "mc"})
    assert made.status_code == 200 and made.get_json()["row"]["desk"] == "mc"
    plain = c.post("/ui/api/in-flight/open", json={"op_id": "op-bbbbbbbb", "at": at, "title": "For CoS"}).get_json()["row"]
    assert plain["desk"] == "cos" and "desk" not in writer.get("cos.in_flight", plain["item_id"])
    moved = c.post("/ui/api/in-flight/update", json={"op_id": "op-cccccccc", "at": at, "item_id": plain["item_id"], "desk": "mc"})
    assert moved.get_json()["row"]["desk"] == "mc"
    bad = c.post("/ui/api/in-flight/open", json={"op_id": "op-dddddddd", "at": at, "title": "x", "desk": "guild"})
    assert bad.status_code == 422
    assert {r["desk"] for r in c.get("/ui/api/in-flight").get_json()["open"]} == {"mc"}


# ---- MC's door ----------------------------------------------------------------------------------------------------

def door(writer, subject="service:mc", clock=None, remind=None):
    app = Flask(__name__)
    ticks = iter(AT + timedelta(seconds=n) for n in range(100))
    app.register_blueprint(mc_actions.create_blueprint(lambda: writer, verified_subject=lambda: subject, remind=remind,
                                                       clock=clock or (lambda: next(ticks))))
    return app.test_client()


OPEN = {"op": "open", "args": {"title": "Morning work plan"}, "call_id": "0b0e6a52-1111-4222-8333-444455556666"}


def test_door_serves_only_the_portal_signed_mc(writer):
    for subject in (None, "owner:1", "service:telegram"):
        assert door(writer, subject).post(mc_actions.PATH, json=OPEN).status_code == 403
    assert writer.docs("cos.in_flight") == []
    assert door(None).post(mc_actions.PATH, json=OPEN).status_code == 503


def test_door_writes_as_mc_and_a_repeat_opens_no_second_row(writer):
    c = door(writer)
    first = c.post(mc_actions.PATH, json=OPEN)
    assert first.status_code == 200 and first.get_json()["row"]["opened_by"] == "mc"
    again = c.post(mc_actions.PATH, json=OPEN)          # a later clock: the same operation, already applied
    assert again.status_code == 200 and again.get_json()["replayed"] is True
    assert again.get_json()["row"]["item_id"] == first.get_json()["row"]["item_id"]
    assert len(writer.docs("cos.in_flight")) == 1
    listed = c.post(mc_actions.PATH, json={"op": "list", "args": {"desk": "mc", "open_only": True}, "call_id": "read-0001"})
    assert listed.get_json()["open"] == 1


def test_door_refuses_a_body_that_names_an_actor_or_has_no_call_id(writer):
    c = door(writer)
    assert c.post(mc_actions.PATH, json=dict(OPEN, actor="cos")).status_code == 400
    assert c.post(mc_actions.PATH, json={"op": "open", "args": {"title": "x"}}).status_code == 400
    assert c.post(mc_actions.PATH, json=dict(OPEN, args={"title": "x", "by": "robert"})).status_code == 422


def test_a_dated_row_from_mc_is_handed_to_the_reminder(writer):
    seen = []
    c = door(writer, remind=lambda row: seen.append(row["item_id"]) or {"state": "kept"})
    out = c.post(mc_actions.PATH, json=dict(OPEN, args={"title": "Renew the certificate", "due": "2026-12-30"}))
    assert out.status_code == 200 and out.get_json()["reminder"] == {"state": "kept"} and len(seen) == 1


def test_the_portal_key_may_sign_mc_for_the_actions_path_only():
    from domains.cos import owner_assertion as oa
    assert oa._portal_may("service:mc", oa.MC_ACTIONS_PATH) and oa.MC_ACTIONS_PATH == mc_actions.PATH
    assert not oa._portal_may("service:mc", "/ui/api/in-flight/open")
    assert not oa._telegram_may("service:telegram", oa.MC_ACTIONS_PATH)
