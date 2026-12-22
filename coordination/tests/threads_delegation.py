"""Work threads step 10 (MiniMoi 1.3 B16 and B17): what became of each ask, against a real database.
Run by run.sh on its own database. Time is moved by setting the row's own times back, as the operator; no sleeping."""
import os
import uuid

import psycopg2

from native_coordination import threads as T

OWNER = f"host={os.environ['PGHOST']} port={os.environ['PGPORT']} dbname={os.environ['PGDATABASE']} user=owner"
INST = "trial"


def dsn(user):
    return f"host={os.environ['PGHOST']} port={os.environ['PGPORT']} dbname={os.environ['PGDATABASE']} user={user}"


def admin(statement, *args, fetch=False):
    c = psycopg2.connect(OWNER)
    try:
        with c, c.cursor() as cur:
            cur.execute(statement, args)
            return cur.fetchall() if fetch else None
    finally:
        c.close()


def refused(code, call, *args, **kw):
    try:
        call(*args, **kw)
    except T.Refused as exc:
        assert exc.code == code, (exc.code, code)
        return
    raise AssertionError(f"expected {code}")


def cid():
    return uuid.uuid4()


def restart():
    """A worker or portal that restarted holds nothing: a new client, a new connection, the record only."""
    return T.Threads(dsn("portal"), INST)


def late(work, no, column, seconds=3600):
    admin(f"UPDATE work_threads.ask_track SET {column} = clock_timestamp() - make_interval(secs => %s) "
          "WHERE work_id = %s AND ask_no = %s", seconds, work, no)


def state(db, work, no, who="mc"):
    return next(a for a in db.asks(work, who) if a["no"] == no)


def opened(db, key, lead="mc", members=("codex", "claude-code")):
    work = db.open("owner", cid(), "conversation", key, "Build check", "Coordinate the staging build check.", lead)["work"]
    for who in members:
        db.member(work, lead, cid(), "join", who)
    return work


for role in ("portal", "stranger"):
    if not admin("SELECT 1 FROM pg_roles WHERE rolname=%s", role, fetch=True):
        admin(f"CREATE ROLE {role} LOGIN")
T.install(OWNER)
assert T.install(OWNER) is False                                    # step 10 runs again over itself
T.grant(OWNER, INST, "portal", {"owner": "person", "mc": "agent", "cos": "agent", "claude-code": "agent",
                                "codex": "agent", "grok": "agent", "runner": "program"})
db = restart()
for table in ("ask_track", "ask_event"):
    c = psycopg2.connect(dsn("portal"))
    try:
        with c, c.cursor() as cur:
            cur.execute(f"SELECT 1 FROM work_threads.{table}")
        raise AssertionError(table + " was readable")
    except psycopg2.errors.InsufficientPrivilege:
        pass
    finally:
        c.close()
try:
    T.Threads(dsn("stranger"), INST).overdue("owner")
    raise AssertionError("an ungranted login read the overdue list")
except psycopg2.errors.InsufficientPrivilege:
    pass
print("PASS step 10 installs twice; its tables are closed to the login and its functions to an ungranted one")

# ── B16 · one brief, several recipients ──
work = opened(db, "d-1")
key = cid()
sent = db.brief(work, "mc", key, "Check the staging build and report what you verified.", ["codex", "claude-code"], 60)
assert sent["created"] and [a["target"] for a in sent["asks"]] == ["codex", "claude-code"]
codex_ask, claude_ask = (a["no"] for a in sent["asks"])
again = restart().brief(work, "mc", key, "Check the staging build and report what you verified.", ["codex", "claude-code"], 60)
assert again["created"] is False and again["asks"] == sent["asks"]
refused("key_conflict", db.brief, work, "mc", key, "Other words.", ["codex", "claude-code"], 60)
refused("key_conflict", db.brief, work, "mc", key, "Check the staging build and report what you verified.", ["codex"], 60)
head = db.read(work, "owner")["work"]["head"]
for bad in (["codex", "codex"], ["mc"], ["grok"], [], ["codex", None]):
    refused("invalid", db.brief, work, "mc", cid(), "Words.", bad, 60)
assert db.read(work, "owner")["work"]["head"] == head                  # all or none: a bad recipient sends nothing
refused("forbidden", db.brief, work, "codex", cid(), "A member that does not lead.", ["claude-code"], 60)
refused("not_found", db.brief, work, "grok", cid(), "Not on this work.", ["codex"], 60)
assert {a["no"]: a["state"] for a in db.asks(work, "owner")} == {codex_ask: "sent", claude_ask: "sent"}
assert [(a["no"], a["attempt"], a["brief"]) for a in db.waiting("mc")] == [(codex_ask, 1, str(key)), (claude_ask, 1, str(key))]
print("PASS one brief reaches each recipient as its own ask; a retry sends nothing twice; a bad recipient sends nothing")

