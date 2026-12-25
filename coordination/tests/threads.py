"""Work threads: the record's rules against a real database. Run by run.sh on its own database."""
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


for role in ("portal", "stranger"):
    if not admin("SELECT 1 FROM pg_roles WHERE rolname=%s", role, fetch=True):
        admin(f"CREATE ROLE {role} LOGIN")
assert T.install(OWNER) is True
assert T.install(OWNER) is False
T.grant(OWNER, INST, "portal", {"owner": "person", "mc": "agent", "claude-code": "agent", "codex": "agent"})
T.grant(OWNER, INST, "portal", {"owner": "person"})                                   # repeating a grant is harmless
portal, stranger = T.Threads(dsn("portal"), INST), T.Threads(dsn("stranger"), INST)

# The login holds no table access.
for table in ("work", "message", "member", "cursor", "guarded_effect", "acts_for"):
    c = psycopg2.connect(dsn("portal"))
    try:
        with c, c.cursor() as cur:
            cur.execute(f"SELECT 1 FROM work_threads.{table}")
        raise AssertionError(table + " was readable")
    except psycopg2.errors.InsufficientPrivilege:
        pass
    finally:
        c.close()
print("PASS the login reaches the record only through the functions")

first = cid()
opened = portal.open("owner", first, "conversation", "c-1", "Ask Codex", "Ask Codex whether the plan holds.", "mc")
work = opened["work"]
assert opened["no"] == 1 and opened["created"] and opened["ref"].startswith("T-")
again = portal.open("owner", first, "conversation", "c-1", "Ask Codex", "Ask Codex whether the plan holds.", "mc")
assert again["work"] == work and not again["created"]
same = portal.open("owner", cid(), "conversation", "c-1", "Other title", "Ask Codex whether the plan holds.", "mc")
assert same["work"] == work and not same["created"]
refused("key_conflict", portal.open, "owner", cid(), "conversation", "c-1", "x", "Something else.", "mc")
refused("forbidden", portal.open, "codex", cid(), "conversation", "c-2", "x", "An agent cannot open work.", "mc")
career = portal.open("owner", cid(), "conversation", "c-3", "x", "Private.", "mc", domain="career")["work"]
assert portal.read(career, "owner")["work"]["domain"] == "career" and portal.read(work, "owner")["work"]["domain"] == "platform"
refused("not_found", portal.read, career, "codex")            # its members only, as on any work
# Step 17: only the owner marks a work that exists, or takes the mark off; each change is one line, once.
again_key = cid()
for who in ("mc", "codex", "claude-code"):
    refused("forbidden", portal.mark_career, career, who, cid(), False)
off = portal.mark_career(career, "owner", again_key, False)
assert off["created"] and portal.mark_career(career, "owner", again_key, False)["no"] == off["no"]
refused("key_conflict", portal.mark_career, career, "owner", again_key, True)
assert portal.read(career, "owner")["work"]["domain"] == "platform" and portal.mark_career(career, "owner", cid(), False)["created"] is False
assert portal.mark_career(career, "owner", cid(), True)["created"] and portal.read(career, "owner")["work"]["domain"] == "career"
print("PASS only the owner marks a career thread or takes the mark off")
assert str(portal.find("owner", "conversation", "c-1")) == work and portal.find("owner", "conversation", "nope") is None
print("PASS open is the owner's, keeps the words whole and returns the same work for the same source")

