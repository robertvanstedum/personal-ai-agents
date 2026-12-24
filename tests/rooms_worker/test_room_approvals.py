"""A card and its code in Guildhall: nothing is approved there (specs/mm13-path2.md section 3).

The real Records app and worker. The relay is scripted: no model, no spend."""
from __future__ import annotations

import pytest

from domains.records import room_approval as RA
from test_rooms_worker import env  # noqa: F401  (fixture)

CARD = {"code": "P-AB12", "source_ref": "c-0123456789ab", "payload_digest": "sha256:" + "a" * 64,
        "summary": "Open an issue in the build repository: Guildhall approvals need a receipt."}


def _registry(e):
    with e.store.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM room_proposals WHERE room=?", (e.room,))]


def _posted_before(e):
    """A card posted in this meeting before meetings became talk only, still open."""
    e.prove(); e.join()
    with e.store.connect() as db:
        db.execute("""INSERT INTO room_proposals VALUES(?,?,'mc',?,?,?,'e','t','2099-01-01T00:00:00+00:00','published',
            NULL,NULL,'2026-12-24','2026-12-24')""",
                   (e.room, CARD["code"], CARD["source_ref"], CARD["payload_digest"], CARD["summary"]))


def _note(e):
    return e.call("GET", f"/rooms/{e.room}/turns")[1]["routing_notes"][0]


def _approval_turns(e):
    with e.store.connect() as db:
        return [dict(r) for r in db.execute("""SELECT t.*, a.code, a.kind FROM turns t JOIN room_approval_turns a
            ON a.turn_id=t.id WHERE t.room=?""", (e.room,))]


@pytest.mark.parametrize("text,expected", [
    ("yes P-AB12", ("confirm", "P-AB12", None)),
    ("MC, yes p-ab12.", ("confirm", "P-AB12", "mc")),
    ("no P-AB12", ("cancel", "P-AB12", None)),
    ("@cos yes P-AB12", ("confirm", "P-AB12", "cos")),
    ("Chief of Staff: yes P-AB12!", ("confirm", "P-AB12", "cos")),
    ("yes P-AB12, wait", None),
    ("yes P-AB12 and P-CD34", None),
    ("yes", None),
    ("can you say yes P-AB12?", None),
])
def test_only_an_exact_room_command_parses(text, expected):
    assert RA.parse(text) == expected


@pytest.mark.parametrize("text", ["yes P-AB12", "MC, yes p-ab12.", "CoS, yes P-AB12", "no P-AB12", "yes P-QQQQ"])
def test_a_code_typed_in_a_meeting_calls_nobody_and_uses_nothing_up(env, text):
    _posted_before(env)
    before = _registry(env)
    env.say(text)
    assert not _approval_turns(env) and not env.turns() and not env.relay.calls
    assert _registry(env) == before                                  # the card is not consumed, not even touched
    assert _note(env)["disposition"] == "answer_in_private_chat" and _note(env)["label"] == text.rstrip(".")[-6:].upper()


def test_a_remark_after_the_code_is_an_ordinary_message(env):
    _posted_before(env)
    env.say("yes P-AB12, but wait for the review")
    assert not _approval_turns(env) and _registry(env)[0]["state"] == "published"


# ---- #681 D: a file shared in the meeting reaches the addressed teammate ------------------------------------
import base64  # noqa: E402
import hashlib  # noqa: E402


def _share(e, name="notes.md", data=b"# Meeting notes\nLine one is the line MC quotes.\n"):
    status, body = e.call("POST", f"/rooms/{e.room}/documents", {"name": name, "base64": base64.b64encode(data).decode()})
    assert status in (200, 201), body
    return body["result"]["id"], data


def _running(e, text="MC, read the notes."):
    e.say(text)
    turn = e.worker.work.call("POST", "/turns/claim", {"addressees": ["mc"]}, key="claim-1")[1]["turn"]
    assert e.worker.work.call("POST", f"/turns/{turn['id']}/start", {"claim_id": turn["claim_id"]}, key="start-1")[0] == 200
    return turn


def test_the_claimed_turn_can_read_a_file_shared_in_its_private_room(env):
    env.prove(); env.join()
    doc, data = _share(env)
    turn = _running(env)
    fact = next(r["file"] for r in turn["transcript"] if r.get("file"))
    assert fact["id"] == doc and fact["sha256"] == hashlib.sha256(data).hexdigest()
    status, body = env.worker.work.call("POST", f"/turns/{turn['id']}/documents/{doc}", {"claim_id": turn["claim_id"]}, key="d1")
    assert status == 200 and base64.b64decode(body["base64"]) == data and body["sha256"] == fact["sha256"]


def test_a_stale_claim_another_room_or_a_member_credential_gets_no_file(env):
    env.prove(); env.join()
    doc, _ = _share(env)
    turn = _running(env)
    assert env.worker.work.call("POST", f"/turns/{turn['id']}/documents/{doc}", {"claim_id": "stale"}, key="d2")[0] == 409
    status, other = env.call("POST", "/rooms", dict(title="Other", purpose="x", recording_acknowledged=True))
    status, body = env.call("POST", f"/rooms/{other['result']['id']}/documents", {"name": "x.txt", "base64": base64.b64encode(b"x").decode()})
    assert env.worker.work.call("POST", f"/turns/{turn['id']}/documents/{body['result']['id']}", {"claim_id": turn["claim_id"]}, key="d3")[0] == 404
    # The teammate's own member credential is not a work credential.
    assert env.worker.mc.call("POST", f"/turns/{turn['id']}/documents/{doc}", {"claim_id": turn["claim_id"]}, key="d4")[0] == 403


def test_a_room_with_a_guest_hands_no_file(env):
    env.prove(); env.join()
    doc, _ = _share(env)
    assert env.call("POST", "/principals", {"id": "guest", "label": "Guest"})[0] == 201
    assert env.call("POST", f"/rooms/{env.room}/members", {"actor": "guest", "role": "observer"})[0] == 200
    turn = _running(env)
    assert env.worker.work.call("POST", f"/turns/{turn['id']}/documents/{doc}", {"claim_id": turn["claim_id"]}, key="d5")[0] == 403