# Picked up is not the same as sent, and the record says which thread number the recipient was handed.
db.post(work, "owner", cid(), "note", "One clarification: staging only.")
revision = db.read(work, "owner")["work"]["head"]
got = db.pickup(work, "codex", codex_ask)
assert got["first"] and got["state"] == "picked_up" and got["revision"] == revision and got["attempt"] == 1
db.post(work, "owner", cid(), "note", "Added after Codex picked up.")
lost_reply = restart().pickup(work, "codex", codex_ask)                # the acknowledgement was lost; it asks again
assert lost_reply["first"] is False and lost_reply["revision"] == revision
events = [e["event"] for e in state(db, work, codex_ask)["events"]]
assert events == ["sent", "picked_up"], events                         # no second pickup recorded
refused("not_found", db.pickup, work, "claude-code", codex_ask)        # someone else's ask
refused("not_found", db.pickup, work, "grok", codex_ask)
assert state(db, work, codex_ask)["state"] == "picked_up" and state(db, work, claude_ask)["state"] == "sent"
print("PASS pickup records the revision received; a lost acknowledgement repeats without a second pickup")

# An unavailable recipient: never picked up. It shows as that, never as working, and the lead follows up unasked.
assert db.overdue("mc") == []
late(work, claude_ask, "due_at")
assert state(db, work, claude_ask)["state"] == "not_picked_up"
due = db.overdue("mc")
assert [(o["no"], o["target"], o["state"], o["due"]) for o in due] == [(claude_ask, "claude-code", "not_picked_up", True)]
assert db.overdue("codex") == [] and [o["no"] for o in db.overdue("owner")] == [claude_ask]   # the lead's and the owner's
follow = cid()
first = db.follow_up(work, "mc", follow, claude_ask)
assert first["created"] and not first["needs_owner"]
assert restart().follow_up(work, "mc", follow, claude_ask)["created"] is False      # the same command, after a restart
soon = db.follow_up(work, "mc", cid(), claude_ask)
assert soon["created"] is False and soon["reason"] == "not_due"                     # not again until the wait is over
assert db.overdue("mc")[0]["due"] is False
refused("forbidden", db.follow_up, work, "codex", cid(), claude_ask)
assert db.follow_up(work, "mc", cid(), codex_ask)["reason"] == "not_overdue"
late(work, claude_ask, "next_follow_up")
assert db.follow_up(work, "mc", cid(), claude_ask)["created"]
late(work, claude_ask, "next_follow_up")
third = db.follow_up(work, "mc", cid(), claude_ask)
assert third["created"] and third["needs_owner"]
late(work, claude_ask, "next_follow_up")
assert db.follow_up(work, "mc", cid(), claude_ask)["reason"] == "needs_owner"       # three, then the owner; no fourth
shown = state(db, work, claude_ask)
assert shown["follow_ups"] == 3 and shown["needs_owner"] and shown["state"] == "not_picked_up"
assert state(db, work, claude_ask)["target"] == "claude-code"                        # never given to someone else
lines = [m["body"] for m in db.read(work, "owner")["messages"] if m["kind"] == "system" and "follow-up" in m["body"]]
assert len(lines) == 3 and "needs the owner" in lines[-1], lines
print("PASS a missed pickup is followed up three times, each later than the last, then left for the owner")

# The late recipient turns up: it picks up, and the ask is no longer overdue.
assert db.pickup(work, "claude-code", claude_ask)["first"]
assert db.overdue("mc") == [] and state(db, work, claude_ask)["state"] == "picked_up"

