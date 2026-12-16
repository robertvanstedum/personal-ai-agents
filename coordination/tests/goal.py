"""One piece of work through clarification, a second reviewer and a correction. Empty database, test roles installed."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

import psycopg2
from native_coordination import Client, grant_route, install, transaction
from native_coordination.investigation import explain

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
admin = "user=owner"
install(admin)
owner, lead, coord, first, second, checker, outsider = [
    Client("user=" + name) for name in ("approver", "chief", "planner", "worker", "second", "checker", "stranger")]


def route(reviewer, domain="design"):
    rid = str(uuid4())
    grant_route(admin, rid, "test", domain, "approver", "chief", "planner", reviewer, "checker",
                datetime.now(timezone.utc) + timedelta(hours=2))
    return rid


ROUTE_A, ROUTE_B, FOREIGN = route("worker"), route("second"), route("second", "elsewhere")


def refuse(client, work, action, revision=None, **body):
    if revision is None:
        revision = (lead.read(work) or {}).get("revision", 0)
    try:
        client.apply(work, uuid4(), revision, action, **body)
    except (psycopg2.errors.RaiseException, psycopg2.errors.InsufficientPrivilege) as exc:
        return str(exc)
    raise AssertionError("Expected a refusal: " + action)


def do(client, work, action, **body):
    revision = 0 if action == "request" else lead.read(work)["revision"]
    return client.apply(work, uuid4(), revision, action, **body)


def offer(work, rid, **request):
    do(lead, work, "request", route=rid, ttl="3600", **request)
    do(coord, work, "assign")
    do(coord, work, "offer", route=rid, reason="Selected for this review")


def approve(work, code=None):
    do(owner, work, "approve", confirmation="Yes " + (code or owner.read(work)["approval"]))


def answer(work, reviewer, text):
    do(reviewer, work, "return", answer=text)
    seen = checker.read(work)
    assert seen["answer"] == text and seen["digest"] == sha256(text.encode()).hexdigest()
    do(checker, work, "verify", digest=seen["digest"])


BRIEF = "Is it safe to retry after a timeout?"
NOTE = "The destination cannot prove or deduplicate the effect."

# 1. The lead asks a first reviewer; the owner approves; the reviewer answers.
piece = str(uuid4())
offer(piece, ROUTE_A, brief=BRIEF, conversation="thread")
approve(piece)
do(first, piece, "claim")
assert first.read(piece)["brief"] == BRIEF and set(first.read(piece)) == {"id", "revision", "phase", "deadline", "brief"}
answer(piece, first, "Yes.")
print("PASS 1 request, owner approval, pickup, verified answer")

# 2. The owner adds a clarification part-way. The original is never rewritten.
for client in (first, coord, checker, outsider):
    refuse(client, piece, "add", text="not permitted")
refuse(owner, piece, "add", text="   ")
command, revision = uuid4(), lead.read(piece)["revision"]
assert owner.apply(piece, command, revision, "add", text=NOTE)["revision"] == revision + 1
assert owner.apply(piece, command, revision, "add", text=NOTE)["replay"]
view = lead.read(piece)
assert view["original"] == BRIEF and [a["text"] for a in view["additions"]] == [NOTE]
assert view["additions"][0]["actor"] == "approver" and view["phase"] == "verified" and view["seen"] == 0
with transaction(admin) as cur:
    cur.execute("SELECT brief FROM coordination.work WHERE id=%s", (piece,))
    assert cur.fetchone()[0] == BRIEF
print("PASS 2 attributed addition, one copy on retry, original unchanged, earlier answer marked as before it")

# 3. The same piece goes to a second reviewer, who receives the clarification.
assert "unexpected fields" in refuse(lead, str(uuid4()), "request", 0, route=ROUTE_B, ttl="3600", piece=piece,
                                     brief="replaced")
assert "ineligible" in refuse(lead, str(uuid4()), "request", 0, route=FOREIGN, ttl="3600", piece=piece)
refuse(coord, str(uuid4()), "request", 0, route=ROUTE_B, ttl="3600", piece=piece)
other = str(uuid4())
offer(other, ROUTE_B, piece=piece)
for client in (owner, lead, coord):
    assert client.read(other)["brief"].startswith(BRIEF) and NOTE in client.read(other)["brief"]
    assert client.read(other)["piece"] == piece
stale_code, stale_revision = owner.read(other)["approval"], lead.read(other)["revision"]
approve(other)

# A second addition after approval and before pickup lapses that approval.
LATER = "Payments are in scope."
do(owner, piece, "add", text=LATER)
assert lead.read(other)["phase"] == "offered" and owner.read(other)["approval"] != stale_code
refuse(second, other, "claim")
assert not second.inbox()
refuse(owner, other, "approve", confirmation="Yes " + stale_code)
refuse(owner, other, "approve", stale_revision, confirmation="Yes " + owner.read(other)["approval"])
approve(other)
do(second, other, "claim")
shown = second.read(other)
assert shown["original"] == BRIEF and [a["text"] for a in shown["additions"]] == [NOTE, LATER]
assert shown["brief"].index(BRIEF) < shown["brief"].index(NOTE) < shown["brief"].index(LATER)
held = str(uuid4())
offer(held, ROUTE_A, brief=BRIEF, conversation="thread")
approve(held)
do(first, held, "claim")
do(owner, held, "add", text="Added after pickup.")
assert "Added after pickup." in lead.read(held)["brief"]
assert first.read(held)["brief"] == BRIEF and "additions" not in first.read(held)    # not approved for them yet
answer(other, second, "No. Without proof a retry can repeat the effect.")
assert lead.read(other)["seen"] == 2
print("PASS 3 second reviewer reads the brief with both additions; lapsed approval cannot be used")

# 4. The lead returns the first answer as incomplete and gets a corrected one.
refuse(coord, piece, "send_back", reason="not the lead")
refuse(owner, piece, "send_back", reason="not the lead")
refuse(lead, piece, "send_back", reason="  ")
do(lead, piece, "send_back", reason="Says nothing about proof of the effect.")
assert lead.read(piece)["phase"] == "offered" and lead.read(piece)["answer"] is None
refuse(coord, piece, "offer", route=ROUTE_B, reason="a correction stays with its reviewer")
refuse(first, piece, "claim")
approve(piece)
do(first, piece, "claim")
shown = first.read(piece)
assert shown["correction"].startswith("Says nothing") and "Returned for correction" in shown["brief"]
assert NOTE in shown["brief"] and LATER in shown["brief"]
CORRECTED = "No. Record the outcome as unknown and do not retry."
answer(piece, first, CORRECTED)
returns = [e["answer"] for e in lead.read(piece)["history"] if e["action"] == "return"]
assert returns == ["Yes.", CORRECTED]
print("PASS 4 returned with a reason, approved again, corrected answer, both answers kept")

# 5. One outcome, history beneath, the same from both partners.
third = str(uuid4())
offer(third, ROUTE_B, piece=piece)
approve(third)
do(lead, piece, "accept", reason="Answers the question with the clarification")
view = lead.read(piece)
assert view["outcome"] == piece and view["phase"] == "accepted" and view == coord.read(piece)
assert [a["phase"] for a in view["assignments"]] == ["accepted", "verified", "withdrawn"]
assert lead.read(third)["history"][-1]["reason"] == "outcome recorded" and not second.inbox()
assert "outcome" in refuse(lead, str(uuid4()), "request", 0, route=ROUTE_B, ttl="3600", piece=piece)
refuse(lead, other, "accept", reason="a second outcome")
refuse(lead, other, "send_back", reason="after the outcome")
refuse(owner, piece, "add", text="after the outcome")
labels = {"approver": "Owner", "chief": "Lead", "planner": "Coordinator", "worker": "First", "second": "Second",
          "checker": "Verifier"}
assert explain(lead.read(piece), labels) == explain(coord.read(piece), labels)
assert explain(lead.read(other), labels)["performer"] == "Second"
assert first.read(piece) is None
try:
    outsider.read(piece)
except psycopg2.errors.InsufficientPrivilege:
    pass
else:
    raise AssertionError("outsider read")
print("PASS 5 one outcome for the piece, unsent assignment withdrawn, partners read the same history")

# Limits and pinned work.
pinned = str(uuid4())
offer(pinned, ROUTE_A, brief="Pinned", conversation="thread", pin="worker")
assert "pinned" in refuse(lead, str(uuid4()), "request", 0, route=ROUTE_B, ttl="3600", piece=pinned)
full = str(uuid4())
offer(full, ROUTE_A, brief="Limits", conversation="thread")
for i in range(100):
    do(owner, full, "add", text=f"note {i}")
assert "budget" in refuse(owner, full, "add", text="one too many")
refuse(owner, full, "add", text="x" * 2001)
for _ in range(31):
    do(lead, str(uuid4()), "request", route=ROUTE_B, ttl="3600", piece=full)
assert "budget" in refuse(lead, str(uuid4()), "request", 0, route=ROUTE_B, ttl="3600", piece=full)
repeat = str(uuid4())
offer(repeat, ROUTE_A, brief="Corrections", conversation="thread")
for round_number in range(21):
    approve(repeat)
    do(first, repeat, "claim")
    answer(repeat, first, f"answer {round_number}")
    if round_number < 20:
        do(lead, repeat, "send_back", reason="again")
assert "budget" in refuse(lead, repeat, "send_back", reason="one too many")
with transaction("user=chief") as cur:
    try:
        cur.execute("SELECT * FROM coordination.addition")
    except psycopg2.errors.InsufficientPrivilege:
        pass
    else:
        raise AssertionError("direct access to additions")
print("PASS limits, pinned work, no table access")