refused("invalid", portal.post, work, "mc", cid(), "ask", "Not a member yet", target="codex")
portal.member(work, "mc", cid(), "join", "codex")
assert portal.member(work, "mc", cid(), "join", "codex")["created"] is False
ask_key = cid()
ask = portal.post(work, "mc", ask_key, "ask", "Does the plan hold?", target="codex")
assert portal.post(work, "mc", ask_key, "ask", "Does the plan hold?", target="codex")["created"] is False
refused("key_conflict", portal.post, work, "mc", ask_key, "ask", "Changed words", target="codex")
assert [a["no"] for a in portal.pending("mc")] == [ask["no"]]
refused("forbidden", portal.post, work, "codex", cid(), "ask", "An agent that does not lead", target="mc")
note = portal.post(work, "owner", cid(), "note", "One clarification: staging only.")
refused("not_found", portal.post, work, "claude-code", cid(), "note", "Not on this work")
portal.member(work, "mc", cid(), "join", "claude-code")
refused("invalid", portal.post, work, "claude-code", cid(), "answer", "Not asked", reply_no=ask["no"])
answer = portal.post(work, "codex", cid(), "answer", "It holds for staging.", reply_no=ask["no"])
refused("answered", portal.post, work, "codex", cid(), "answer", "Twice", reply_no=ask["no"])
assert portal.pending("mc") == []
for kind in ("decision", "proposal", "approval", "result", "system", "request"):
    refused("not_enabled", portal.post, work, "owner", cid(), kind, "later steps")
print("PASS one ask, one answer; a retry returns the first result and changed input is refused")

seen = portal.read(work, "claude-code")
numbers = [m["no"] for m in seen["messages"]]
assert numbers == list(range(1, seen["work"]["head"] + 1)), numbers
assert "One clarification: staging only." in [m["body"] for m in seen["messages"]]
assert seen["messages"][0]["kind"] == "request" and seen["work"]["lead"] == "mc"
page = portal.read(work, "claude-code", after=note["no"], limit=1)
assert [m["no"] for m in page["messages"]] == [note["no"] + 1] and page["next"] == note["no"] + 1
assert portal.read(work, "owner", after=seen["work"]["head"])["messages"] == []
print("PASS a later member reads everything from number 1, the clarification included")

try:
    stranger.read(work, "owner")
    raise AssertionError("an ungranted login read a thread")
except psycopg2.errors.InsufficientPrivilege:
    pass
refused("forbidden", portal.read, work, "grok")
refused("not_found", portal.read, uuid.uuid4(), "owner")
refused("forbidden", T.Threads(dsn("portal"), "elsewhere").read, work, "owner")
portal.member(work, "owner", cid(), "leave", "claude-code")
refused("not_found", portal.read, work, "claude-code")
refused("invalid", portal.member, work, "owner", cid(), "leave", "mc")
portal.member(work, "owner", cid(), "set_lead", "codex")
assert portal.read(work, "owner")["work"]["lead"] == "codex"
assert [m["role"] for m in portal.read(work, "owner")["members"] if m["participant"] == "mc"] == ["contributor"]
assert answer["no"] > ask["no"]
print("PASS grants, membership and the lead decide who reads and who asks")

head = portal.read(work, "owner")["work"]["head"]
assert portal.ack(work, "codex", 2) == {"through": 2, "created": True}
assert portal.ack(work, "codex", 2)["created"] is False and portal.ack(work, "codex", 1)["through"] == 2
assert portal.ack(work, "codex", head)["created"] is True
refused("invalid", portal.ack, work, "codex", head + 1)
refused("invalid", portal.ack, work, "codex", 0)
refused("not_found", portal.ack, work, "claude-code", 1)                       # it left this work
reached = {c["participant"]: c["through"] for c in portal.cursors(work, "owner")}
assert reached == {"codex": head, "mc": None, "owner": None}, reached
for call in ("ack_v1(text,uuid,text,bigint)", "cursors_v1(text,uuid,text)"):
    admin(f"REVOKE EXECUTE ON FUNCTION work_threads.{call} FROM portal")
assert T.install(OWNER) is False and len(portal.cursors(work, "owner")) == 3   # step 2 runs again and grants itself
print("PASS a member's acknowledged position only moves forward, only to what exists, and is kept per membership")

# Stop and the cap.
cap = portal.open("owner", uuid.uuid4(), "conversation", "c-cap", "Cap", "Cap test", "mc")["work"]
portal.member(cap, "mc", uuid.uuid4(), "join", "codex")
for i in range(19):
    portal.post(cap, "codex", uuid.uuid4(), "note", f"message {i}")