# A question back, and one resume. The clarification comes from the owner through the lead.
question = db.wait_for(work, "codex", cid(), codex_ask, "Which build identifier is the one to check?")
assert state(db, work, codex_ask)["state"] == "waiting"
late(work, codex_ask, "lease_until")
assert db.overdue("mc") == []                                          # waiting on an answer is not going quiet
refused("invalid", db.wait_for, work, "claude-code", cid(), codex_ask + 1000, "No such ask")
refused("not_found", db.wait_for, work, "claude-code", cid(), codex_ask, "Someone else's ask")
assert db.waiting("mc")[0]["resume"] is None
refused("forbidden", db.clarify, work, "claude-code", cid(), codex_ask, "A member that neither leads nor owns")
answer_key = cid()
told = db.clarify(work, "mc", answer_key, codex_ask, "The owner says: the build tagged 7c69e6db.")
assert restart().clarify(work, "mc", answer_key, codex_ask, "The owner says: the build tagged 7c69e6db.")["created"] is False
refused("invalid", db.clarify, work, "owner", cid(), codex_ask, "A second answer to the same question")
row = next(a for a in db.waiting("mc") if a["no"] == codex_ask)
assert row["resume"] == {"question": question["no"], "clarification": told["no"]}
once = restart().pickup(work, "codex", codex_ask)
assert once["resume"] == {"question": question["no"], "clarification": told["no"]} and once["first"] is False
assert db.pickup(work, "codex", codex_ask)["resume"] is None           # told once
assert next(a for a in db.waiting("mc") if a["no"] == codex_ask)["resume"] is None
events = [e["event"] for e in state(db, work, codex_ask)["events"]]
assert events == ["sent", "picked_up", "waiting", "clarified", "resumed"], events
print("PASS a recipient that asked a question resumes once when it is answered, and only once")

# ── B17 · correction after pickup ──
fix = cid()
fixed = db.correct(work, "mc", fix, codex_ask, "Check the staging build 7c69e6db only, and name the checks you ran.")
assert fixed["created"] and fixed["supersedes"] == codex_ask
assert restart().correct(work, "mc", fix, codex_ask, "Check the staging build 7c69e6db only, and name the checks you ran.")["no"] == fixed["no"]
new_ask = fixed["no"]
refused("invalid", db.correct, work, "mc", cid(), codex_ask, "Correcting what is already replaced")
refused("forbidden", db.correct, work, "codex", cid(), new_ask, "A recipient cannot rewrite its own instruction")
handed = [a["no"] for a in db.waiting("mc") if a["target"] == "codex"]
assert handed == [new_ask], handed                                     # the correction, once; the old ask is gone
assert next(a for a in db.waiting("mc") if a["no"] == new_ask)["supersedes"] == codex_ask
assert db.pickup(work, "codex", codex_ask)["state"] == "superseded" and db.pickup(work, "codex", codex_ask)["superseded_by"] == new_ask
# The answer to the old words arrives late. It is kept, it is marked, and nothing can be concluded from it.
old = db.post(work, "codex", cid(), "answer", "Checked the build I had.", reply_no=codex_ask)
assert state(db, work, codex_ask)["state"] == "answered_stale" and state(db, work, codex_ask)["answer"] == old["no"]
refused("invalid", db.propose_conclusion, work, "mc", cid(), "The build holds.")
assert db.pickup(work, "codex", new_ask)["first"]
db.post(work, "claude-code", cid(), "answer", "Verified independently on 7c69e6db: 18 emulations.", reply_no=claude_ask)
refused("invalid", db.propose_conclusion, work, "mc", cid(), "The build holds.")     # still no answer to the correction
db.post(work, "codex", cid(), "answer", "7c69e6db: 174 regressions pass.", reply_no=new_ask)
refused("answered", db.post, work, "codex", cid(), "answer", "Again.", reply_no=new_ask)
proposal = db.propose_conclusion(work, "mc", cid(), "The build holds, checked by both.")
assert proposal["created"]
states = {a["no"]: a["state"] for a in db.asks(work, "owner")}
assert states == {codex_ask: "answered_stale", claude_ask: "answered", new_ask: "answered"}, states
print("PASS a correction is handed out once; a late answer to the old words is kept and cannot close the work")

