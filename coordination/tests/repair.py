"""Faults found in review: deadlines, late recording and a piece decided elsewhere. Empty database, test roles installed."""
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




def close_window(work):
    """As if the assignment's time window had passed: a one hour window that ended a minute ago."""
    with transaction(admin) as cur:
        cur.execute("UPDATE coordination.work SET due=now()-interval '61 minutes', deadline=now()-interval '1 minute' "
                    "WHERE id=%s", (work,))
        cur.execute("UPDATE coordination.event SET recorded=now()-interval '60 minutes' "
                    "WHERE work_id=%s AND action='approve'", (work,))


def moment(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


# A pickup made in time and its answer are recorded however late anyone looks.
piece = str(uuid4())
offer(piece, ROUTE_A, brief="Retry?", conversation="thread")
approve(piece)
close_window(piece)
assert "expired" in refuse(first, piece, "claim")                      # picking up now is refused
assert "expired" in refuse(first, piece, "claim", at=moment(0))        # and so is a pickup after the window
assert "invalid time" in refuse(first, piece, "claim", at=moment(-10))
assert "invalid time" in refuse(first, piece, "claim", at=moment(120))  # nor one dated before the window opened
do(first, piece, "claim", at=moment(30))
do(first, piece, "return", answer="On time", at=moment(20))
digest = checker.read(piece)["digest"]
do(checker, piece, "verify", digest=digest)
history = lead.read(piece)["history"]
assert [e["occurred"] is not None for e in history if e["action"] in ("claim", "return")] == [True, True]
print("PASS a late record of a timely pickup and answer")

# Decisions about an answer do not expire, and a new round gets a new window.
do(lead, piece, "send_back", reason="Incomplete")
approve(piece)
do(first, piece, "claim")
answer(piece, first, "Corrected")
close_window(piece)
do(owner, piece, "add", text="After the window")
other = str(uuid4())
offer(other, ROUTE_B, piece=piece)                                     # a second reviewer can still be asked
do(lead, piece, "accept", reason="Good")
assert lead.read(piece)["outcome"] == piece
waiting = str(uuid4())
offer(waiting, ROUTE_A, brief="Waiting", conversation="thread")
close_window(waiting)
assert "expired" in refuse(owner, waiting, "approve", confirmation="Yes anything")
do(owner, waiting, "add", text="One more thing")                        # reopens what still needs approval
approve(waiting)
print("PASS correction, note, second reviewer and acceptance after the window")

# Deciding on the second answer settles the first as well.
root = str(uuid4())
offer(root, ROUTE_A, brief="Two answers", conversation="thread")
approve(root)
do(first, root, "claim")
answer(root, first, "one")
two = str(uuid4())
offer(two, ROUTE_B, piece=root)
approve(two)
do(second, two, "claim")
answer(two, second, "two")
before = lead.read(root)["revision"]
do(lead, two, "accept", reason="The second is better")
view = lead.read(root)
assert view["revision"] == before + 1 and view["history"][-1]["action"] == "decided" and view["outcome"] == two
assert root not in {str(row["id"]) for row in lead.inbox()}
print("PASS an accepted second answer advances the piece and leaves nothing waiting")

# A pickup cannot be dated before its approval, or at the deadline, whether or not the window has passed.
def ledger_time(at):
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")      # whole seconds, as a delivery records it


def approved_work(brief):
    work = str(uuid4())
    offer(work, ROUTE_A, brief=brief, conversation="thread")
    approve(work)
    with transaction(admin) as cur:
        cur.execute("UPDATE coordination.work SET due=due-interval '10 minutes' WHERE id=%s", (work,))
        cur.execute("SELECT recorded FROM coordination.event WHERE work_id=%s AND action='approve'", (work,))
        return work, cur.fetchone()[0]


work, approved = approved_work("Early pickup")
assert "invalid time" in refuse(first, work, "claim", at=ledger_time(approved - timedelta(seconds=2)))
do(first, work, "claim", at=ledger_time(approved))                       # the same second is the same moment
work, approved = approved_work("Last moment")
with transaction(admin) as cur:
    cur.execute("SELECT deadline FROM coordination.work WHERE id=%s", (work,))
    ends = cur.fetchone()[0]
    cur.execute("UPDATE coordination.work SET deadline=date_trunc('second',now())+interval '2 seconds' WHERE id=%s", (work,))
    cur.execute("SELECT deadline FROM coordination.work WHERE id=%s", (work,))
    ends = cur.fetchone()[0]
assert "expired" in refuse(first, work, "claim", at=ledger_time(ends))   # before the deadline passes, too
do(first, work, "claim", at=ledger_time(approved))
print("PASS a pickup is dated after its approval and before its deadline")

# A stop that knows of a pickup the record lacks holds the work instead of calling it withdrawn.
for stage in ("queued", "offered", "plain"):
    work = str(uuid4())
    offer(work, ROUTE_A, brief="Stop " + stage, conversation="thread")
    if stage != "offered":
        approve(work)
    if stage == "plain":
        do(lead, work, "stop", reason="Enough")
        assert lead.read(work)["phase"] == "withdrawn"
    else:
        assert "invalid command" in refuse(lead, work, "stop", reason="Enough", picked="no")
        do(lead, work, "stop", reason="Enough", picked="yes")
        assert lead.read(work)["phase"] == "held"
print("PASS a stop after an unrecorded pickup holds the work")