assert portal.read(cap, "owner")["work"]["state"] == "open"
assert portal.post(cap, "codex", uuid.uuid4(), "note", "the twentieth")["created"]
paused = portal.read(cap, "owner", 0, 200)
assert paused["work"]["state"] == "stopped" and "reached 20 messages" in paused["messages"][-1]["body"]
refused("closed", portal.post, cap, "codex", uuid.uuid4(), "note", "one more")
refused("closed", portal.post, cap, "mc", uuid.uuid4(), "ask", "and?", target="codex")
assert portal.post(cap, "owner", uuid.uuid4(), "note", "The owner is never refused.")["created"]
assert not [a for a in portal.pending("mc") if a["work"] == str(cap)]
refused("forbidden", portal.resume, cap, "mc", uuid.uuid4())
assert portal.resume(cap, "owner", uuid.uuid4())["created"]
assert portal.post(cap, "codex", uuid.uuid4(), "note", "counting starts again")["created"]
assert portal.read(cap, "owner")["work"]["state"] == "open"
refused("forbidden", portal.stop, cap, "codex", uuid.uuid4())                 # not the lead
press = uuid.uuid4()
assert portal.stop(cap, "mc", press, "waiting for the owner")["created"]
assert portal.stop(cap, "mc", press, "waiting for the owner")["created"] is False
assert portal.stop(cap, "owner", uuid.uuid4())["created"] is False            # already stopped
print("PASS the cap pauses at the twentieth agent message, Stop holds agents back, only a person resumes")

c = psycopg2.connect(dsn("portal"))
try:
    with c, c.cursor() as cur:
        cur.execute("CREATE TEMP TABLE acts_for (installation text, login name, participant text, kind text)")
        cur.execute("INSERT INTO acts_for VALUES (%s, 'portal', 'grok', 'person')", (INST,))
        try:
            cur.execute("SELECT work_threads.read_v1(%s,%s,'grok',0,10)", (INST, work))
            raise AssertionError("a temporary table stood in for the grants")
        except psycopg2.errors.RaiseException as exc:
            assert "work_threads:forbidden" in str(exc)
finally:
    c.close()
print("PASS a caller's temporary table cannot stand in for the grants")

# ── the guard: an agent proposes, only a person approves, a program does it once ──
T.grant(OWNER, INST, "portal", {"merger": "program"})
assert T.install(OWNER) is False                                                  # applying the steps again is safe
G = portal.open("owner", cid(), "conversation", "c-guard", "Merge it", "Get the change merged.", "mc")["work"]
portal.member(G, "mc", cid(), "join", "codex")
SHA = "a" * 40
TARGET = f"someone/repo#7@{SHA}>feature-base"
for bad in ("someone/repo#7", f"someone/repo#7@{SHA[:12]}>x", f"someone/repo#0@{SHA}>x", f"someone/repo#7@{SHA}>x y",
            f"someone/repo#7@{SHA}>x; rm -rf /", f"someone/repo#7@{SHA}>x\n"):
    refused("invalid", portal.propose, G, "codex", cid(), bad)
refused("not_found", portal.propose, G, "claude-code", cid(), TARGET)             # not on this work
press = cid()
made = portal.propose(G, "codex", press, TARGET)
assert made["created"] and portal.propose(G, "codex", press, TARGET)["created"] is False
assert portal.propose(G, "codex", cid(), TARGET)["no"] == made["no"]              # the same action is one proposal
said = portal.read(G, "owner")["messages"][-1]
assert said["kind"] == "proposal" and said["body"] == f"Merge someone/repo#7 at commit {SHA} into feature-base"
(effect,) = portal.effects(G, "owner")
assert effect["state"] == "proposed" and effect["proposed_by"] == "codex"
refused("not_enabled", portal.post, G, "codex", cid(), "approval", "yes, approved")
for who in ("codex", "mc", "merger"):
    refused("forbidden", portal.decide, G, who, cid(), made["no"], effect["digest"], True)