# ── cancelling one ask: requested is not confirmed ──
work2 = opened(db, "d-2")
two = db.brief(work2, "mc", cid(), "Review the rollback steps.", ["codex", "claude-code"], 60)
a_codex, a_claude = (a["no"] for a in two["asks"])
db.pickup(work2, "codex", a_codex)
stop_key = cid()
asked = db.cancel(work2, "mc", stop_key, a_codex, "No longer needed.")
assert asked["state"] == "cancel_requested"
assert restart().cancel(work2, "mc", stop_key, a_codex, "No longer needed.")["created"] is False
assert db.cancel(work2, "mc", cid(), a_claude)["state"] == "cancelled"               # nobody had it: cancelled outright
refused("invalid", db.cancel, work2, "mc", cid(), a_codex, "Twice")
refused("forbidden", db.cancel, work2, "claude-code", cid(), a_codex)
rows = {a["no"]: a for a in db.waiting("mc")}
assert a_claude not in rows and rows[a_codex]["cancel"] is True                       # the recipient is told to stop
assert db.pickup(work2, "codex", a_codex)["state"] == "cancel_requested"
refused("not_found", db.cancelled, work2, "claude-code", a_codex)
assert state(db, work2, a_codex)["state"] == "cancel_requested"
assert restart().cancelled(work2, "codex", a_codex)["created"]
assert db.cancelled(work2, "codex", a_codex)["created"] is False
assert state(db, work2, a_codex)["state"] == "cancelled" and db.waiting("mc") == []
assert db.cancelled(work2, "claude-code", a_claude)["created"] is False              # already cancelled: nothing changes
# A result that crosses with the cancel is kept and marked late.
three = db.brief(work2, "mc", cid(), "Check disk headroom.", ["codex"], 60)["asks"][0]["no"]
db.pickup(work2, "codex", three)
db.cancel(work2, "mc", cid(), three)
db.post(work2, "codex", cid(), "answer", "Finished before I saw the cancel.", reply_no=three)
assert state(db, work2, three)["state"] == "answered_late"
print("PASS a cancel is 'requested' until the recipient confirms; a crossing answer is kept and marked late")

# ── revoked access ──
work3 = opened(db, "d-3")
both = db.brief(work3, "mc", cid(), "Compare the two reports.", ["codex", "claude-code"], 60)
r_codex, r_claude = (a["no"] for a in both["asks"])
db.pickup(work3, "codex", r_codex)
refused("forbidden", db.member, work3, "mc", cid(), "leave", "codex")      # as before: a person ends a membership
db.member(work3, "owner", cid(), "leave", "codex")
assert [a["no"] for a in db.waiting("mc")] == [r_claude]               # nothing more is handed to it
assert state(db, work3, r_codex)["state"] == "revoked"
refused("not_found", db.pickup, work3, "codex", r_codex)
refused("not_found", db.post, work3, "codex", cid(), "answer", "After my access ended.", reply_no=r_codex)
refused("not_found", db.asks, work3, "codex")
refused("not_found", db.wait_for, work3, "codex", cid(), r_codex, "A question")
refused("invalid", db.correct, work3, "mc", cid(), r_codex, "A correction to someone no longer here")
assert db.overdue("mc") == []
late(work3, r_codex, "lease_until")
assert db.overdue("mc") == []                                          # not chased either
print("PASS a member whose access ended gets nothing more and can add nothing more")

# ── a recipient that picked up and went away (a crashed worker) ──
late(work3, r_claude, "due_at")
db.pickup(work3, "claude-code", r_claude)                              # a late pickup still counts
late(work3, r_claude, "lease_until")
assert state(db, work3, r_claude)["state"] == "gone_quiet"
assert db.pickup(work3, "claude-code", r_claude)["first"] is False     # a sign of life renews the lease
assert state(db, work3, r_claude)["state"] == "picked_up" and db.overdue("mc") == []
late(work3, r_claude, "lease_until")
gone = restart().overdue("mc")
assert [(o["no"], o["state"], o["attempt"]) for o in gone] == [(r_claude, "gone_quiet", 1)]
offered = db.follow_up(work3, "mc", cid(), r_claude)
assert offered["created"] and offered["attempt"] == 2 and offered["state"] == "gone_quiet"
again = next(a for a in db.waiting("mc") if a["no"] == r_claude)
assert again["attempt"] == 2 and again["state"] == "sent"
back = restart().pickup(work3, "claude-code", r_claude)
assert back["first"] and back["attempt"] == 2
db.post(work3, "claude-code", cid(), "answer", "The two reports agree.", reply_no=r_claude)
refused("answered", db.post, work3, "claude-code", cid(), "answer", "The first attempt's copy.", reply_no=r_claude)
events = [(e["event"], e["attempt"]) for e in state(db, work3, r_claude)["events"]]
assert events == [("sent", 1), ("picked_up", 1), ("reoffered", 2), ("picked_up", 2)], events
assert state(db, work3, r_claude)["state"] == "answered"
print("PASS abandoned work is found, offered again as the next attempt, and answered once")

