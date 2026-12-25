"""Controlled release windows using real MC floor/turn-log and CoS history writers."""
from datetime import datetime, timezone
import json
from uuid import UUID

import pytest

from cc2_reader import check_saved_replies
from floor_db_helpers import floor_db  # noqa: F401
from domains.cos.history import History, turn_id_for
from minimoi_portal.guild_ui import stores
from minimoi_portal.guild_ui.api import _reply_key
from minimoi_portal.guild_ui.mc import turn_log


def stamp(n):
    return datetime(2026, 12, 17, 10, 0, n, tzinfo=timezone.utc).isoformat()


@pytest.fixture(params=["MC", "CoS"])
def proof(request, tmp_path, floor_db, monkeypatch):
    lead = request.param
    floor = floor_db.store()
    second = 0
    history = History(tmp_path, "dev", clock=lambda: stamp(second))
    folder = tmp_path if lead == "MC" else history.root
    if lead == "MC":
        a, b = "c-aaaa", "c-bbbb"
    else:
        a, b = [history.create(title)["conversation_id"] for title in ("A", "B")]
    requests = [(cid, str(UUID(int=i))) for i, cid in enumerate((b, b, a), 1)]
    barrier = dict(lead=lead, conversation_id=a, request_id=requests[2][1],
                   readiness_id="wake-1", waiting_at=stamp(1), released_at=stamp(5),
                   review_started_at=stamp(5),
                   review_turn_id="runtime-2" if lead == "MC" else turn_id_for(requests[2][1]))
    (folder / "barrier.json").write_text(json.dumps(barrier))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(stamp(second))

    monkeypatch.setattr(turn_log, "datetime", Clock)
    monkeypatch.setattr(stores, "utc_now", lambda: stamp(second))
    for i, ((cid, rid), start, end) in enumerate(zip(requests, (2, 6, 0), (3, 7, 9))):
        if lead == "MC":
            second = end
            key = _reply_key(rid)
            note = floor.for_floor(f"{floor.floor}/{cid}").add_note(key, "fixture", stores.MASTER_CRAFTSMAN)
            entry = dict(conversation_id=cid, note_request_id=rid, turn_request_id="client-" + str(i),
                         state="answered", created_at=stamp(start), outcome={"reply_note_id": note.value["id"]})
            with (folder / "ledger.jsonl").open("a") as f:
                print(json.dumps(entry), file=f)
            turn_log.TurnLog(str(folder)).record(turn_id="runtime-" + str(i), status="answered",
                backend_kind="openclaw", duration_ms=4000 if i == 2 else 1000, reply_request_id=key, history_saved=True)
        else:
            second = start
            tid = turn_id_for(rid)
            history.begin(dict(schema="minimoi.cos.send/1", conversation_id=cid, turn_id=tid,
                               text="fixture", channel="web"))
            second = end
            history.answer(cid, tid, "fixture")
            history.answer(cid, tid, "fixture")
    return folder, lead, requests, floor


def test_real_saved_shapes(proof):
    folder, lead, requests, floor = proof
    ids = check_saved_replies(folder, lead, requests, floor=floor)
    assert len(set(ids)) == 3 and "fixture" not in repr(ids)


@pytest.mark.parametrize("fault", ["serialized", "wrong_attempt", "queue_only", "late", "wrong_chat", "duplicate", "wrong_barrier", "no_reply"])
def test_false_passes(proof, fault):
    folder, lead, requests, floor = proof
    if fault in ("serialized", "wrong_attempt"):
        path = folder / "barrier.json"
        barrier = json.loads(path.read_text())
        if fault == "serialized":
            barrier["review_started_at"] = stamp(8)
        else:
            barrier["review_turn_id"] = "other"
        path.write_text(json.dumps(barrier))
    elif fault == "late":
        path = folder / "barrier.json"
        path.write_text(path.read_text().replace(stamp(5), stamp(3)))
    elif fault == "wrong_barrier":
        path = folder / "barrier.json"
        path.write_text(path.read_text().replace("wake-1", ""))
    elif fault == "duplicate":
        requests[1] = requests[0]
    elif fault == "wrong_chat":
        requests[:2] = [("other", rid) for _, rid in requests[:2]]
    elif fault == "queue_only":
        path = folder / "ledger.jsonl" if lead == "MC" else folder / "turns" / (requests[0][0] + ".jsonl")
        path.write_text("")
        (folder / "queue.json").write_text(json.dumps({"items": [{"request_id": requests[0][1]}]}))
    elif lead == "MC":
        (folder / "mc_turns.jsonl").write_text("")
    else:
        path = folder / "turns" / (requests[0][0] + ".jsonl")
        lines = [json.loads(x) for x in path.read_text().splitlines()]
        lines[-1]["reply_text"] = ""
        path.write_text("".join(json.dumps(row) + "\n" for row in lines))
    with pytest.raises((ValueError, FileNotFoundError)):
        check_saved_replies(folder, lead, requests, floor=floor)


def test_mc_delayed_runtime_despite_ready_marker(proof):
    folder, lead, requests, floor = proof
    if lead != "MC":
        pytest.skip("MC runtime log only")
    path = folder / "mc_turns.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    lines[-1]["started_at"] = stamp(8)
    path.write_text("".join(json.dumps(row) + "\n" for row in lines))
    with pytest.raises(ValueError, match="runtime started"):
        check_saved_replies(folder, lead, requests, floor=floor)