refused("key_conflict", portal.decide, G, "owner", cid(), made["no"], "0" * 64, True)
assert portal.claim("merger") is None                                              # nothing is approved yet
refused("forbidden", portal.claim, "codex")

into_main = portal.propose(G, "codex", cid(), f"someone/repo#8@{SHA}>main")["no"]
digest_main = [e for e in portal.effects(G, "owner") if e["no"] == into_main][0]["digest"]
refused("not_enabled", portal.decide, G, "owner", cid(), into_main, digest_main, True)
portal.decide(G, "owner", cid(), into_main, digest_main, False)
refused("answered", portal.decide, G, "owner", cid(), into_main, digest_main, True)  # no is final

def yes(work=G, no=None, digest=None):
    return portal.decide(work, "owner", cid(), no or made["no"], digest or effect["digest"], True)


def state(work=G, no=None):
    return [e for e in portal.effects(work, "owner") if e["no"] == (no or made["no"])][0]["state"]


def late(column, work=G, no=None):
    admin(f"UPDATE work_threads.guarded_effect SET {column}=now()-interval '1 day 1 hour' WHERE work_id=%s AND proposal_no=%s",
          str(work), no or made["no"])


yes()
refused("answered", portal.decide, G, "owner", cid(), made["no"], effect["digest"], True)
# Stop takes the yes back before anything starts, claimed or not.
claimed = portal.claim("merger")
portal.stop(G, "owner", cid())
assert state() == "withdrawn" and portal.claim("merger") is None
assert portal.start(G, "merger", made["no"], claimed["approval_no"], cid(), TARGET) is False
refused("closed", portal.decide, G, "owner", cid(), made["no"], effect["digest"], True)
portal.resume(G, "owner", cid())
assert portal.claim("merger") is None                                             # resuming does not bring the yes back
# A yes lapses after 24 hours, whether or not it was claimed.
yes()
late("expires_at")
assert portal.claim("merger") is None and state() == "expired"
yes()
claimed = portal.claim("merger")
late("expires_at")
assert state() == "expired" and portal.start(G, "merger", made["no"], claimed["approval_no"], cid(), TARGET) is False
refused("answered", portal.finish, G, "merger", made["no"], cid(), "done")          # nothing was started
# Once, by one execution.
yes()
taken = portal.claim("merger")
assert taken["target"] == TARGET and portal.claim("merger") == taken              # a lost reply gets the same one
run = cid()
assert portal.start(G, "merger", made["no"], taken["approval_no"], run, TARGET + "x") is False   # not what was approved
refused("invalid", portal.start, G, "merger", made["no"], taken["approval_no"], uuid.UUID(int=0), TARGET)
assert portal.start(G, "merger", made["no"], taken["approval_no"], run, TARGET) is True
assert portal.start(G, "merger", made["no"], taken["approval_no"], run, TARGET) is False    # given once
assert portal.start(G, "merger", made["no"], taken["approval_no"], cid(), TARGET) is False
assert portal.claim("merger") is None and state() == "running"                    # never handed out after it started
refused("answered", portal.decide, G, "owner", cid(), made["no"], effect["digest"], False)
refused("forbidden", portal.finish, G, "codex", made["no"], run, "done")
refused("not_found", portal.finish, G, "merger", made["no"], uuid.UUID(int=0), "failed")    # "never started" is too late
refused("not_found", portal.finish, G, "merger", made["no"], cid(), "done")
late("started_at")                                                            # no word for too long: reads held
assert state() == "held"
refused("answered", portal.finish, G, "merger", made["no"], run, "failed")
assert portal.finish(G, "merger", made["no"], run, "held", "the reply was lost")["created"]
assert portal.claim("merger") is None
refused("answered", portal.finish, G, "merger", made["no"], run, "failed")          # unknown is not turned into "no"
assert portal.propose(G, "codex", cid(), TARGET)["no"] == made["no"]
other = portal.open("owner", cid(), "conversation", "c-guard-2", "Again", "Merge it from here.", "mc")["work"]
portal.member(other, "mc", cid(), "join", "codex")
refused("answered", portal.propose, other, "codex", cid(), TARGET)                  # nor from other work
refused("answered", portal.propose, other, "codex", cid(), f"Someone/Repo#99@{SHA}>feature-base")   # nor renumbered
assert portal.finish(G, "merger", made["no"], run, "done", "it was merged")["created"]
assert portal.finish(G, "merger", made["no"], run, "done", "it was merged")["created"] is False
assert state() == "done"
assert portal.read(G, "owner", 0, 200)["messages"][-1]["body"].startswith("Done: Merge someone/repo#7")