# ── Stop: nothing new starts; what was running is shown as it is ──
work4 = opened(db, "d-4")
s = db.brief(work4, "mc", cid(), "Rehearse the restore.", ["codex", "claude-code"], 60)
s_codex, s_claude = (a["no"] for a in s["asks"])
db.pickup(work4, "codex", s_codex)
db.stop(work4, "owner", cid(), "Hold everything.")
refused("closed", db.pickup, work4, "claude-code", s_claude)           # before pickup: it does not start
refused("closed", db.brief, work4, "mc", cid(), "More work.", ["codex"], 60)
refused("closed", db.correct, work4, "mc", cid(), s_codex, "Other words")
refused("closed", db.follow_up, work4, "mc", cid(), s_claude)
refused("closed", db.post, work4, "codex", cid(), "answer", "Finished while stopped.", reply_no=s_codex)   # held by the caller
assert db.waiting("mc") == [] and db.overdue("mc") == []
assert state(db, work4, s_codex)["state"] == "picked_up"               # the turn still running is not called stopped
assert db.cancel(work4, "owner", cid(), s_claude)["state"] == "cancelled"            # the owner can still call one off
db.resume(work4, "owner", cid(), "Go on.")
assert restart().pickup(work4, "codex", s_codex)["first"] is False
db.post(work4, "codex", cid(), "answer", "Restore rehearsed.", reply_no=s_codex)
assert state(db, work4, s_codex)["state"] == "answered"
print("PASS a stop starts nothing new, keeps a late reply out, and does not call a running turn stopped")

# ── a person's approval, through a restart of the program that acts on it ──
work5 = opened(db, "d-5")
target = "someone/repo#956@" + "a" * 40 + ">guard-try"
proposal = db.propose(work5, "codex", cid(), target)["no"]
digest = next(e for e in db.effects(work5, "owner") if e["no"] == proposal)["digest"]
refused("forbidden", db.decide, work5, "mc", cid(), proposal, digest, True)          # no agent's message approves
db.decide(work5, "owner", cid(), proposal, digest, True)
claim = db.claim("runner")
assert claim["target"] == target
assert restart().claim("runner") == claim                              # restarted before it began: the same one back
run = cid()
assert db.start(work5, "runner", proposal, claim["approval_no"], run, target) is True
assert restart().claim("runner") is None                               # restarted after it began: not handed out again
assert restart().start(work5, "runner", proposal, claim["approval_no"], cid(), target) is False
assert restart().start(work5, "runner", proposal, claim["approval_no"], run, target) is False   # the go-ahead is given once
assert db.finish(work5, "runner", proposal, run, "done", "merged once")["created"]
assert next(e for e in db.effects(work5, "owner") if e["no"] == proposal)["state"] == "done"
assert restart().claim("runner") is None
print("PASS an approved action is carried out once across a restart of the program that does it")

# An ask posted the earlier way (post_v1) is followed the same way from its first use.
work6 = opened(db, "d-6")
plain = db.post(work6, "mc", cid(), "ask", "An ask posted the earlier way.", target="codex")["no"]
assert state(db, work6, plain)["state"] == "sent" and state(db, work6, plain)["events"] == []
assert db.pickup(work6, "codex", plain)["first"]
assert [e["event"] for e in state(db, work6, plain)["events"]] == ["sent", "picked_up"]
late_plain = db.post(work6, "mc", cid(), "ask", "Another, never touched.", target="claude-code")["no"]
assert db.overdue("mc") == []                                          # untouched, it is not followed yet
assert db.track("codex") == 0                                          # only the lead's work, or a person's
assert db.track("mc", 60) >= 1 and db.track("mc", 60) == 0             # followed from when it was posted; once
late(work6, late_plain, "due_at")
assert [(o["no"], o["state"]) for o in db.overdue("mc")] == [(late_plain, "not_picked_up")]
assert db.pickup(work6, "claude-code", late_plain)["first"] and db.overdue("mc") == []
db.post(work6, "claude-code", cid(), "answer", "Done.", reply_no=late_plain)
earlier, now = db.pending("mc"), db.waiting("mc")
assert [a["no"] for a in earlier if a["work"] == work6] == [a["no"] for a in now if a["work"] == work6] == [plain]
assert s_claude in [a["no"] for a in earlier if a["work"] == work4]     # the earlier read is unchanged: it still lists
assert s_claude not in [a["no"] for a in now if a["work"] == work4]     # a cancelled ask; the new read leaves it out
print("PASS an ask posted the earlier way is followed from its first pickup, and pending() is unchanged")

# The agent message limit still holds for a brief: the twentieth message pauses the work.
work7 = opened(db, "d-7", members=("codex",))
for i in range(19):
    db.post(work7, "mc", cid(), "note", f"note {i}")
db.brief(work7, "mc", cid(), "The twentieth.", ["codex"], 60)
assert db.read(work7, "owner")["work"]["state"] == "stopped"
refused("closed", db.brief, work7, "mc", cid(), "The twenty-first.", ["codex"], 60)
print("PASS a brief counts toward the hourly message limit")
print("PASS work threads step 10")
