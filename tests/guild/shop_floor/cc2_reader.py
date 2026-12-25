"""CC2 evidence reader for isolated test stores. No queue, UI or model inputs.

The observer supplies a persisted test barrier and the three request identities
in order (B during wait, B during review, A result). A runtime barrier writer
does not yet exist. The MC ledger export is restricted to one test principal.
"""
from datetime import datetime
import hashlib
import json
from uuid import UUID


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def time(value):
    instant = datetime.fromisoformat(value)
    require(instant.tzinfo is not None, "missing time zone")
    return instant


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def one(records):
    unique = {json.dumps(record, sort_keys=True): record for record in records}
    require(len(unique) == 1, "missing or conflicting evidence")
    return next(iter(unique.values()))


def mc_answers(folder, floor, requests):
    ledger = rows(folder / "ledger.jsonl")
    trace = rows(folder / "mc_turns.jsonl")
    runtime_ids, client_ids = set(), set()
    for cid, request in requests:
        entry = one(r for r in ledger if r["note_request_id"] == request)
        require(entry["state"] == "answered" and entry["conversation_id"] == cid, "wrong claim")
        reply = "mc-" + hashlib.sha256(request.encode()).hexdigest()[:40]
        note = floor.for_floor(f"{floor.floor}/{cid}").get_note(reply)
        require(note and note["who"] == "master_craftsman" and note["author_kind"] == "agent"
                and note["text"].strip(), "missing agent note")
        outcome = entry["outcome"]
        require(outcome["reply_note_id"] == note["id"], "wrong saved note")
        # Streaming allocates a new runtime ID. turn_request_id identifies the
        # client request and is not a join key for the runtime log.
        record = one(r for r in trace if r.get("reply_request_id") == reply)
        require(record["status"] == "answered" and record.get("history_saved") is not False
                and record["backend_kind"] == "openclaw", "invalid trace")
        runtime_id, client_id = record["turn_id"], entry["turn_request_id"]
        require(runtime_id and client_id and outcome.get("turn_id", runtime_id) == runtime_id,
                "runtime mismatch")
        require(runtime_id not in runtime_ids and client_id not in client_ids, "reused turn")
        runtime_ids.add(runtime_id)
        client_ids.add(client_id)
        created, saved = time(entry["created_at"]), time(note["created_at"])
        started, ended = time(record["started_at"]), time(record["ended_at"])
        require(created <= started <= saved and started < ended, "invalid runtime interval")
        yield reply, created, saved, ended, runtime_id, started


def cos_answers(folder, requests):
    for cid, request in requests:
        tid = "t-" + UUID(request).hex
        lines = [r for r in rows(folder / "turns" / (cid + ".jsonl")) if r["turn_id"] == tid]
        require(lines and all(r["conversation_id"] == cid for r in lines), "missing or wrong conversation")
        terminal = ("answered", "recovered")
        answer = one(r for r in lines if r["status"] in terminal)
        require(lines[-1] == answer and (answer.get("reply_text") or "").strip(), "no final answer")
        yield tid, time(answer["created_at"]), time(answer["answered_at"]), time(answer["answered_at"]), tid, None


def check_saved_replies(folder, lead, requests, *, floor=None):
    """Return only opaque reply IDs. Use disposable IDs and a common fixture clock."""
    require(lead in ("MC", "CoS") and len(requests) == 3, "invalid run")
    (b, _), (second, _), (a, request_a) = requests
    require(b == second and a != b and len({rid for _, rid in requests}) == 3, "wrong request set")
    barrier = json.loads((folder / "barrier.json").read_text())
    require(barrier["lead"] == lead and barrier["conversation_id"] == a
            and barrier["request_id"] == request_a and barrier["readiness_id"], "wrong barrier")
    start, release = time(barrier["waiting_at"]), time(barrier["released_at"])
    reader = mc_answers(folder, floor, requests) if lead == "MC" else cos_answers(folder, requests)
    first, second, result = reader
    require(result[1] <= start < first[1] <= first[2] < release and start < first[3] < release,
            "first answer outside wait")
    review = time(barrier["review_started_at"])
    require(barrier["review_turn_id"] == result[4] and release <= review < second[1],
            "review not active at second submission")
    if lead == "MC":
        require(release <= result[5] < second[1], "runtime started outside review window")
    finished = min(result[2], result[3])
    require(second[1] <= second[2] < finished and second[1] < second[3] < finished,
            "second answer outside review")
    ids = (first[0], second[0], result[0])
    require(len(set(ids)) == 3, "duplicate answer")
    return ids