# The message limit stops the work, and takes a yes back just as Stop does.
nine = portal.propose(G, "codex", cid(), f"someone/repo#9@{'9' * 40}>feature-base")["no"]
digest_nine = [e for e in portal.effects(G, "owner") if e["no"] == nine][0]["digest"]
yes(no=nine, digest=digest_nine)
for i in range(30):
    if portal.read(G, "owner")["work"]["state"] != "open":
        break
    portal.post(G, "codex", cid(), "note", f"message {i}")
assert state(no=nine) == "withdrawn"
# Another person on the work is not its owner.
T.grant(OWNER, INST, "portal", {"guest": "person"})
portal.resume(G, "owner", cid())
portal.member(G, "owner", cid(), "join", "guest")
refused("forbidden", portal.decide, G, "guest", cid(), nine, digest_nine, True)
portal.stop(G, "mc", cid())
refused("forbidden", portal.resume, G, "guest", cid())                         # nor can they start it again
portal.resume(G, "owner", cid())
# A proposal is one of an agent's twenty messages an hour.
CAP = portal.open("owner", cid(), "conversation", "cap-proposal", "Cap", "count to twenty", "mc", "platform")["work"]
portal.member(CAP, "owner", cid(), "join", "codex")
for i in range(19):
    portal.post(CAP, "codex", cid(), "note", f"note {i}")
portal.propose(CAP, "codex", cid(), "someone/repo#90@" + "9" * 40 + ">feature-base")
assert portal.read(CAP, "owner")["work"]["state"] == "stopped"
refused("closed", portal.post, CAP, "codex", cid(), "note", "twenty-one")
# Claims that died before starting do not use up the room for proposals.
for i in range(6):
    n = portal.propose(other, "codex", cid(), f"someone/repo#{20 + i}@{format(i, '040x')}>feature-base")["no"]
    d = [e for e in portal.effects(other, "owner") if e["no"] == n][0]["digest"]
    yes(other, n, d)
    assert portal.claim("merger")["no"] == n
    late("claimed_at", other, n)
    assert state(other, n) == "expired"
    portal.decide(other, "owner", cid(), n, d, False)
print("PASS only the owner approves, once, for 24 hours; main is refused; every stop withdraws; unknown is never retried")

# ── step 4: the lead proposes a conclusion, the owner settles it, finished work is listed ──
D = portal.open("owner", cid(), "conversation", "conclude-1", "Which layout?", "pick one", "mc", "platform")["work"]
portal.member(D, "owner", cid(), "join", "codex")
refused("invalid", portal.propose_conclusion, D, "mc", cid(), "nothing has been answered")
q = portal.post(D, "mc", cid(), "ask", "which?", target="codex")["no"]
answered = portal.post(D, "codex", cid(), "answer", "the second", reply_no=q)["no"]
refused("forbidden", portal.propose_conclusion, D, "codex", cid(), "not the lead")
first = portal.propose_conclusion(D, "mc", cid(), "Use the second layout, because it reads better.")["no"]
assert portal.outcome(D, "owner")["proposed"]["no"] == first and portal.outcome(D, "owner")["state"] == "open"
assert [w for w in portal.works("owner") if w["work"] == str(D)][0]["needs_owner"]
refused("forbidden", portal.conclude, D, "mc", cid(), first)                   # the lead cannot settle it
T.grant(OWNER, INST, "portal", {"guest": "person"})
portal.member(D, "owner", cid(), "join", "guest")
refused("forbidden", portal.conclude, D, "guest", cid(), first)                # nor can another person on the work
assert portal.conclude(D, "owner", cid(), first, yes=False, words="ask Claude too")["created"]
assert portal.outcome(D, "owner")["state"] == "open" and not portal.outcome(D, "owner")["proposed"]
refused("key_conflict", portal.conclude, D, "owner", cid(), first)             # no longer on offer
second = portal.propose_conclusion(D, "mc", cid(), "Still the second.")["no"]
effect = portal.propose(D, "codex", cid(), "someone/repo#91@" + "1" * 40 + ">feature-base")["no"]
digest = [e for e in portal.effects(D, "owner") if e["no"] == effect][0]["digest"]
portal.decide(D, "owner", cid(), effect, digest, True)
done = portal.conclude(D, "owner", cid(), second)
got = portal.outcome(D, "owner")
assert got["state"] == "concluded" and got["decision"]["body"] == "Concluded: Still the second."
assert got["decision"]["rests_on"] == [answered]
assert [e for e in portal.effects(D, "owner") if e["no"] == effect][0]["state"] == "withdrawn"
refused("closed", portal.post, D, "owner", cid(), "note", "too late")
refused("closed", portal.post, D, "codex", cid(), "note", "too late")
assert not [a for a in portal.pending("mc") if a["work"] == str(D)]
listed = [w for w in portal.works("owner") if w["work"] == str(D)][0]
assert listed["state"] == "concluded" and listed["decision"] == "Concluded: Still the second." and not listed["needs_owner"]
refused("invalid", portal.reopen, D, "owner", cid(), "  ")
refused("forbidden", portal.reopen, D, "guest", cid(), "because")
assert portal.reopen(D, "owner", cid(), "the second broke on phones")["created"]
assert portal.outcome(D, "owner")["state"] == "open" and not portal.outcome(D, "owner")["decision"]
third = portal.propose_conclusion(D, "mc", cid(), "Use the first.")["no"]
own = portal.conclude(D, "owner", cid(), None, words="Neither: keep what we have.")   # the owner overrides
assert portal.outcome(D, "owner")["decision"]["body"] == "Concluded: Neither: keep what we have."
assert {w["work"] for w in portal.works("guest")} == {str(D), str(G)}           # only work they are on
print("PASS the lead proposes a conclusion, only the owner settles or reopens it, and finished work is listed")

# A proposed conclusion counts toward the hourly limit, and an ask from before a reopening is never pending again.
L = portal.open("owner", cid(), "conversation", "conclude-cap", "Cap", "go", "mc", "platform")["work"]
portal.member(L, "owner", cid(), "join", "codex")
q = portal.post(L, "mc", cid(), "ask", "one?", target="codex")["no"]
portal.post(L, "codex", cid(), "answer", "yes", reply_no=q)
stale = portal.post(L, "mc", cid(), "ask", "unanswered", target="codex")["no"]
made = 0
while portal.outcome(L, "owner")["state"] == "open":
    portal.propose_conclusion(L, "mc", cid(), f"Version {made}.")
    made += 1
    assert made < 25, "the lead was never paused"
assert made == 18                                                              # two asks and eighteen proposals
portal.conclude(L, "owner", cid(), None, words="Done.")
portal.reopen(L, "owner", cid(), "again")
assert not [a for a in portal.pending("mc") if a["work"] == str(L)] and stale
later = portal.post(L, "mc", cid(), "ask", "after", target="codex")["no"]
assert [a["no"] for a in portal.pending("mc") if a["work"] == str(L)] == [later]
print("PASS the limit covers proposed conclusions, and old asks stay behind after a reopening")
