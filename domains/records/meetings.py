"""Rooms R1: meetings with server-hosted teammates (Master Craftsman first).

Specification: docs/specs/minimoi-connected-work/ROOMS_R1.md (v0.5.1).

Records owns scheduling, turn state and the only write path. A sibling worker
claims bounded turns over HTTP with a work-scoped credential and posts each
reply as the teammate, with the teammate's own membership-scoped credential.
No model is called here.

Schema: new tables only. No existing table gains a column and the store's
schema_version is not bumped, so the previous Records image starts and runs on
a migrated database (rollback keeps every accepted record; spec §3.2, §7).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from domains.records.store import Problem, canonical, now, string


SCHEMA = """
CREATE TABLE IF NOT EXISTS room_generations(
    room TEXT PRIMARY KEY,generation TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meetings(
    room TEXT PRIMARY KEY,kind TEXT NOT NULL,brief TEXT NOT NULL,facilitator TEXT,
    language TEXT,cursor INTEGER NOT NULL,remaining INTEGER NOT NULL,max_turns INTEGER NOT NULL,
    window_s INTEGER NOT NULL,window_expires TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS member_rsvp(
    room TEXT NOT NULL,actor TEXT NOT NULL,rsvp TEXT NOT NULL,rsvp_at TEXT,rsvp_reason TEXT,
    PRIMARY KEY(room,actor));
CREATE TABLE IF NOT EXISTS presence(
    scope TEXT NOT NULL,actor TEXT NOT NULL,kind TEXT NOT NULL,observed_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,source TEXT NOT NULL,PRIMARY KEY(scope,actor,kind));
CREATE TABLE IF NOT EXISTS credential_scopes(
    credential_id TEXT PRIMARY KEY,scope TEXT NOT NULL,operations TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hosted_teammates(
    installation_id TEXT NOT NULL,principal TEXT NOT NULL,created TEXT NOT NULL,
    PRIMARY KEY(installation_id,principal));
CREATE TABLE IF NOT EXISTS turns(
    id TEXT PRIMARY KEY,room TEXT NOT NULL,generation TEXT NOT NULL,addressee TEXT NOT NULL,
    trigger_seq INTEGER NOT NULL,attempt INTEGER NOT NULL,state TEXT NOT NULL,claimed_by TEXT,
    claim_id TEXT,lease_until TEXT,budget_reserved INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL,
    expires TEXT NOT NULL,snapshot_through_seq INTEGER,result TEXT,disposition TEXT,stop_ack TEXT,
    updated TEXT NOT NULL,UNIQUE(room,addressee,trigger_seq,attempt));
CREATE INDEX IF NOT EXISTS turns_room ON turns(room,addressee,state);
CREATE TABLE IF NOT EXISTS teammates(
    principal TEXT PRIMARY KEY,host TEXT NOT NULL,connector TEXT NOT NULL,tools_profile TEXT NOT NULL,
    max_turn_s INTEGER NOT NULL,max_turns_per_meeting INTEGER NOT NULL,max_concurrency INTEGER NOT NULL,
    billing_route TEXT NOT NULL,auto_accept INTEGER NOT NULL,rsvp_timeout_s INTEGER NOT NULL,
    proven_at TEXT,last_failure_at TEXT,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meeting_waits(
    room TEXT NOT NULL,actor TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(room,actor));
CREATE TABLE IF NOT EXISTS routing_notes(
    room TEXT NOT NULL,trigger_seq INTEGER NOT NULL,addressee TEXT NOT NULL,label TEXT NOT NULL,
    disposition TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(room,trigger_seq,addressee));
CREATE TABLE IF NOT EXISTS turn_order(
    turn_id TEXT PRIMARY KEY,round_id TEXT NOT NULL,position INTEGER NOT NULL,waits_for TEXT,
    claimable_at TEXT,released_at TEXT,release_reason TEXT);
CREATE INDEX IF NOT EXISTS turn_order_round ON turn_order(round_id,position);
CREATE TABLE IF NOT EXISTS discussion_turns(
    turn_id TEXT PRIMARY KEY,question_event TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS round_handoffs(
    round_id TEXT PRIMARY KEY,source_turn TEXT NOT NULL,question_event TEXT NOT NULL,
    recipient TEXT NOT NULL,response_turn TEXT NOT NULL,created TEXT NOT NULL);
-- One follow-up per recipient prevents an early courtesy question from
-- consuming the other teammate's reply. Keep round_handoffs for rollback:
-- older code still sees the round as used and will not create extra turns.
CREATE TABLE IF NOT EXISTS round_peer_replies(
    round_id TEXT NOT NULL,source_turn TEXT NOT NULL,question_event TEXT NOT NULL,
    recipient TEXT NOT NULL,response_turn TEXT NOT NULL,created TEXT NOT NULL,
    PRIMARY KEY(round_id,recipient));
INSERT OR IGNORE INTO round_peer_replies SELECT * FROM round_handoffs;
CREATE TABLE IF NOT EXISTS teammate_status(
    principal TEXT PRIMARY KEY,unready TEXT,observed_at TEXT NOT NULL);
INSERT OR IGNORE INTO meta VALUES('rooms_r1_schema','1');
"""

ACTIVE = ("claimed", "running", "cancel_requested", "recovering")
RECONCILED = ("unresolved_started", "confirmed_absent")    # the only uncertain dispositions Retry accepts   # hold the (room, addressee) slot
TERMINAL = ("committed", "cancelled", "superseded", "expired", "failed", "abandoned")
LEASE_S = 60
TURN_TTL_S = 600
ANSWERING_TTL_S = 90
HERE_TTL_S = 90
REACHABLE_TTL_S = 180
READYZ_FRESH_S = 60
SNAPSHOT_LIMIT = 40
DEFAULT_MAX_TURNS = 200       # per participant and per meeting, per hour window; the owner renews a meeting to reset it
DEFAULT_WINDOW_S = 3600
PROOF_WINDOW_S = 900
PROOF_QUESTION = ("Proof turn: please introduce yourself in one or two sentences and say what you can "
                  "and cannot do in this meeting.")
SNAPSHOT_KINDS = ("message", "proposal", "decision", "task", "task_update", "checkpoint", "document")
DEFAULT_FACILITATOR = "mc"
ROUND_AWAY_S = 90          # R3a: a queued teammate that does not start within this after its turn comes is skipped
ROUND_UNRECONCILED_S = 120  # R3a: an unreconciled uncertain predecessor releases its successor after this
EVERYONE = ("everyone", "all")
# #699: a turn its teammate declined while its route was working: MC paused for the owner, MC answering elsewhere,
# messages waiting ahead of this one, or Records itself not admitting the turn. Shown in the room with its reason and
# open to Retry, but not a reachability failure: the badge stays as the worker's check-ins say.
HELD_NOT_FAILED = ("mc_paused", "mc_busy", "mc_queue_pending", "admission_refused")
_HELD_SQL = ",".join(f"'{d}'" for d in HELD_NOT_FAILED)
UNREADY_TEXT = {"runner_changed_since_proof": "changed since its proof — Prove again",
                "not_proven_with_this_runner": "not yet proven on this connector — Prove first",
                "signed_out": "its CLI is signed out on this Mac",
                "startup_inputs": "extra startup instructions found on this Mac; it stays away until they are gone",
                "runner_unavailable": "its CLI is not available on this Mac"}
# The connector's own report that the proof Records holds is not for the program it runs now (another runner, or the
# program changed). Records keeps proven_at (#548: nothing clears it); the owner is offered the proof again.
PROOF_AGAIN = ("not_proven_with_this_runner", "runner_changed_since_proof")
MENTION = re.compile(r"(?<![\w@.])@([A-Za-z][A-Za-z0-9_-]{0,59})")
HEX32 = re.compile(r"[0-9a-f]{32}")


def stamp(delta_s=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def response_key(addressee, turn_id):
    return f"{addressee}-response:{turn_id}"


def ensure_schema(db):
    db.executescript(SCHEMA)
    from domains.records import room_approval
    room_approval.ensure_schema(db)
    # Every room present at migration gets a generation (the fence, spec §3.2).
    for row in db.execute("SELECT id FROM rooms WHERE id NOT IN (SELECT room FROM room_generations)").fetchall():
        db.execute("INSERT INTO room_generations VALUES(?,?,?)", (row["id"], str(uuid4()), now()))


def generation(db, room):
    """The room's current generation; created on first use for rooms made later
    (including by an older image after a rollback)."""
    row = db.execute("SELECT generation FROM room_generations WHERE room=?", (room,)).fetchone()
    if row:
        return row["generation"]
    value = str(uuid4())
    db.execute("INSERT INTO room_generations VALUES(?,?,?)", (room, value, now()))
    return value


def regenerate(db, room):
    value = str(uuid4())
    db.execute("INSERT INTO room_generations VALUES(?,?,?) ON CONFLICT(room) DO UPDATE SET "
               "generation=excluded.generation,updated=excluded.updated", (room, value, now()))
    return value


def scope_of(db, credential_id):
    if not credential_id:
        return None
    row = db.execute("SELECT scope,operations FROM credential_scopes WHERE credential_id=?", (credential_id,)).fetchone()
    return {"scope": row["scope"], "operations": json.loads(row["operations"])} if row else None


def rsvp_of(db, room, actor):
    """A member without a row reads accepted (members added before R1)."""
    row = db.execute("SELECT rsvp,rsvp_at,rsvp_reason FROM member_rsvp WHERE room=? AND actor=?", (room, actor)).fetchone()
    return dict(row) if row else {"rsvp": "accepted", "rsvp_at": None, "rsvp_reason": None}


def accepted_member(db, room, actor, contributor=True):
    member = db.execute("SELECT role FROM members WHERE room=? AND actor=?", (room, actor)).fetchone()
    if not member or (contributor and member["role"] != "contributor"):
        return False
    return rsvp_of(db, room, actor)["rsvp"] == "accepted"


def membership_credential_valid(db, principal):
    row = db.execute("""SELECT 1 FROM client_credentials c JOIN client_installations i ON i.id=c.installation
        JOIN credential_scopes s ON s.credential_id=c.id
        WHERE i.principal=? AND s.scope='membership' AND c.revoked IS NULL AND (c.expires IS NULL OR c.expires>?)""",
                     (principal, now())).fetchone()
    return bool(row)


def card(db, principal):
    row = db.execute("SELECT * FROM teammates WHERE principal=?", (principal,)).fetchone()
    return dict(row) if row else None


def hosted(db, principal):
    return bool(db.execute("SELECT 1 FROM hosted_teammates WHERE principal=?", (principal,)).fetchone())


def route_here(db, principal):
    """FF-05: can a turn for this teammate reach anyone on this Records host? A connector or worker is bound here
    (hosted_teammates) AND it has shown it works here: proven by a committed reply, or its worker checking in
    right now (any readyz report, ready or not). Production has a Claude Code card but no connector runs against
    it, so Claude is never proven or checked in there: it reads "not available here" without any environment
    check, and turns available the day a route checks in."""
    record = card(db, principal)
    return bool(record and hosted(db, principal) and (record["proven_at"] or fresh(db, "*", principal, "reachable")
                                                      or fresh(db, "*", principal, "checked_in")))


def label_of(db, principal):
    row = db.execute("SELECT label FROM principals WHERE id=?", (principal,)).fetchone()
    return row["label"] if row else principal


def fresh(db, scope, actor, kind):
    return bool(db.execute("SELECT 1 FROM presence WHERE scope=? AND actor=? AND kind=? AND expires_at>?",
                           (scope, actor, kind, now())).fetchone())


def set_presence(db, scope, actor, kind, ttl, source):
    db.execute("""INSERT INTO presence VALUES(?,?,?,?,?,?) ON CONFLICT(scope,actor,kind) DO UPDATE SET
        observed_at=excluded.observed_at,expires_at=excluded.expires_at,source=excluded.source""",
               (scope, actor, kind, now(), stamp(ttl), source))


def clear_presence(db, scope, actor, kind):
    db.execute("DELETE FROM presence WHERE scope=? AND actor=? AND kind=?", (scope, actor, kind))


def set_turn(db, turn_id, **values):
    values["updated"] = now()
    columns = ",".join(f"{k}=?" for k in values)
    db.execute(f"UPDATE turns SET {columns} WHERE id=?", (*values.values(), turn_id))


def turn_row(db, turn_id):
    row = db.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
    if not row:
        raise Problem("Turn not found", 404)
    return dict(row)


def proven_or_proof(db, room, principal):
    record = card(db, principal)
    if record and record["proven_at"]:
        return True
    meeting = db.execute("SELECT kind FROM meetings WHERE room=?", (room,)).fetchone()
    return bool(meeting and meeting["kind"] == "proof")


def sweep(db):
    """Records-owned lease expiry (spec §3.4). Runs inside every meeting route."""
    moment = now()
    for row in db.execute("SELECT id,state,room,addressee FROM turns WHERE state IN "
                          "('claimed','running','recovering','cancel_requested') AND lease_until<?", (moment,)).fetchall():
        if row["state"] == "cancel_requested":
            set_turn(db, row["id"], state="cancelled", stop_ack="none", disposition="fenced_without_ack")
        else:
            # Unreconciled until the worker checks its journal (review F3).
            set_turn(db, row["id"], state="uncertain", disposition="lease_expired")
        clear_presence(db, row["room"], row["addressee"], "answering")
        # A dead worker must not keep a fresh "reachable" badge (review F10).
        clear_presence(db, "*", row["addressee"], "reachable")
        db.execute("UPDATE teammates SET last_failure_at=?,updated=? WHERE principal=?", (moment, moment, row["addressee"]))
    db.execute("UPDATE turns SET state='expired',disposition='not_answered_busy',updated=? "
               "WHERE state='queued' AND expires<=?", (moment, moment))
    round_progress(db, moment)
    archive_finished_proofs(db, moment)


def archive_finished_proofs(db, moment=None):
    """#548: a proof meeting is Records' own one-question room, not one of Robert's meetings. Once its turn is
    finished (answered, failed or expired) it leaves the Active list. Archive here is the same visibility-only
    flag the owner's Archive sets: the record is kept, nothing is closed, and any new activity in the room brings
    it back. A proof room Robert wrote more in, or one already archived or restored once, is left alone."""
    moment = moment or now()
    marks = ",".join("?" for _ in TERMINAL)
    rows = db.execute(f"""SELECT m.room FROM meetings m WHERE m.kind='proof'
        AND NOT EXISTS(SELECT 1 FROM room_archive a WHERE a.room=m.room)
        AND EXISTS(SELECT 1 FROM turns t WHERE t.room=m.room)
        AND NOT EXISTS(SELECT 1 FROM turns t WHERE t.room=m.room AND t.state NOT IN ({marks}))
        AND (SELECT COUNT(*) FROM events e WHERE e.room=m.room AND e.actor='robert' AND e.kind='message') <= 1""",
                      TERMINAL).fetchall()
    for row in rows:
        through = db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE room=?", (row["room"],)).fetchone()[0]
        found = db.execute("SELECT updated FROM rooms WHERE id=?", (row["room"],)).fetchone()
        if found is None:                      # a proof room without its rooms row: leave it, never fail the read
            continue
        last = found["updated"]
        db.execute("""INSERT INTO room_archive(room,version,archived_at,archived_by,last_activity,through_seq,
            restored_at,restored_by) VALUES(?,?,?,?,?,?,NULL,NULL)""", (row["room"], 1, moment, "records", last, through))


# Spoken aliases are directory data, shared by requests, waits and resolution.
DIRECTORY = json.loads(Path(__file__).with_name("teammate_directory.json").read_text())
BOUNDARY = r"(?:^|[.!?;]\s+|\n[ \t]*|\band\s+)"
LEAD = r"(?:(?:okay|ok|hey|hi|hello|so)[, \t]+)*"
# For punctuation-free voice, require a request-shaped tail rather than
# assuming any noun phrase after a name grants tools.
IMPERATIVE = re.compile(r"^(?:double[- ]?check|verify|track|register|set up|setup|handle|own|lead|follow up|look into|open|create|add|help|ask|discuss|listen|answer|investigate|report|check|inspect|review|read|file|summarise|summarize|tell|show|find|explain|compare|draft|write|update|remove|delete|cancel|stop|wait|pause|resume|hold|stay|run|test|deploy|fix|build|plan|schedule|search|look|confirm|give|take|make|continue|proceed|retry|prove|send|start|end|save|record)\b", re.I)
QUESTION = re.compile(r"^(?:what|how|why|when|where|who|which)\b|^(?:can|could|would|will|should|did|do|have|are)\s+you\b|^you\s+(?:here|there)\b", re.I)
COURTESY = re.compile(r"^(?:thanks|thank you|hello|hi|hey|great|well done)\b", re.I)
# FF-09 (1.2 fast-follow, answer A6): "To: Automatic" with nobody named gets ONE answer, not one from everyone.
# Deterministic keyword rules, no model call: MC for build and technical work, CoS for planning and how things work,
# CoS whenever it is unclear. Saying "everyone"/"both of you" in the message, or choosing Everyone in To, still asks all.
BUILD_TOPICS = re.compile(r"\b(?:build|builds|built|deploy\w*|release|ship|bug|bugs|defect\w*|issue|issues|fix\w*|code|coding|"
                          r"test|tests|testing|ci|pipeline|pr|prs|pull request|merge\w*|commit\w*|branch\w*|error\w*|crash\w*|"
                          r"logs?|server\w*|container\w*|docker|database|db|postgres|api|endpoint\w*|git|github|"
                          r"health|healthy|outage|broken|failing|failed|install\w*|config\w*|migration\w*|script\w*|"
                          r"latency|performance|production|prod|staging|worker\w*|connector\w*|flicker|refactor\w*|repo\w*)\b", re.I)
PLANNING_TOPICS = re.compile(r"\b(?:plan|plans|planning|priorit\w*|schedule\w*|roadmap\w*|strateg\w*|goals?|decide|decision\w*|"
                             r"agenda|focus|next steps?|today|tomorrow|this week|next week|career|meeting\w*|"
                             r"how (?:does|do|did|is|are|should|would)|explain\w*|work on|walk me through)\b", re.I)
EVERYONE_SPOKEN = re.compile(r"(?<!\w)@?(?:everyone|everybody)\b|(?<!\w)@all\b|\b(?:all|both) of you\b|\byou (?:both|two|all)\b", re.I)


# "MC, thanks. Which tool would you bring?" (staging, 8 December): CoS answered, because the thanks hid the question after it.
_POLITE = r"(?:(?:please|just|now|then|and|also|but|(?:can|could|would|will)[ \t]+you)[ \t]+)*"
# Asking someone to wait is no request for an answer, however it is put. "Stop the deploy" is one.
WAIT_CLAUSE = re.compile(r"(?:^|(?<=[.!?;:,\n]))[ \t]*" + _POLITE + r"(?:(?:wait|stay|hold)\b[^.!?;,\n]*(?:,[ \t]*please[ \t]*(?=[.!?;\n]|$))?|(?:pause|stop)(?:[ \t,]+(?:now|please|here))*[ \t]*(?=[.!?;\n]|$))[?]?", re.I)
ASKS = re.compile(r"(?:^|[.!?;:\n])[ \t]*" + _POLITE + r"(?:" + IMPERATIVE.pattern[1:] + r"|" + QUESTION.pattern.replace("^", "") + r")"
                  r"|,[ \t]*(?:and[ \t]+|but[ \t]+)?(?:please|(?:can|could|would|will)[ \t]+you)[ \t]+\w|\w[^.!?\n]*\?", re.I)


def asks(text):
    """Does something follow the courtesy that wants an answer or an action?"""
    rest = COURTESY.sub("", text.strip(" \t\n,;:—–-"), count=1).lstrip(" \t,;:—–-")
    return bool(ASKS.search(WAIT_CLAUSE.sub("", rest)))


def thanked(db, room, prose):
    """(teammate, what follows the name) when he thanks or greets exactly one teammate by name and names nobody else, or None."""
    if EVERYONE_SPOKEN.search(prose):
        return None
    found = []
    for row in db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert'", (room,)):
        name = r"(?<!\w)(?P<name>@?(?:" + "|".join(re.escape(a) for a in sorted(aliases(row), key=len, reverse=True)) + r"))(?!\w)"
        hits = [h for h in re.finditer(name, prose, re.I) if h.group("name") != "cos" or h.start() == 0
                or re.match(r"[ \t]*(?:[.!?,;:\n]|$)", prose[h.end():])]                # conversational "cos it's late"
        if not hits:
            continue
        first = hits[0]
        before, after = prose[:first.start()], prose[first.end():]
        courtesy = COURTESY.pattern[1:]
        named_first = re.fullmatch(LEAD, before, re.I) and re.match(r"[ \t,;:—–-]*" + courtesy, after, re.I)
        named_last = (re.fullmatch(LEAD + courtesy + r"(?:[ \t]*,?[ \t]*|[^.!?;\n]*,[ \t]*)", before, re.I)
                      and (re.match(r"[ \t]*(?:[.!?,;:—–\n-]|$)", after) or QUESTION.match(after.lstrip()) or re.match(r"[ \t]+(?:please|for)\b", after, re.I)))
        found.append((row["id"], after.lstrip(" \t,;:—–-") if named_first else after) if named_first or named_last else None)
    return found[0] if len(found) == 1 else None


def auto_responder(text, available):
    """The one teammate who answers an unaddressed message: CoS unless the message is plainly build or technical."""
    prose = owner_prose(text)
    build, planning = len(BUILD_TOPICS.findall(prose)), len(PLANNING_TOPICS.findall(prose))
    preferred = ("mc", "cos") if build > planning else ("cos", "mc")
    return next((p for p in preferred if p in available), available[0])


def aliases(row):
    return {row["id"], row["label"], row["label"].replace(" ", ""),
            *DIRECTORY.get(row["id"], {}).get("spoken_aliases", [])}


def owner_prose(text):
    """Remove quoted/code evidence; retain explicit mention lines as owner text."""
    text = re.sub(r"```[\s\S]*?(?:```|$)", "", text or "")
    text = re.sub(r'`[^`]*`|"[^"\n]*"|“[^”\n]*”', "", text)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">")).strip()


def addressed_names(db, room, text):
    """One interpretation for routing and resume, regardless of input modality."""
    text = owner_prose(text)
    # Old UI audience prefixes must not authorize everyone when the actual
    # message names a specific agent. A single @name line is a direct address.
    lines = text.splitlines()
    if len(lines) > 1 and re.fullmatch(r"(?:@[\w-]+[ \t]+)+@[\w-]+[ \t]*", lines[0]):
        return addressed_names(db, room, "\n".join(lines[1:]))
    names = []
    for row in db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert'", (room,)):
        for alias in sorted(aliases(row), key=len, reverse=True):
            # A trailing vocative is explicit, except courtesy-only messages.
            trailing = re.search(r",[ \t]*@?" + re.escape(alias) + r"[ \t]*[?!.]*(?=$|\n)", text, re.I)
            preceding_clause = re.split(r"[.!?;\n]", text[:trailing.start()])[-1].strip() if trailing else ""
            if trailing and preceding_clause and not COURTESY.match(preceding_clause):
                names.append(row["id"])
                break
            pattern = BOUNDARY + LEAD + r"(?P<name>@?" + re.escape(alias) + r")(?=$|[\s,;:!?—–-]|['’]s)"
            for match in re.finditer(pattern, text, re.I):
                after = text[match.end():]
                punctuated = bool(re.match(r"[ \t]*[,;:—–-]", after))
                if match.group('name') == 'cos' and match.start('name') != 0 and not punctuated:
                    continue  # conversational "and cos ..." is not an addressee
                tail = after.lstrip(" \t,;:—–-\n")
                request = re.sub(r"^(?:(?:please|just)\s+)+", "", tail, flags=re.I)
                question = bool(re.match(r"^(?:is|did|are|have|has|does|was|were|can|could|would|will|should)\b[^.!?;\n]*\?", tail, re.I))
                if tail and not COURTESY.match(tail) and (punctuated or question or IMPERATIVE.match(request) or QUESTION.match(request)):
                    names.append(row["id"])
                    break
            if row["id"] in names:
                break
            # Natural speech names an agent without a comma: "MC you are the builder. Create…",
            # "I'd like MC to double check that", "have MC open a defect", "MC should create the issue".
            name = r"@?" + re.escape(alias)
            third_person = re.search(
                r"\b(?:i['’]?d like|i would like|i want|i need|please have|have|ask|let|get)[ \t]+" + name
                + r"[ \t]+(?:to[ \t]+)?(?P<verb>\S.*)", text, re.I)
            modal = re.search(BOUNDARY + LEAD + name
                              + r"[ \t]+(?:should|needs? to|is to)[ \t]+(?P<verb>\S.*)", text, re.I)
            direct = re.search(BOUNDARY + LEAD + name + r"[ \t]+you\b(?![ \t]+(?:know|see)\b)", text, re.I)
            if direct or any(m and IMPERATIVE.match(re.sub(r"^(?:(?:please|just|also)\s+)+", "", m.group("verb"), flags=re.I))
                             for m in (third_person, modal)):
                names.append(row["id"])
                break
    # Stacked names share one request: "MC and CoS, please join", "MC, CoS: check this".
    rows = list(db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert'", (room,)))
    addressed = "|".join(re.escape(a) for r in rows if r["id"] in names for a in aliases(r))
    if addressed:
        for row in rows:
            if row["id"] in names:
                continue
            for alias in aliases(row):
                if re.search(BOUNDARY + LEAD + r"@?" + re.escape(alias) + r"[ \t]*(?:,[ \t]*(?:and[ \t]+)?|and[ \t]+|&[ \t]*)@?(?:"
                             + addressed + r")(?!\w)[ \t]*[,;:—–-]", text, re.I) or re.search(
                        BOUNDARY + LEAD + r"@?(?:" + addressed + r")[ \t]*(?:,[ \t]*(?:and[ \t]+)?|and[ \t]+|&[ \t]*)@?"
                        + re.escape(alias) + r"(?!\w)[ \t]*[,;:—–-]", text, re.I):
                    names.append(row["id"])
                    break
    if not names:
        one = thanked(db, room, text)
        if one and asks(one[1]):
            names.append(one[0])
    return names


def waiting_names(db, room, text, *, ambiguous=False):
    text = owner_prose(text)
    waiting = []
    ending = r"[ \t]*[,;:—–-]" if ambiguous else r"[ \t]*(?=[.!?\n]|$)"
    for row in db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert'", (room,)):
        for alias in aliases(row):
            if re.search(BOUNDARY + LEAD + r"@?" + re.escape(alias) + r"\s*[,;:—–-]?\s*(?:please\s+)?(?:just\s+)?(?:wait|pause|stop|stay quiet|hold off)(?:[ \t]+until I ask)?(?:[ \t]+please)?" + ending, text, re.I):
                waiting.append(row["id"])
                break
    return waiting


def absent_addressed(db, room, prose):
    """Known teammates named with an explicit @ who aren't members of this room."""
    members = {row["actor"] for row in db.execute("SELECT actor FROM members WHERE room=?", (room,))}
    typed = re.findall(r"(?<![\w@])@([\w-]+)", prose)
    named = {m.lower() for m in typed}
    found = []
    for row in db.execute("SELECT id,label FROM principals WHERE id<>'robert' ORDER BY id"):
        if row["id"] not in members and named & {a.lower() for a in aliases(row)}:
            found.append(row["id"])
    # The directory's teammates count even on a host where they have no principal yet.
    for name in sorted(DIRECTORY):
        forms = {name.lower(), *(a.lower() for a in DIRECTORY[name].get("spoken_aliases", []))}
        if name not in members and name not in found and named & forms:
            found.append(next(m for m in typed if m.lower() in forms))      # the note shows it as he wrote it
    return found


def routing_names(db, room, body, target, meeting):
    """Return audience and the subset authorized for normal owner turns."""
    selected = list(target) if isinstance(target, list) else [target] if target else []
    spoken = addressed_names(db, room, body)
    if meeting["kind"] == "proof":
        names = selected or spoken or [meeting["facilitator"] or "mc"]
        return names, set(names)
    specific = len(selected) == 1 and selected[0].lower() not in EVERYONE
    if specific:
        # A selected recipient is not permission to resume them on a courtesy.
        courtesy_body = owner_prose(body)
        for row in db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=?", (room,)):
            for alias in sorted(aliases(row), key=len, reverse=True):
                courtesy_body = re.sub(r"(?<!\w)@?" + re.escape(alias) + r"(?!\w)", "", courtesy_body, flags=re.I)
        courtesy_body = courtesy_body.lstrip(" ,;:—–")
        courtesy = COURTESY.match(courtesy_body) and not asks(courtesy_body)
        return spoken or selected, set(spoken or ([] if courtesy else selected))
    if not spoken:
        # A message that names only waiting teammates ("Thanks, CoS." while CoS waits) is addressed to them,
        # not to whoever else is available: they get their waiting note and nobody answers in their place.
        prose = owner_prose(body)
        named_waiting = []
        for row in db.execute("SELECT p.id,p.label FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert'", (room,)):
            if not db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (room, row['id'])).fetchone():
                continue
            for alias in aliases(row):
                hit = re.search(r"(?<!\w)@?" + re.escape(alias) + r"(?!\w)", prose, re.I)
                if hit and not (hit.group(0) == 'cos' and hit.start() != 0):   # conversational "cos"
                    named_waiting.append(row['id'])
                    break
        if named_waiting:
            return named_waiting, set()
        # An explicit @name for a teammate who isn't in the room is addressed to them, not to whoever is here: they get a
        # routing note saying why, and nobody answers in their place with an action turn.
        absent = absent_addressed(db, room, prose)
        if absent:
            return absent, set(absent)
        available = [row['id'] for row in db.execute(
            "SELECT p.id FROM principals p JOIN members m ON m.actor=p.id WHERE m.room=? AND p.id<>'robert' AND m.role='contributor'", (room,))
            if card(db, row['id']) and hosted(db, row['id']) and accepted_member(db, room, row['id'])
            and not db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (room,row['id'])).fetchone()]
        if len(available) == 1:
            # The sole available teammate is the chat recipient. Preserve the
            # full audience so waiting participants still get explanatory notes.
            return selected or ['everyone'], set(available)
        if len(available) > 1 and not selected and not EVERYONE_SPOKEN.search(prose):
            # FF-09: Automatic picks one responder (see auto_responder). It stays discussion, like the open question it
            # replaces: a keyword pick is not someone being named, so it gets no action turn. Waiting teammates stay in
            # the audience only so their waiting note still shows; the others step back unless named or Everyone is chosen.
            one = thanked(db, room, prose)                   # plain thanks: if anyone answers, the one he thanked
            chosen = one[0] if one and one[0] in available else auto_responder(body, available)
            waiting = [row["actor"] for row in db.execute("SELECT actor FROM meeting_waits WHERE room=?", (room,))]
            return [chosen, *waiting], set()
    # Naming someone, typed or spoken, makes them the audience: the others step back rather than discuss
    # (Robert, Dev 4 Nov: "I would need to say MC do this and you pick it up and CoS steps back").
    if spoken:
        return spoken, set(spoken)
    # Everyone with nobody named is discussion: the group is the audience, not action authorization.
    return selected or ["everyone"], set()


def round_ready(db, turn_id):
    """R3a: may this turn be claimed as far as its round's order goes?"""
    row = db.execute("SELECT * FROM turn_order WHERE turn_id=?", (turn_id,)).fetchone()
    if not row or not row["waits_for"] or row["released_at"]:
        return True
    pred = db.execute("SELECT state,disposition FROM turns WHERE id=?", (row["waits_for"],)).fetchone()
    return bool(pred and (pred["state"] in TERMINAL or (pred["state"] == "uncertain" and pred["disposition"] in RECONCILED)))


def _release(db, successor, reason, moment):
    db.execute("UPDATE turn_order SET released_at=?,release_reason=?,claimable_at=COALESCE(claimable_at,?) "
               "WHERE turn_id=?", (moment, reason, moment, successor))


def round_progress(db, moment):
    """R3a (ROOMS_R3.md §2): Records-owned release, so a lost predecessor never
    strands a round and a released predecessor can never start late."""
    away_before = (datetime.fromisoformat(moment) - timedelta(seconds=ROUND_AWAY_S)).isoformat()
    unreconciled_before = (datetime.fromisoformat(moment) - timedelta(seconds=ROUND_UNRECONCILED_S)).isoformat()
    rows = db.execute("""SELECT o.turn_id,o.waits_for,p.state,p.disposition,p.expires,p.updated,po.claimable_at
        FROM turn_order o JOIN turns p ON p.id=o.waits_for LEFT JOIN turn_order po ON po.turn_id=o.waits_for
        WHERE o.released_at IS NULL AND o.claimable_at IS NULL""").fetchall()
    for r in rows:
        if r["state"] in TERMINAL or (r["state"] == "uncertain" and r["disposition"] in RECONCILED):
            db.execute("UPDATE turn_order SET claimable_at=? WHERE turn_id=?", (moment, r["turn_id"]))
        elif r["state"] == "queued" and r["claimable_at"] and r["claimable_at"] <= away_before:
            # 1. Away: the skipped turn is cancelled; it never takes a slot or starts later.
            set_turn(db, r["waits_for"], state="cancelled", disposition="skipped_away")
            _release(db, r["turn_id"], "skipped_away", moment)
        elif r["state"] in ("claimed", "running") and r["expires"] <= moment:
            # 2. Past its absolute inference deadline: fenced in this same transaction.
            set_turn(db, r["waits_for"], state="cancelled" if r["state"] == "claimed" else "cancel_requested",
                     disposition="round_deadline")
            _release(db, r["turn_id"], "round_deadline", moment)
        elif r["state"] == "recovering" and r["expires"] <= moment:
            # Delivery-only recovery of a saved reply keeps its fresh lease past the
            # inference deadline (v0.3.1): the round goes on, the recovery is not
            # cancelled; pause, stop and revocation still fence it (review A3-01).
            _release(db, r["turn_id"], "round_deadline_recovering", moment)
        elif r["state"] == "uncertain" and r["updated"] <= unreconciled_before:
            # 3. Unreconciled: released; the predecessor stays uncertain (saved-reply delivery only).
            _release(db, r["turn_id"], "unreconciled_predecessor", moment)


class Meetings:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            ensure_schema(db)

    # ── hooks called by Store inside its own write transactions ──────────────
    def on_state(self, db, room, new_state, reason):
        """Pause/resume/close/stop: new generation; fence every unfinished turn."""
        regenerate(db, room)
        db.execute("UPDATE turns SET state='cancelled',disposition=?,updated=? WHERE room=? AND state='queued'",
                   (reason, now(), room))
        db.execute("UPDATE turns SET state='cancel_requested',disposition=?,updated=? WHERE room=? "
                   "AND state IN ('claimed','running')", (reason, now(), room))
        db.execute("UPDATE turns SET state='cancelled',disposition='paused_during_recovery',updated=? "
                   "WHERE room=? AND state='recovering'", (now(), room))

    def on_membership(self, db, room, target, role):
        """Removal or downgrade fences that teammate's unfinished turns (spec §3.3)."""
        if role in {"remove", "observer"}:
            self.fence_principal(db, target, "membership_ended", room)
            if role == "remove":
                db.execute("DELETE FROM member_rsvp WHERE room=? AND actor=?", (room, target))

    def fence_principal(self, db, principal, reason, room=None):
        where, args = ("AND room=?", (room,)) if room else ("", ())
        db.execute(f"UPDATE turns SET state='cancelled',disposition=?,updated=? WHERE addressee=? AND state='queued' {where}",
                   (reason, now(), principal, *args))
        db.execute(f"UPDATE turns SET state='cancel_requested',disposition=?,updated=? WHERE addressee=? "
                   f"AND state IN ('claimed','running','recovering') {where}", (reason, now(), principal, *args))

    def on_revoke(self, db, principal):
        self.fence_principal(db, principal, "credential_invalid")

    def fence_append(self, db, actor, room, payload, credential_scope):
        """The write fence (spec §3.5). Returns the turn being committed, or None
        for an ordinary (human) post. Raises 409 with no row otherwise."""
        origin = payload.get("origin") or {}
        # Rooms R2 (ROOMS_R2.md §3.4): a teammate is fenced by identity, whatever
        # its credential or declared origin; people and cardless agents (the
        # existing CoS connector path) are unchanged (M6).
        # Every teammate holds a card, so identity covers each teammate's
        # membership credential; a cardless "-manual" principal posts as itself.
        agent = "turn_id" in payload or card(db, actor) is not None
        if not agent:
            return None
        turn_id, claim_id = payload.get("turn_id"), payload.get("claim_id")
        if not isinstance(turn_id, str) or not isinstance(claim_id, str):
            raise Problem("An agent reply must name its claimed turn", 409)
        sweep(db)
        row = db.execute("SELECT * FROM turns WHERE id=? AND room=?", (turn_id, room)).fetchone()
        from domains.records.approved_agents import turn_allowed
        if row and not turn_allowed(db,row): raise Problem("Approval changed; reply not added",409)
        expected = payload.get("expected_context")
        if (not row or row["addressee"] != actor or row["claim_id"] != claim_id
                or row["state"] not in ("running", "recovering") or not row["lease_until"] or row["lease_until"] <= now()
                # R3a: ordinary delivery ends at the absolute deadline; delivery-only
                # recovery of a saved reply keeps its own fresh lease (ROOMS_R3.md §2).
                or (row["state"] == "running" and row["expires"] <= now())
                or row["generation"] != generation(db, room)
                or not db.execute("SELECT 1 FROM hosted_teammates WHERE installation_id=? AND principal=?",
                                  (row["claimed_by"], actor)).fetchone()
                or not isinstance(expected, dict) or set(expected) != {"generation", "trigger_seq"}
                or expected["generation"] != row["generation"] or expected["trigger_seq"] != row["trigger_seq"]):
            raise Problem("The meeting moved on before this reply arrived; it was not added (stale_turn)", 409)
        if payload.get("kind", "message") != "message":
            raise Problem("A teammate turn posts a message", 409)
        if not HEX32.fullmatch(str(origin.get("execution_id", ""))):
            raise Problem("A teammate reply carries its 32-hex caller correlation as origin.execution_id", 409)
        return dict(row)

    def commit(self, db, turn, event, key, payload):
        """Inside append's transaction: the only commit of a turn."""
        origin = payload.get("origin") or {}
        usage = payload.get("usage_evidence") or {}
        execution = {"turn_id": turn["id"], "claim_id": turn["claim_id"], "attempt": turn["attempt"],
                     "coordinating_installation": turn["claimed_by"],
                     "caller_correlation": origin.get("execution_id"), "upstream_execution_id": None,
                     "usage_evidence_status": "reported" if usage.get("status") == "reported" else "none"}
        for name in ("prompt_tokens", "completion_tokens"):
            if type(usage.get(name)) is int and usage[name] >= 0 and execution["usage_evidence_status"] == "reported":
                execution[name] = usage[name]
        result = {"event_id": event["id"], "event_seq": event["seq"], "operation_key": key, "execution": execution,
                  "model": None}
        set_turn(db, turn["id"], state="committed", result=canonical(result), disposition="answered")
        clear_presence(db, turn["room"], turn["addressee"], "answering")
        record = card(db, turn["addressee"])
        if record and not record["proven_at"]:
            meeting = db.execute("SELECT kind FROM meetings WHERE room=?", (turn["room"],)).fetchone()
            if meeting and meeting["kind"] == "proof":
                db.execute("UPDATE teammates SET proven_at=?,updated=? WHERE principal=?",
                           (now(), now(), turn["addressee"]))
        archive_finished_proofs(db)    # #548: the proof room tidies itself away once answered
        # A meeting is talk only: a card a host of an earlier release sends with its reply is not posted. The outcome of
        # an answer queued before that rule is checked here, in the commit's transaction; a bad one refuses the reply.
        from domains.records import room_approval
        try:
            if payload.get("room_decision") is not None:
                room_approval.decide(db, turn, payload["room_decision"])
        except ValueError as exc:
            raise Problem(f"The reply's approval record was refused ({exc}); it was not added", 409)

    def on_human_message(self, db, room, event, target=None):
        """Schedule from Robert's message (spec §3.6). Deterministic; no model."""
        meeting = db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()
        if not meeting:
            return
        meeting = dict(meeting)
        # "yes P-XXXX" and "no P-XXXX" answer nothing in a meeting: a note says where to. Anything else routes as usual.
        from domains.records import room_approval
        if room_approval.route(db, room, event, meeting):
            return
        addressees, notes = self.route(db, room, event["body"], target, meeting)
        # Unaddressed room discussion must not duplicate an external action in
        # two tool-enabled agents. Both may discuss; only a named/selected
        # recipient gets an execution-capable owner turn.
        _, action_names = routing_names(db, room, event["body"], target, meeting)
        action_names = {self.resolve(db, room, name) for name in action_names}
        for principal, display, disposition in notes:
            db.execute("INSERT OR IGNORE INTO routing_notes VALUES(?,?,?,?,?,?)",
                       (room, event["seq"], principal, display, disposition, now()))
        # A new human message supersedes the unclaimed discussion turns of an earlier round (R3a). A request made to one
        # teammate directly is superseded only by a newer message to that same teammate (queue_turn below), so asking
        # both partners in quick succession gets both answers (owner decision, 24 December 2026).
        db.execute("""UPDATE turns SET state='superseded',disposition='newer_message',updated=? WHERE room=? AND
            state='queued' AND id IN (SELECT turn_id FROM turn_order)
            AND id IN (SELECT turn_id FROM discussion_turns)""", (now(), room))
        for principal in addressees:
            turn = self.queue_turn(db, room, principal, event["seq"], 1)
            # Each addressed participant may answer as soon as its connector is
            # ready. Nobody is permanently first or held behind an absent peer.
            db.execute("INSERT INTO turn_order VALUES(?,?,?,?,?,NULL,NULL)",
                       (turn, event["id"], 0, None, now()))
            if meeting["kind"] != "proof" and principal not in action_names:
                db.execute("INSERT INTO discussion_turns VALUES(?,?)", (turn, event["id"]))
        db.execute("UPDATE meetings SET cursor=MAX(cursor,?),updated=? WHERE room=?", (event["seq"], now(), room))

    def on_platform_invite(self, db, room, event, invitees):
        """B0-2/F1: a platform message asks named members for their view. Discussion only: it never creates an action
        turn, never supersedes queued turns, and is not an owner message for any later check. Eligibility is the same
        as owner routing (accepted, or invited and proven: the turn waits for acceptance); each skipped invitee gets a
        routing note so status can say why. Names are de-duplicated after resolution, so two aliases make one turn."""
        meeting = db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()
        if not meeting or dict(meeting)["kind"] == "proof":
            return
        seen = set()
        for name in invitees:
            principal = self.resolve(db, room, name)
            key = principal or str(name).strip().lower()
            if key in seen or principal == "robert":
                continue
            seen.add(key)
            refused = self.ineligible(db, room, principal)
            if not refused and db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (room, principal)).fetchone():
                refused = "waiting_by_request"            # he asked this teammate to wait; an invite does not resume it
            if refused:
                db.execute("INSERT OR IGNORE INTO routing_notes VALUES(?,?,?,?,?,?)",
                           (room, event["seq"], key, label_of(db, principal) if principal else str(name), refused, now()))
                continue
            turn = self.queue_turn(db, room, principal, event["seq"], 1, supersede=False)
            db.execute("INSERT INTO turn_order VALUES(?,?,?,?,?,NULL,NULL)", (turn, event["id"], 0, None, now()))
            db.execute("INSERT INTO discussion_turns VALUES(?,?)", (turn, event["id"]))
        db.execute("UPDATE meetings SET cursor=MAX(cursor,?),updated=? WHERE room=?", (event["seq"], now(), room))

    def handoff(self, db, turn, event, recipient):
        """One follow-up per recipient, at most two per owner round, atomically.

        This cannot invite a participant, authorize work, restart an uncertain
        attempt, or outlive a newer owner message. Delivery retries replay the
        whole append receipt, so never enqueue a second response.
        """
        if os.environ.get("RECORDS_DISCUSSION_HANDOFFS") != "1":
            return
        if not recipient and "?" in event["body"]:
            names = addressed_names(db, turn["room"], event["body"])
            recipient = names[0] if len(names) == 1 else None
        if not isinstance(recipient, str) or event["kind"] != "message":
            return
        order = db.execute("SELECT * FROM turn_order WHERE turn_id=?", (turn["id"],)).fetchone()
        if not order or order["position"] != 0:
            return
        if db.execute("SELECT 1 FROM events WHERE room=? AND seq>? AND actor='robert' AND kind='message' AND origin IS NULL",
                      (turn["room"], turn["trigger_seq"])).fetchone():
            return
        principal = self.resolve(db, turn["room"], recipient)
        if not principal or principal == turn["addressee"] or not accepted_member(db, turn["room"], principal):
            return
        if db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (turn["room"], principal)).fetchone():
            return
        if db.execute("SELECT 1 FROM routing_notes WHERE room=? AND trigger_seq=? AND addressee=? AND disposition='wait_needs_choice'",
                      (turn["room"], turn["trigger_seq"], principal)).fetchone():
            return
        if db.execute("SELECT 1 FROM round_peer_replies WHERE round_id=? AND recipient=?",
                      (order["round_id"], principal)).fetchone():
            return
        if db.execute("SELECT count(*) FROM round_peer_replies WHERE round_id=?",
                      (order["round_id"],)).fetchone()[0] >= 2:
            return
        # A peer may ask any accepted teammate a discussion-only question.
        # The reply cannot execute the original owner's action.
        prior = db.execute("SELECT t.* FROM turns t JOIN turn_order o ON o.turn_id=t.id WHERE o.round_id=? AND t.addressee=? ORDER BY t.attempt DESC LIMIT 1",
                           (order["round_id"], principal)).fetchone()
        if prior and prior["state"] not in ("queued", "claimed", "running", "committed"):
            return
        # A discussion never replaces the recipient's initial owner request.
        # It has a distinct turn and a dependency even if the initial turn has
        # not been claimed yet. queue_turn must not supersede that original.
        dependency = prior or turn
        response = self.queue_turn(db, turn["room"], principal, turn["trigger_seq"], prior["attempt"] + 1 if prior else 1, supersede=False)
        db.execute("INSERT INTO turn_order VALUES(?,?,?,?,?,NULL,NULL)",
                   (response, order["round_id"], 1, dependency["id"], now() if not prior or prior["state"] == "committed" else None))
        handoff = (order["round_id"], turn["id"], event["id"], principal, response, now())
        db.execute("INSERT INTO round_peer_replies VALUES(?,?,?,?,?,?)", handoff)
        db.execute("INSERT OR IGNORE INTO round_handoffs VALUES(?,?,?,?,?,?)", handoff)
        db.execute("INSERT INTO discussion_turns VALUES(?,?)", (response, event["id"]))

    def route(self, db, room, body, target, meeting):
        names, _ = routing_names(db, room, body, target, meeting)
        waits = waiting_names(db, room, body)
        ambiguous_waits = set(waiting_names(db, room, body, ambiguous=True)) - set(waits)
        for actor in waits:
            for pending in db.execute("SELECT id,state FROM turns WHERE room=? AND addressee=? AND state IN ('queued','claimed','running','recovering')", (room, actor)).fetchall():
                set_turn(db, pending['id'], state='cancelled' if pending['state'] == 'queued' else 'cancel_requested', disposition='paused_by_owner')
            db.execute("INSERT INTO meeting_waits VALUES(?,?,?) ON CONFLICT(room,actor) DO UPDATE SET updated=excluded.updated", (room, actor, now()))
        # A fresh direct request resumes a waiting teammate. A broadcast does not.
        _, explicit = routing_names(db, room, body, target, meeting)
        for raw in explicit:
            actor = self.resolve(db, room, raw)
            if actor not in waits and actor not in ambiguous_waits:
                db.execute("DELETE FROM meeting_waits WHERE room=? AND actor=?", (room, actor))
        expanded = []
        for raw in names:
            if raw.lower() in EVERYONE:
                # R3a: every accepted teammate with a card and a connector, in strip order.
                expanded.extend(r["id"] for r in db.execute("""SELECT p.id FROM members m JOIN principals p ON p.id=m.actor
                    WHERE m.room=? AND p.id<>'robert' ORDER BY p.created""", (room,))
                    if card(db, r["id"]) and hosted(db, r["id"]) and rsvp_of(db, room, r["id"])["rsvp"] == "accepted")
            else:
                expanded.append(raw)
        names = expanded
        addressees, notes, seen = [], [], set()
        for raw in names:
            principal = self.resolve(db, room, raw)
            key = principal or raw.lower()
            if key in seen:
                continue
            seen.add(key)
            if principal == "robert":
                continue
            if principal in ambiguous_waits:
                notes.append((principal, label_of(db, principal), "wait_needs_choice"))
                continue
            if principal and db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (room, principal)).fetchone():
                notes.append((principal, label_of(db, principal), "waiting_by_request"))
                continue
            refused = self.ineligible(db, room, principal)
            if refused:
                notes.append((key, label_of(db, principal) if principal else raw, refused))
            else:
                addressees.append(principal)    # accepted, or proven and about to accept: the turn waits
        return addressees, notes

    @staticmethod
    def ineligible(db, room, principal):
        """Why a resolved principal cannot get a turn here, or None. Shared by owner routing and platform invites."""
        if not principal or not card(db, principal) or not hosted(db, principal):
            return "no_connector"
        member = db.execute("SELECT role FROM members WHERE room=? AND actor=?", (room, principal)).fetchone()
        rsvp = rsvp_of(db, room, principal)
        if not member:
            return "not_invited"
        if member["role"] != "contributor" or rsvp["rsvp"] == "declined":
            return "not_joined"
        if rsvp["rsvp"] == "invited" and not proven_or_proof(db, room, principal):
            return "not_proven"
        return None

    @staticmethod
    def resolve(db, room, raw):
        value = raw.strip().lower()
        for row in db.execute("SELECT id,label FROM principals").fetchall():
            labels = {alias.lower() for alias in aliases(row)}
            if value in labels or value == row["label"].split()[0].lower():
                return row["id"]
        return None

    def queue_turn(self, db, room, principal, trigger_seq, attempt, ttl=TURN_TTL_S, *, supersede=True):
        """With supersede (owner messages), at most one queued turn per (room, addressee): a newer one supersedes it.
        Platform invites pass supersede=False, so a discussion turn can sit beside a queued owner turn; the claim
        loop still runs one at a time per addressee."""
        if supersede:
            db.execute("UPDATE turns SET state='superseded',disposition='newer_message',updated=? "
                       "WHERE room=? AND addressee=? AND state='queued'", (now(), room, principal))
        turn = str(uuid4())
        db.execute("""INSERT INTO turns(id,room,generation,addressee,trigger_seq,attempt,state,created,expires,updated)
            VALUES(?,?,?,?,?,?,'queued',?,?,?)""", (turn, room, generation(db, room), principal, trigger_seq,
                                                     attempt, now(), stamp(ttl), now()))
        from domains.records.approved_agents import approval
        granted=approval(db,principal)
        if granted:
            db.execute('UPDATE turns SET approval_generation=? WHERE id=?',(granted['generation'],turn))
            if granted['state']!='active':
                set_turn(db,turn,state='cancelled',disposition='not_approved')
        return turn

    # ── owner routes ─────────────────────────────────────────────────────────
    def ensure_meeting(self, db, room, kind="meeting", facilitator=None, max_turns=DEFAULT_MAX_TURNS,
                       window_s=DEFAULT_WINDOW_S):
        if db.execute("SELECT 1 FROM meetings WHERE room=?", (room,)).fetchone():
            if facilitator:
                # MC is the default facilitator (owner decision, ROOMS_R1.md §0): inviting
                # MC takes the role whatever the invitation order; otherwise the first
                # teammate invited keeps it.
                db.execute("""UPDATE meetings SET facilitator=CASE WHEN ?=? THEN ? ELSE COALESCE(facilitator,?) END,
                    updated=? WHERE room=? AND kind='meeting'""",
                           (facilitator, DEFAULT_FACILITATOR, facilitator, facilitator, now(), room))
            return
        session = db.execute("SELECT title,purpose FROM rooms WHERE id=?", (room,)).fetchone()
        cursor = db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE room=?", (room,)).fetchone()[0]
        brief = canonical({"title": session["title"], "purpose": session["purpose"]})
        db.execute("INSERT INTO meetings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (room, kind, brief, facilitator, None, cursor, max_turns, max_turns, window_s, stamp(window_s),
                    now(), now()))

    def invite(self, actor, key, room, payload):
        """Owner-only; the only creator of teammate-card membership (M6)."""
        self.store.owner(actor)
        target = string(payload.get("actor"), "Teammate", 60)
        role = payload.get("role", "contributor")
        if role not in {"contributor", "observer"}:
            raise Problem("Invalid teammate role")

        def action(db):
            from domains.records.approved_agents import allowed
            if not allowed(db,target): raise Problem('Agent is not approved',403)
            current = self.store.access(db, actor, room, True)
            if current["state"] == "closed":
                raise Problem("Closed sessions take no new participants; continue the conversation instead", 409)
            record = card(db, target)
            if not record:
                raise Problem("Only a teammate with a card can be invited here", 404)
            existing_member = db.execute("SELECT 1 FROM members WHERE room=? AND actor=?", (room, target)).fetchone()
            if not existing_member and not route_here(db, target):
                # FF-05: an invite nobody can answer only times out ("Invite timed out") two minutes later.
                raise Problem(f"{label_of(db, target)} is not available here: no connector reaches it on this host", 409)
            db.execute("INSERT INTO members VALUES(?,?,?) ON CONFLICT(room,actor) DO UPDATE SET role=excluded.role",
                       (room, target, role))
            self.ensure_meeting(db, room, facilitator=target)
            existing = db.execute("SELECT rsvp FROM member_rsvp WHERE room=? AND actor=?", (room, target)).fetchone()
            if not existing or existing["rsvp"] != "accepted":
                state, reason = "invited", None
                if not proven_or_proof(db, room, target):
                    reason = "not_proven"
                elif record["auto_accept"] and fresh(db, "*", target, "reachable"):
                    state = "accepted"
                db.execute("""INSERT INTO member_rsvp VALUES(?,?,?,?,?) ON CONFLICT(room,actor) DO UPDATE SET
                    rsvp=excluded.rsvp,rsvp_at=excluded.rsvp_at,rsvp_reason=excluded.rsvp_reason""",
                           (room, target, state, now(), reason))    # rsvp_at = when invited, or when accepted
            event = self.store._event(db, room, actor, "membership", f"{target}: invited as {role}", target)
            return {"event": event, "rsvp": rsvp_of(db, room, target)}
        return self.store.mutate(actor, key, {"op": "invite", "room": room, "payload": payload}, action, room)

    def rsvp(self, actor, key, room, payload):
        state = payload.get("state")
        if state not in {"accepted", "declined"}:
            raise Problem("Answer accepted or declined")
        target = actor
        if actor == "robert":
            target = string(payload.get("actor"), "Teammate", 60)
            if state != "declined":
                raise Problem("The owner can only decline on a teammate's behalf", 403)

        def action(db):
            self.store.access(db, actor, room)
            row = db.execute("SELECT rsvp FROM member_rsvp WHERE room=? AND actor=?", (room, target)).fetchone()
            if not row:
                raise Problem("No invitation to answer", 404)
            if row["rsvp"] == state:
                return rsvp_of(db, room, target)
            if row["rsvp"] != "invited":
                raise Problem("This invitation was already answered", 409)
            if state == "accepted" and not proven_or_proof(db, room, target):
                db.execute("UPDATE member_rsvp SET rsvp_reason='not_proven' WHERE room=? AND actor=?", (room, target))
                raise Problem("This teammate is not yet proven; Prove first", 409)
            db.execute("UPDATE member_rsvp SET rsvp=?,rsvp_at=?,rsvp_reason=? WHERE room=? AND actor=?",
                       (state, now(), None if state == "accepted" else "owner_declined", room, target))
            self.store._event(db, room, actor, "membership", f"{target}: {state}", target)
            return rsvp_of(db, room, target)
        return self.store.mutate(actor, key, {"op": "rsvp", "room": room, "payload": payload}, action, room, write=False)

    def presence_here(self, actor, room, payload):
        if payload.get("kind") != "here":
            raise Problem("Only 'here' is reported by a browser")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store.access(db, actor, room)
            kind = db.execute("SELECT kind FROM principals WHERE id=?", (actor,)).fetchone()
            if not kind or kind["kind"] != "human":
                raise Problem("Only a person reports 'here'", 403)
            set_presence(db, room, actor, "here", HERE_TTL_S, "browser")
        return {"kind": "here", "expires_in_s": HERE_TTL_S}

    def status(self, actor, room):
        """Owner (or a reading member) view: participants, turns, routing notes."""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            current = self.store.access(db, actor, room)
            meeting = db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()
            members = db.execute("""SELECT p.id,p.label,p.kind,m.role FROM members m JOIN principals p ON p.id=m.actor
                WHERE m.room=? ORDER BY p.created""", (room,)).fetchall()
            participants = []
            for m in members:
                record = card(db, m["id"])
                if m["kind"] != "human" and not record:
                    continue    # the strip lists teammate cards and people only (S4)
                rsvp = rsvp_of(db, room, m["id"])
                # #548: an unproven teammate's worker never answers its invite, so the invite waits on Robert's
                # Prove first, not on a two-minute timeout. Derived at read time, like no_response.
                needs_proof = bool(record and rsvp["rsvp"] == "invited" and not proven_or_proof(db, room, m["id"]))
                if (rsvp["rsvp"] == "invited" and record and rsvp["rsvp_at"] and not needs_proof
                        and rsvp["rsvp_at"] <= stamp(-record["rsvp_timeout_s"])):
                    rsvp = {**rsvp, "rsvp": "no_response"}    # derived at read time, never stored
                participants.append({"id": m["id"], "label": m["label"], "kind": m["kind"], "role": m["role"],
                                     **rsvp, "reach": self.reach(db, room, m["id"], m["kind"], record),
                                     "proven_at": record["proven_at"] if record else None,
                                     "available_here": route_here(db, m["id"]) if record else None,
                                     "needs_proof": needs_proof,
                                     "teammate": bool(record), "waiting": bool(db.execute(
                                         "SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (room, m["id"])).fetchone())})
            turns = [self.public_turn(db, dict(r)) for r in db.execute(
                """SELECT * FROM turns WHERE room=? AND (state IN ('uncertain','queued','claimed','running','recovering','cancel_requested') OR id IN
                   (SELECT id FROM turns WHERE room=? ORDER BY created DESC LIMIT 20))
                   ORDER BY created DESC""", (room, room)).fetchall()]
            notes = [dict(r) for r in db.execute(
                "SELECT * FROM routing_notes WHERE room=? ORDER BY trigger_seq DESC LIMIT 20", (room,)).fetchall()]
            return {"room": room, "state": current["state"], "generation": generation(db, room),
                    "meeting": self.public_meeting(dict(meeting)) if meeting else None,
                    "participants": participants, "turns": turns, "routing_notes": notes}

    @staticmethod
    def public_meeting(m):
        return {k: m[k] for k in ("kind", "facilitator", "remaining", "max_turns", "window_expires", "cursor")}

    def public_turn(self, db, t):
        result = json.loads(t["result"]) if t["result"] else None
        out = {k: t[k] for k in ("id", "addressee", "trigger_seq", "attempt", "state", "created", "expires",
                                 "disposition", "stop_ack")}
        out["event_id"] = result["event_id"] if result else None
        order = db.execute("SELECT round_id,position,release_reason FROM turn_order WHERE turn_id=?", (t["id"],)).fetchone()
        out["round"] = ({"round_id": order["round_id"], "position": order["position"]} if order else None)
        out["late_in_round"] = False
        if order and result:
            successor = db.execute("SELECT released_at FROM turn_order WHERE waits_for=?", (t["id"],)).fetchone()
            out["late_in_round"] = bool(successor and successor["released_at"] and t["updated"] > successor["released_at"])
        out["answered_earlier"] = False
        if result:
            later = db.execute("""SELECT 1 FROM events WHERE room=? AND actor='robert' AND kind='message'
                AND origin IS NULL AND seq>? AND seq<?""", (t["room"], t["trigger_seq"], result["event_seq"])).fetchone()
            out["answered_earlier"] = bool(later)
        return out

    def reach(self, db, room, principal, kind, record):
        if kind == "human":
            return {"state": "here" if fresh(db, room, principal, "here") else "away", "reason": None}
        if fresh(db, room, principal, "answering"):
            return {"state": "answering", "reason": None}
        if fresh(db, "*", principal, "reachable"):
            held = db.execute("SELECT source FROM presence WHERE scope='*' AND actor=? AND kind='held' AND expires_at>?",
                              (principal, now())).fetchone()
            # Connected and holding for the owner (a paused MC, #699). "held" is present only then.
            return {"state": "reachable", "reason": None, **({"held": held["source"]} if held else {})}
        status = db.execute("SELECT unready FROM teammate_status WHERE principal=?", (principal,)).fetchone()
        if status and status["unready"]:
            return {"state": "away", "reason": UNREADY_TEXT.get(status["unready"], status["unready"].replace("_", " "))}
        if not record or not hosted(db, principal):
            return {"state": "away", "reason": "no connector in Rooms yet"}
        if not record["proven_at"]:
            return {"state": "away", "reason": "not yet proven — Prove first"}
        failed = db.execute(f"""SELECT disposition FROM turns WHERE addressee=? AND state IN ('failed','uncertain')
            AND NOT (state='failed' AND disposition IN ({_HELD_SQL}))
            ORDER BY updated DESC LIMIT 1""", (principal,)).fetchone()
        last_commit = db.execute("SELECT MAX(updated) FROM turns WHERE addressee=? AND state='committed'",
                                 (principal,)).fetchone()[0]
        if failed and record["last_failure_at"] and (not last_commit or record["last_failure_at"] > last_commit):
            busy = failed["disposition"] == "relay_busy"
            return {"state": "away", "reason": ("last reply failed (relay busy) — Retry or Prove again" if busy
                                                else "last reply failed — Retry or Prove again")}
        return {"state": "away", "reason": "its worker has not checked in recently"}

    def participation(self, actor, key, room, payload):
        """Owner-only, durable speaking eligibility; resume never dispatches work."""
        self.store.owner(actor)
        if set(payload) != {"actor", "waiting"} or type(payload["waiting"]) is not bool or not isinstance(payload["actor"], str):
            raise Problem("Choose a teammate and whether they should wait")

        def action(db):
            current = self.store.access(db, actor, room, True)
            if current["state"] != "active":
                raise Problem("Resume the meeting before changing participation", 409)
            sweep(db)
            person = payload["actor"]
            if not card(db, person) or not accepted_member(db, room, person):
                raise Problem("Accepted teammate not found in this meeting", 404)
            if payload["waiting"]:
                for pending in db.execute("SELECT id,state FROM turns WHERE room=? AND addressee=? AND state IN ('queued','claimed','running','recovering')", (room, person)).fetchall():
                    set_turn(db, pending['id'], state='cancelled' if pending['state'] == 'queued' else 'cancel_requested', disposition='paused_by_owner')
                db.execute("INSERT INTO meeting_waits VALUES(?,?,?) ON CONFLICT(room,actor) DO UPDATE SET updated=excluded.updated", (room, person, now()))
            else:
                db.execute("DELETE FROM meeting_waits WHERE room=? AND actor=?", (room, person))
            return {"actor": person, "waiting": payload["waiting"]}
        return self.store.mutate(actor, key, {"op": "participation", "room": room, **payload}, action, room)

    def owner_cancel(self, actor, key, room, turn_id):
        self.store.owner(actor)

        def action(db):
            self.store.access(db, actor, room)
            sweep(db)
            t = turn_row(db, turn_id)
            if t["room"] != room:
                raise Problem("Turn not found", 404)
            if t["state"] == "queued":
                set_turn(db, turn_id, state="cancelled", disposition="continued_without")
            elif t["state"] in ("claimed", "running", "recovering"):
                set_turn(db, turn_id, state="cancel_requested", disposition="continued_without")
            return self.public_turn(db, turn_row(db, turn_id))
        return self.store.mutate(actor, key, {"op": "turn_cancel", "room": room, "turn": turn_id}, action, room)

    def owner_retry(self, actor, key, room, turn_id, payload):
        self.store.owner(actor)
        if payload.get("confirm") is not True:
            raise Problem("Confirm the new attempt: it may use a second turn")

        def action(db):
            current = self.store.access(db, actor, room, True)
            sweep(db)
            t = turn_row(db, turn_id)
            if t["room"] != room:
                raise Problem("Turn not found", 404)
            if db.execute("SELECT 1 FROM discussion_turns WHERE turn_id=?", (turn_id,)).fetchone():
                raise Problem("Send a new message to continue this discussion; its original action cannot be retried", 409)
            if t["state"] not in ("failed", "cancelled", "expired", "uncertain"):
                raise Problem("Only a failed, cancelled, expired or unresolved turn can be tried again", 409)
            if t["state"] == "uncertain" and t["disposition"] not in RECONCILED:
                # Review F3: a saved reply may still be delivered; reconcile first.
                raise Problem("Still checking whether the reply was saved; try again in a moment", 409)
            if current["state"] != "active":
                raise Problem("The meeting is not active", 409)
            if t["state"] == "uncertain":
                set_turn(db, turn_id, state="abandoned", disposition="replaced_by_new_attempt")
            top = db.execute("SELECT MAX(attempt) FROM turns WHERE room=? AND addressee=? AND trigger_seq=?",
                             (room, t["addressee"], t["trigger_seq"])).fetchone()[0]
            new = self.queue_turn(db, room, t["addressee"], t["trigger_seq"], top + 1)
            return self.public_turn(db, turn_row(db, new))
        return self.store.mutate(actor, key, {"op": "turn_retry", "room": room, "turn": turn_id}, action, room)

    def renew(self, actor, key, room):
        """Owner-only: a new window and a full budget for this meeting."""
        self.store.owner(actor)

        def action(db):
            current = self.store.access(db, actor, room, True)
            meeting = db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()
            if not meeting or meeting["kind"] != "meeting":
                raise Problem("This room has no teammate meeting to renew", 409)
            if current["state"] == "closed":
                raise Problem("A closed meeting is continued, not renewed", 409)
            db.execute("UPDATE meetings SET remaining=max_turns,window_expires=?,updated=? WHERE room=?",
                       (stamp(meeting["window_s"]), now(), room))
            return self.public_meeting(dict(db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()))
        return self.store.mutate(actor, key, {"op": "renew", "room": room}, action, room)

    def stop(self, actor, key, room):
        """Stop all replies: pause the session and fence every unfinished turn."""
        self.store.owner(actor)

        def action(db):
            current = self.store.access(db, actor, room, True)
            if current["state"] != "active":
                raise Problem("Only an active meeting can be stopped", 409)
            db.execute("UPDATE rooms SET state='paused',version=version+1 WHERE id=?", (room,))
            self.on_state(db, room, "paused", "stopped_by_owner")
            event = self.store._event(db, room, actor, "state_change", "active → paused. Stop requested for all replies.")
            return {"state": "paused", "version": current["version"] + 1, "event": event}
        return self.store.mutate(actor, key, {"op": "stop", "room": room}, action, room)

    def continue_conversation(self, actor, key, room):
        """A closed session continues as a new session under the same room."""
        self.store.owner(actor)

        def action(db):
            current = self.store.access(db, actor, room)
            if current["state"] != "closed":
                raise Problem("Only a closed conversation is continued; this one is still open", 409)
            closing = db.execute("""SELECT id FROM events WHERE room=? AND kind='state_change'
                ORDER BY seq DESC LIMIT 1""", (room,)).fetchone()
            session_id, timestamp = str(uuid4()), now()
            title = current["title"] if current["title"].endswith("(continued)") else current["title"] + " (continued)"
            db.execute("INSERT INTO rooms VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (session_id, title[:160], current["purpose"], current["mode"], "active", 1, "robert",
                        timestamp, timestamp, current["parent_room_id"]))
            generation(db, session_id)                 # at creation: an unused room must not hold up a release (30 Dec)
            db.execute("INSERT INTO members VALUES(?,?,?)", (session_id, actor, "contributor"))
            self.store._event(db, session_id, actor, "session_opened",
                              f"Recorded working session opened, continuing session {room}"
                              + (f" from checkpoint {closing['id']}" if closing else "") + ". " + current["purpose"])
            generation(db, session_id)
            old = db.execute("SELECT * FROM meetings WHERE room=?", (room,)).fetchone()
            if old and old["kind"] == "meeting":
                self.ensure_meeting(db, session_id, facilitator=old["facilitator"])
                for m in db.execute("""SELECT m.actor,m.role FROM members m JOIN teammates t ON t.principal=m.actor
                        WHERE m.room=?""", (room,)).fetchall():
                    db.execute("INSERT INTO members VALUES(?,?,?)", (session_id, m["actor"], m["role"]))
                    state = "invited"
                    reason = None if proven_or_proof(db, session_id, m["actor"]) else "not_proven"
                    db.execute("INSERT INTO member_rsvp VALUES(?,?,?,?,?)", (session_id, m["actor"], state, now(), reason))
                    self.store._event(db, session_id, actor, "membership", f"{m['actor']}: invited as {m['role']}",
                                      m["actor"])
            db.execute("UPDATE persistent_rooms SET updated=? WHERE id=?", (timestamp, current["parent_room_id"]))
            return {"session_id": session_id, "continues": room, "checkpoint_ref": closing["id"] if closing else None}
        return self.store.mutate(actor, key, {"op": "continue", "room": room}, action, room)

    def teammates(self, actor):
        self.store.owner(actor)
        with self.store.connect() as db:
            out = []
            for row in db.execute("SELECT t.*,p.label FROM teammates t JOIN principals p ON p.id=t.principal "
                                  "ORDER BY t.created").fetchall():
                record = dict(row)
                record["connected"] = hosted(db, record["principal"])
                record["reachable"] = fresh(db, "*", record["principal"], "reachable")
                record["available_here"] = route_here(db, record["principal"])
                record["auto_accept"] = bool(record["auto_accept"])
                status = db.execute("SELECT unready FROM teammate_status WHERE principal=?", (record["principal"],)).fetchone()
                record["proof_needed_here"] = status["unready"] if status and status["unready"] in PROOF_AGAIN else None
                out.append(record)
            return out

    def put_teammate(self, actor, principal, payload):
        self.store.owner(actor)
        allowed = {"host", "connector", "tools_profile", "max_turn_s", "max_turns_per_meeting", "max_concurrency",
                   "billing_route", "auto_accept", "rsvp_timeout_s"}
        if set(payload) - allowed:
            raise Problem("Unknown teammate card fields")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            kind = db.execute("SELECT kind FROM principals WHERE id=?", (principal,)).fetchone()
            if not kind or kind["kind"] != "agent":
                raise Problem("A teammate card belongs to an agent participant", 404)
            current = card(db, principal) or {"host": "staging", "connector": "rooms-worker",
                "tools_profile": "mc-session-status-only", "max_turn_s": 120, "max_turns_per_meeting": DEFAULT_MAX_TURNS,
                "max_concurrency": 1, "billing_route": "mc capped gateway key (staging)", "auto_accept": 1,
                "rsvp_timeout_s": 120, "proven_at": None, "last_failure_at": None, "created": now()}
            for name, value in payload.items():
                if name in {"max_turn_s", "max_turns_per_meeting", "max_concurrency", "rsvp_timeout_s"}:
                    if type(value) is not int or not 1 <= value <= 3600:
                        raise Problem(f"{name} must be a whole number from 1 to 3600")
                elif name == "auto_accept":
                    value = int(bool(value))
                else:
                    value = string(value, name, 200)
                current[name] = value
            db.execute("""INSERT INTO teammates VALUES(:principal,:host,:connector,:tools_profile,:max_turn_s,
                :max_turns_per_meeting,:max_concurrency,:billing_route,:auto_accept,:rsvp_timeout_s,:proven_at,
                :last_failure_at,:created,:updated) ON CONFLICT(principal) DO UPDATE SET host=excluded.host,
                connector=excluded.connector,tools_profile=excluded.tools_profile,max_turn_s=excluded.max_turn_s,
                max_turns_per_meeting=excluded.max_turns_per_meeting,max_concurrency=excluded.max_concurrency,
                billing_route=excluded.billing_route,auto_accept=excluded.auto_accept,
                rsvp_timeout_s=excluded.rsvp_timeout_s,updated=excluded.updated""",
                       {**current, "principal": principal, "updated": now()})
            return card(db, principal)

    def prove(self, actor, key, principal, payload):
        """Owner-only, idempotent: one owner-approved proof turn (spec §3.9, M1)."""
        self.store.owner(actor)
        if payload.get("confirm") is not True:
            raise Problem("Confirm the proof: it uses one paid turn")

        def action(db):
            record = card(db, principal)
            if not record:
                raise Problem("No teammate card for that participant", 404)
            if not hosted(db, principal):
                raise Problem("No connector hosts this teammate yet", 409)
            label = label_of(db, principal)
            room, timestamp = str(uuid4()), now()
            title = f"Proof: {label} {timestamp[:10]}"
            purpose = f"One owner-approved proof turn for {label}: a single question, a single reply."
            db.execute("INSERT INTO persistent_rooms VALUES(?,?,?,?,?)", (room, title, purpose, timestamp, timestamp))
            db.execute("INSERT INTO rooms VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (room, title, purpose, "meeting", "active", 1, "robert", timestamp, timestamp, room))
            generation(db, room)
            db.execute("INSERT INTO members VALUES(?,?,?)", (room, actor, "contributor"))
            self.store._event(db, room, actor, "session_opened", "Recorded working session opened. " + purpose)
            generation(db, room)
            self.ensure_meeting(db, room, kind="proof", facilitator=principal, max_turns=1, window_s=PROOF_WINDOW_S)
            db.execute("INSERT INTO members VALUES(?,?,?)", (room, principal, "contributor"))
            db.execute("INSERT INTO member_rsvp VALUES(?,?,?,?,?)", (room, principal, "invited", now(), None))
            self.store._event(db, room, actor, "membership", f"{principal}: invited as contributor (proof)", principal)
            event = self.store._event(db, room, actor, "message", PROOF_QUESTION)
            self.on_human_message(db, room, event)
            return {"proof_room": room, "principal": principal, "state": "queued"}
        return self.store.mutate(actor, key, {"op": "prove", "principal": principal}, action)

    def proof_status(self, actor, principal):
        self.store.owner(actor)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            record = card(db, principal)
            if not record:
                raise Problem("No teammate card for that participant", 404)
            row = db.execute("""SELECT m.room FROM meetings m WHERE m.kind='proof' AND m.facilitator=?
                ORDER BY m.created DESC LIMIT 1""", (principal,)).fetchone()
            turn = None
            if row:
                t = db.execute("SELECT * FROM turns WHERE room=? ORDER BY created DESC LIMIT 1", (row["room"],)).fetchone()
                turn = self.public_turn(db, dict(t)) if t else None
            return {"principal": principal, "proven_at": record["proven_at"],
                    "proof_room": row["room"] if row else None, "turn": turn}

    # ── worker routes (work-scoped credential; spec §3.4) ────────────────────
    @staticmethod
    def require_work(db, auth, *, observe=False):
        """``observe=True`` only on heartbeat: an observe credential (F2 D5) may heartbeat, nothing else."""
        from domains.records.platform_access import PlatformAccess
        if not PlatformAccess.lookup(db, credential_id=auth.get("credential_id")):
            raise Problem("Worker credential expired or revoked", 401)
        scope = scope_of(db, auth.get("credential_id"))
        if not scope or scope["scope"] not in ({"work", "observe"} if observe else {"work"}):
            raise Problem("This route needs a work-scoped worker credential", 403)
        return [r["principal"] for r in db.execute(
            "SELECT principal FROM hosted_teammates WHERE installation_id=?", (auth["installation_id"],)).fetchall()]

    def bound_turn(self, db, auth, turn_id, bound, claim_id=None, require_lease=True, require_claim=True):
        t = turn_row(db, turn_id)
        if t["addressee"] not in bound or t["claimed_by"] not in (None, auth["installation_id"]):
            raise Problem("Turn not found", 404)
        if require_claim and (not isinstance(claim_id, str) or not claim_id):
            raise Problem("Name the current claim (claim_id)", 409)      # review F2: never optional
        if require_claim and t["claim_id"] != claim_id:
            raise Problem("That claim was replaced or never existed (stale_claim)", 409)
        if require_lease and t["state"] not in TERMINAL and t["state"] != "uncertain" and (
                not t["lease_until"] or t["lease_until"] <= now()):
            raise Problem("The lease expired (stale_claim)", 409)
        return t

    def turn_document(self, auth, turn_id, doc_id, payload):
        """Lane G (#681 D): one file shared in this turn's room, for the installation that holds the turn's live claim.
        Only while the turn runs, only a document of that room, and only for MC or CoS while nobody but the owner, his
        partners and his workshop agents is in it (partners_read_here). An observe credential
        (cos-scheduler's) may read it too: it is the same installation that claimed the turn. Returns the bytes as
        base64 with the stored hash; the caller checks the hash again before it hands the file on."""
        import base64
        from domains.records import room_approval
        from domains.records.approved_agents import partners_read_here
        with self.store.connect() as db:
            bound = self.require_work(db, auth, observe=True)
            t = self.bound_turn(db, auth, turn_id, bound, (payload or {}).get("claim_id"))
            if t["claimed_by"] != auth["installation_id"] or t["state"] not in ("running", "recovering"):
                raise Problem("Turn not found", 404)
            if t["addressee"] not in room_approval.PARTNERS or not partners_read_here(db, t["room"]):
                raise Problem("Files are handed only to MC or CoS, in the owner's own meeting", 403)
            d = db.execute("SELECT id,name,mime,sha256,content FROM documents WHERE id=? AND room=?",
                           (doc_id, t["room"])).fetchone()
            if d is None or len(d["content"]) > 8 * 1024 * 1024:
                raise Problem("Document not found", 404)
            return {"id": d["id"], "name": d["name"], "mime": d["mime"], "sha256": d["sha256"],
                    "bytes": len(d["content"]), "base64": base64.b64encode(d["content"]).decode()}

    def admission(self, db, t):
        """Dispatch admission D (spec §3.4). The failing check's name, or None."""
        if db.execute("SELECT 1 FROM discussion_turns WHERE turn_id=?", (t["id"],)).fetchone():
            if db.execute("SELECT 1 FROM events WHERE room=? AND seq>? AND actor='robert' AND kind='message' AND origin IS NULL", (t["room"], t["trigger_seq"])).fetchone():
                return "newer_message"
        if db.execute("SELECT 1 FROM round_peer_replies WHERE response_turn=?", (t["id"],)).fetchone():
            dependency = db.execute("SELECT p.state FROM turn_order o JOIN turns p ON p.id=o.waits_for WHERE o.turn_id=?", (t["id"],)).fetchone()
            if not dependency or dependency["state"] != "committed":
                return "discussion_predecessor_unanswered"
        from domains.records.approved_agents import turn_allowed
        if not turn_allowed(db,t): return "not_approved"
        room = db.execute("SELECT state FROM rooms WHERE id=?", (t["room"],)).fetchone()
        meeting = db.execute("SELECT * FROM meetings WHERE room=?", (t["room"],)).fetchone()
        if not room or room["state"] != "active":
            return "meeting_not_active"
        if t["generation"] != generation(db, t["room"]):
            return "stale_generation"
        if not accepted_member(db, t["room"], t["addressee"]):
            return "membership_ended"
        if not membership_credential_valid(db, t["addressee"]):
            return "credential_invalid"
        if t["expires"] <= now():
            return "turn_expired"
        if not meeting or meeting["window_expires"] <= now():
            return "window_expired"
        if t["budget_reserved"] != 1:
            return "no_reservation"
        if not proven_or_proof(db, t["room"], t["addressee"]):
            return "not_proven"
        return None

    def hosted_view(self, auth):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            invites, uncertain = [], []
            for principal in bound:
                for r in db.execute("""SELECT room FROM member_rsvp WHERE actor=? AND rsvp='invited'""", (principal,)):
                    invites.append({"room": r["room"], "principal": principal,
                                    "proven": proven_or_proof(db, r["room"], principal)})
                for r in db.execute("""SELECT id,room,claim_id,disposition FROM turns WHERE addressee=?
                        AND state='uncertain' AND claimed_by=?""", (principal, auth["installation_id"])):
                    uncertain.append({"turn_id": r["id"], "room": r["room"], "prior_claim_id": r["claim_id"],
                                      "principal": principal, "disposition": r["disposition"]})
            return {"teammates": bound, "pending_invites": invites, "uncertain_turns": uncertain}

    def mark_reachable(self, auth, principal, payload):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            if principal not in bound:
                raise Problem("Teammate not hosted by this worker", 404)
            # FF-05: a live worker is a route here even before its teammate is proven or ready (invite, then Prove).
            set_presence(db, "*", principal, "checked_in", REACHABLE_TTL_S, "worker_readyz")
            try:
                checked = datetime.fromisoformat(payload.get("readyz_at", ""))
                if checked.tzinfo is None:
                    raise ValueError
            except (TypeError, ValueError):
                raise Problem("readyz_at must be a timezone-aware time")
            record = card(db, principal)
            unready = payload.get("unready")
            if unready is not None:
                if not isinstance(unready, str) or not re.fullmatch(r"[a-z_]{1,48}", unready):
                    raise Problem("unready must be a short reason code")
                clear_presence(db, "*", principal, "reachable")
                clear_presence(db, "*", principal, "held")
                db.execute("INSERT INTO teammate_status VALUES(?,?,?) ON CONFLICT(principal) DO UPDATE SET "
                           "unready=excluded.unready,observed_at=excluded.observed_at", (principal, unready, now()))
                return {"reachable": False, "reasons": [unready]}
            db.execute("DELETE FROM teammate_status WHERE principal=?", (principal,))
            age = (datetime.now(timezone.utc) - checked).total_seconds()
            held = payload.get("held")
            if held is not None and (not isinstance(held, str) or not re.fullmatch(r"[a-z_]{1,48}", held)):
                raise Problem("held must be a short reason code")
            # #699: a turn the teammate declined while holding (HELD_NOT_FAILED) is not a failure of its route.
            failed_after_commit = db.execute(f"""SELECT 1 FROM turns WHERE addressee=? AND state IN ('failed','uncertain')
                AND NOT (state='failed' AND disposition IN ({_HELD_SQL}))
                AND updated > COALESCE((SELECT MAX(updated) FROM turns WHERE addressee=? AND state='committed'),'')""",
                                             (principal, principal)).fetchone()
            reasons = []
            if not record or not record["proven_at"]:
                reasons.append("not_proven")
            if not 0 <= age <= READYZ_FRESH_S:
                reasons.append("readyz_stale")
            if failed_after_commit:
                reasons.append("failure_since_last_commit")
            if reasons:
                clear_presence(db, "*", principal, "reachable")
                clear_presence(db, "*", principal, "held")
                return {"reachable": False, "reasons": reasons}
            set_presence(db, "*", principal, "reachable", REACHABLE_TTL_S, "worker_readyz")
            # The worker's own word, every check-in: holding for the owner right now, or not (lifted by Continue).
            if held:
                set_presence(db, "*", principal, "held", REACHABLE_TTL_S, held)
            else:
                clear_presence(db, "*", principal, "held")
            return {"reachable": True, "expires_in_s": REACHABLE_TTL_S, **({"held": held} if held else {})}

    def claim(self, auth, payload):
        wanted = payload.get("addressees")
        if not isinstance(wanted, list) or not all(isinstance(x, str) for x in wanted):
            raise Problem("Name the addressees to claim for")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            names = [x for x in wanted if x in bound]
            if not names:
                return {"turn": None}
            marks = ",".join("?" * len(names))
            for row in db.execute(f"SELECT * FROM turns WHERE state='queued' AND addressee IN ({marks}) "
                                  "ORDER BY created", names).fetchall():
                t = dict(row)
                if db.execute("SELECT 1 FROM discussion_turns WHERE turn_id=?", (t["id"],)).fetchone() and payload.get("discussion_protocol") != 1:
                    continue  # older workers must never receive discussion turns
                if db.execute(f"SELECT 1 FROM turns WHERE room=? AND addressee=? AND state IN "
                              f"({','.join('?' * len(ACTIVE))})", (t["room"], t["addressee"], *ACTIVE)).fetchone():
                    continue    # the slot is busy; this one waits
                if not round_ready(db, t["id"]):
                    continue    # R3a: its turn in the round has not come yet
                if rsvp_of(db, t["room"], t["addressee"])["rsvp"] == "invited" and \
                        proven_or_proof(db, t["room"], t["addressee"]):
                    continue    # acceptance pending on the worker's next pass
                reason = self.claim_refusal(db, t)
                if reason:
                    set_turn(db, t["id"], state="cancelled", disposition=reason)
                    continue
                claim_id = str(uuid4())
                db.execute("UPDATE meetings SET remaining=remaining-1,updated=? WHERE room=?", (now(), t["room"]))
                set_turn(db, t["id"], state="claimed", claimed_by=auth["installation_id"], claim_id=claim_id,
                         lease_until=stamp(LEASE_S), budget_reserved=1, snapshot_through_seq=t["trigger_seq"] - 1)
                return {"turn": self.work_view(db, turn_row(db, t["id"]), with_snapshot=True)}
            return {"turn": None}

    def claim_refusal(self, db, t):
        if db.execute("SELECT 1 FROM meeting_waits WHERE room=? AND actor=?", (t["room"], t["addressee"])).fetchone():
            return "waiting_by_request"
        if db.execute("SELECT 1 FROM discussion_turns WHERE turn_id=?", (t["id"],)).fetchone():
            if db.execute("SELECT 1 FROM events WHERE room=? AND seq>? AND actor='robert' AND kind='message' AND origin IS NULL", (t["room"], t["trigger_seq"])).fetchone():
                return "newer_message"
        if db.execute("SELECT 1 FROM round_peer_replies WHERE response_turn=?", (t["id"],)).fetchone():
            dependency = db.execute("SELECT p.state FROM turn_order o JOIN turns p ON p.id=o.waits_for WHERE o.turn_id=?", (t["id"],)).fetchone()
            if not dependency or dependency["state"] != "committed":
                return "discussion_predecessor_unanswered"
        from domains.records.approved_agents import turn_allowed
        if not turn_allowed(db,t): return "not_approved"
        room = db.execute("SELECT state FROM rooms WHERE id=?", (t["room"],)).fetchone()
        if not room or room["state"] != "active":
            return "meeting_not_active"
        if t["generation"] != generation(db, t["room"]):
            return "stale_generation"
        if t["expires"] <= now():
            return "turn_expired"
        meeting = dict(db.execute("SELECT * FROM meetings WHERE room=?", (t["room"],)).fetchone())
        if meeting["window_expires"] <= now():
            return "window_expired"       # absolute; only Robert renews it (review F5)
        if meeting["remaining"] <= 0:
            return "budget_exhausted"
        limit = card(db, t["addressee"])
        spent = db.execute("SELECT COUNT(*) FROM turns WHERE room=? AND addressee=? AND budget_reserved=1", (t["room"],t["addressee"])).fetchone()[0]
        if limit and spent >= limit["max_turns_per_meeting"]:
            return "budget_exhausted"
        if not accepted_member(db, t["room"], t["addressee"]):
            return "membership_ended"
        if not membership_credential_valid(db, t["addressee"]):
            return "credential_invalid"
        if not proven_or_proof(db, t["room"], t["addressee"]):
            return "not_proven"
        return None

    def work_view(self, db, t, with_snapshot=False):
        out = {k: t[k] for k in ("id", "room", "addressee", "trigger_seq", "attempt", "state", "claim_id",
                                 "lease_until", "generation", "expires")}
        out["response_key"] = response_key(t["addressee"], t["id"])
        if with_snapshot:
            out.update(self.snapshot(db, t))
        return out

    @staticmethod
    def _file_facts(db, room, doc_id):
        """What a transcript line for a shared file carries: the document id, its name, size, kind and hash, so a teammate that can fetch files (a managed agent) can ask for
        the content with its own credential (membership is checked again there). Never the bytes: the snapshot stays small."""
        d = db.execute("SELECT id,name,mime,sha256,length(content) AS n FROM documents WHERE id=? AND room=?", (doc_id, room)).fetchone() if doc_id else None
        return {"file": {"id": d["id"], "name": d["name"], "mime": d["mime"], "sha256": d["sha256"], "bytes": d["n"]}} if d else {}

    def snapshot(self, db, t):
        """Bounded, attributed context at claim: through trigger_seq-1; the trigger once (spec §3.6)."""
        accepted = [r["actor"] for r in db.execute("SELECT actor FROM members WHERE room=?", (t["room"],))
                    if rsvp_of(db, t["room"], r["actor"])["rsvp"] == "accepted"]
        marks = ",".join("?" * len(accepted)) or "''"
        kinds = ",".join("?" * len(SNAPSHOT_KINDS))
        rows = db.execute(f"""SELECT e.seq,e.id,e.actor,e.kind,e.body,e.created,e.reference,p.label FROM events e
            JOIN principals p ON p.id=e.actor WHERE e.room=? AND e.seq<? AND e.actor IN ({marks})
            AND e.kind IN ({kinds}) ORDER BY e.seq DESC""",
                          (t["room"], t["trigger_seq"], *accepted, *SNAPSHOT_KINDS)).fetchall()
        # R3a: earlier replies in this turn's round, attributed, inside the same limit.
        earlier = []
        order = db.execute("SELECT round_id,position FROM turn_order WHERE turn_id=?", (t["id"],)).fetchone()
        if order:
            for prior in db.execute("""SELECT t.result FROM turn_order o JOIN turns t ON t.id=o.turn_id
                    WHERE o.round_id=? AND o.position<? AND t.state='committed'""", (order["round_id"], order["position"])):
                event_id = json.loads(prior["result"])["event_id"]
                e = db.execute("""SELECT e.seq,e.id,e.actor,e.kind,e.body,e.created,e.reference,p.label FROM events e
                    JOIN principals p ON p.id=e.actor WHERE e.id=?""", (event_id,)).fetchone()
                if e:
                    earlier.append(e)
        combined = sorted(list(rows) + earlier, key=lambda r: r["seq"], reverse=True)
        kept = list(reversed(combined[:SNAPSHOT_LIMIT]))
        earlier_ids = {e["id"] for e in earlier}
        trigger = db.execute("SELECT id,body,actor,kind,origin FROM events WHERE room=? AND seq=?", (t["room"], t["trigger_seq"])).fetchone()
        session = db.execute("SELECT title,purpose FROM rooms WHERE id=?", (t["room"],)).fetchone()
        meeting = db.execute("SELECT * FROM meetings WHERE room=?", (t["room"],)).fetchone()
        participants = [{"id": r["id"], "label": r["label"], "kind": r["kind"]} for r in db.execute(
            """SELECT p.id,p.label,p.kind FROM members m JOIN principals p ON p.id=m.actor WHERE m.room=?""",
            (t["room"],)) if r["id"] in accepted]
        from domains.records.approved_agents import approval
        approved = approval(db, t["addressee"])
        handoff = db.execute("SELECT h.question_event,e.actor,e.body,e.origin FROM discussion_turns h JOIN events e ON e.id=h.question_event WHERE h.turn_id=?", (t["id"],)).fetchone()
        if handoff:
            handoff = dict(handoff)
            origin = handoff.pop("origin")
            try:
                mode = json.loads(origin).get("mode") if origin else None
            except (TypeError, ValueError, AttributeError):
                mode = None
            if handoff["actor"] == "robert" and mode == "platform_acknowledgement":
                handoff["actor"] = "platform"              # a platform post in his name is the platform's, not his (F1-d)
        from domains.records import room_approval
        return {"discussion_reply": handoff,
                "room_approval": room_approval.for_turn(db, t["id"]),
                "standing_brief": {"text": approved["brief"], "hash": approved["brief_hash"]} if approved else None,
                "attachment_delivery": "metadata_only",
                "brief": {"title": session["title"], "purpose": session["purpose"],
                          "facilitator": meeting["facilitator"] if meeting else None,
                          "facilitator_label": label_of(db, meeting["facilitator"]) if meeting and meeting["facilitator"] else None,
                          "language": (meeting["language"] if meeting else None) or "the language Robert writes in",
                          "participants": participants, "kind": meeting["kind"] if meeting else "meeting"},
                "transcript": [{"seq": r["seq"], "record_id": r["id"], "speaker_id": r["actor"],
                                "speaker": r["label"], "kind": r["kind"],
                                "text": r["body"] if r["kind"] != "document" else "(shared a file: " + r["body"] + ")",
                                "created": r["created"],
                                **(self._file_facts(db, t["room"], r["reference"]) if r["kind"] == "document" else {}),
                                **({"note": "earlier in this round"} if r["id"] in earlier_ids else {})} for r in kept],
                "coverage": {"through_seq": t["trigger_seq"] - 1, "included": len(kept),
                             "omitted": max(0, len(combined) - len(kept)),
                             "earlier_in_round": sum(1 for r in kept if r["id"] in earlier_ids)},
                "trigger": {"seq": t["trigger_seq"], "id": trigger["id"] if trigger else None,
                            "text": trigger["body"] if trigger else "",
                            "actor": trigger["actor"] if trigger else None,
                            "kind": trigger["kind"] if trigger else None,
                            "origin": json.loads(trigger["origin"]) if trigger and trigger["origin"] else None}}

    def start(self, auth, turn_id, payload):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            t = self.bound_turn(db, auth, turn_id, bound, payload.get("claim_id"))
            if t["state"] != "claimed":
                return {"state": t["state"], "dispatch": False}
            failing = self.admission(db, t)
            if failing:
                # Nothing was ever sent for this turn: it ends here (the slot stays consumed, M4).
                set_turn(db, turn_id, state="cancelled", disposition=failing)
                return {"state": "cancelled", "dispatch": False, "reason": failing}
            set_turn(db, turn_id, state="running", lease_until=stamp(LEASE_S))
            set_presence(db, t["room"], t["addressee"], "answering", ANSWERING_TTL_S, "turn_start")
            return {"state": "running", "dispatch": True, "generation": t["generation"]}

    def heartbeat(self, auth, turn_id, payload):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth, observe=True)
            t = self.bound_turn(db, auth, turn_id, bound, payload.get("claim_id"), require_lease=False)
            if t["claimed_by"] != auth["installation_id"]:
                raise Problem("Turn not found", 404)   # an observer never sees an unclaimed turn
            if t["state"] in TERMINAL or t["state"] == "uncertain":
                return {"state": t["state"], "dispatch": False}
            if not t["lease_until"] or t["lease_until"] <= now():
                return {"state": t["state"], "dispatch": False}
            set_turn(db, turn_id, lease_until=stamp(LEASE_S))
            if t["state"] in ("running", "recovering"):
                set_presence(db, t["room"], t["addressee"], "answering", ANSWERING_TTL_S, "heartbeat")
            out = {"state": t["state"], "generation": generation(db, t["room"]), "dispatch": False}
            if payload.get("intent") == "dispatch" and t["state"] == "running":
                failing = self.admission(db, t)
                if failing:
                    set_turn(db, turn_id, state="cancel_requested", disposition=failing)
                    return {"state": "cancel_requested", "dispatch": False, "reason": failing}
                out["dispatch"] = True
                # A hosted coordinator may obtain the authoritative prompt at
                # the same boundary as admission. Never echo a worker-supplied
                # prompt or return a snapshot after admission was revoked.
                if payload.get("snapshot") is True:
                    out["turn"] = self.work_view(db, t, with_snapshot=True)
                    from domains.records.approved_agents import room_members
                    out["turn"]["room_members"] = room_members(db, t["room"])
            return out

    def fail(self, auth, turn_id, payload):
        outcome = payload.get("outcome")
        if outcome not in {"failed", "uncertain"}:
            raise Problem("Report failed or uncertain")
        reason = payload.get("reason") or outcome
        if not isinstance(reason, str) or not re.fullmatch(r"[a-z_]{1,40}", reason):
            raise Problem("A short reason code is required")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            t = self.bound_turn(db, auth, turn_id, bound, payload.get("claim_id"), require_lease=False)
            if t["state"] == "committed":
                raise Problem("This turn already committed its reply", 409)
            if t["state"] == "cancel_requested" and outcome == "uncertain":
                set_turn(db, turn_id, state="uncertain", disposition=reason)
            elif t["state"] == "cancel_requested":
                set_turn(db, turn_id, state="cancelled", stop_ack="worker",
                         disposition=(t["disposition"] or "cancelled"))
            elif t["state"] in ("claimed", "running") and outcome == "failed" and reason in HELD_NOT_FAILED:
                # #699: the teammate answered through its route that it is holding (paused for the owner, busy
                # elsewhere). The turn failed and says why; the route did not fail, so its badge is left alone.
                set_turn(db, turn_id, state="failed", disposition=reason)
                if reason == "mc_paused" and fresh(db, "*", t["addressee"], "reachable"):
                    set_presence(db, "*", t["addressee"], "held", REACHABLE_TTL_S, reason)
            elif t["state"] in ("claimed", "running"):
                set_turn(db, turn_id, state=outcome, disposition=reason)
                db.execute("UPDATE teammates SET last_failure_at=?,updated=? WHERE principal=?",
                           (now(), now(), t["addressee"]))
                clear_presence(db, "*", t["addressee"], "reachable")
            elif t["state"] == "recovering":
                set_turn(db, turn_id, state="uncertain", disposition=reason)
            clear_presence(db, t["room"], t["addressee"], "answering")
            return {"state": turn_row(db, turn_id)["state"]}

    def cancel_ack(self, auth, turn_id, payload):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            t = self.bound_turn(db, auth, turn_id, bound, payload.get("claim_id"), require_lease=False)
            if t["state"] == "cancel_requested":
                late = bool(payload.get("late_output"))
                set_turn(db, turn_id, state="cancelled", stop_ack="worker",
                         disposition=(t["disposition"] or "cancelled") + (":late_output_discarded" if late else ""))
                clear_presence(db, t["room"], t["addressee"], "answering")
            return {"state": turn_row(db, turn_id)["state"]}

    @staticmethod
    def commit_from_receipt(db, t):
        """Receipt first (spec §3.7): a reply Records already accepted wins.
        Runs in the caller's transaction; never opens another connection."""
        receipt = db.execute("SELECT response FROM operations WHERE actor=? AND key=?",
                             (t["addressee"], response_key(t["addressee"], t["id"]))).fetchone()
        if not receipt:
            return False
        event_id = json.loads(receipt["response"])["result"]["id"]
        seq = db.execute("SELECT seq FROM events WHERE id=?", (event_id,)).fetchone()["seq"]
        set_turn(db, t["id"], state="committed", disposition="answered",
                 result=canonical({"event_id": event_id, "event_seq": seq,
                                   "operation_key": response_key(t["addressee"], t["id"]),
                                   "execution": None, "model": None}))
        return True

    def reconciled(self, auth, turn_id, payload):
        """The worker reports what its journal shows for an uncertain turn
        (spec §3.7 steps 3-4). Receipt first: a committed reply wins."""
        finding = payload.get("finding")
        if finding not in {"started", "nothing"}:
            raise Problem("Report started or nothing")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            t = self.bound_turn(db, auth, turn_id, bound, require_lease=False, require_claim=False)
            if payload.get("prior_claim_id") != t["claim_id"]:
                raise Problem("That was not this turn's last claim (stale_claim)", 409)
            if t["state"] != "uncertain":
                return {"state": t["state"]}
            if self.commit_from_receipt(db, t):
                return {"state": "committed"}
            # A started turn keeps a known cause (a rejected sign-in) so the room can say why.
            keep = finding == "started" and t["disposition"] in {"signed_out_after_start", "stop_unconfirmed"}
            disposition = t["disposition"] if keep else ("unresolved_started" if finding == "started" else "confirmed_absent")
            # Idempotent: a repeated report of the same finding must not touch `updated`. Workers re-report a
            # kept cause (stop_unconfirmed) on every housekeeping pass, and bumping `updated` each time made
            # mark_reachable's failure_since_last_commit permanent, so the teammate showed "Not reachable".
            if disposition != t["disposition"]:
                set_turn(db, turn_id, disposition=disposition)
            return {"state": "uncertain", "disposition": disposition}

    def recover(self, auth, turn_id, payload):
        prior = payload.get("prior_claim_id")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sweep(db)
            bound = self.require_work(db, auth)
            t = self.bound_turn(db, auth, turn_id, bound, require_lease=False, require_claim=False)
            if t["state"] != "uncertain":
                return {"state": t["state"]}
            if not prior or prior != t["claim_id"]:
                raise Problem("That was not this turn's last claim (stale_claim)", 409)
            if self.commit_from_receipt(db, t):
                return {"state": "committed"}
            if t["generation"] != generation(db, t["room"]):
                set_turn(db, turn_id, state="cancelled", disposition="stale_generation:late_output_retained")
                return {"state": "cancelled", "reason": "stale_generation"}
            if not accepted_member(db, t["room"], t["addressee"]) or not membership_credential_valid(db, t["addressee"]):
                set_turn(db, turn_id, state="cancelled", disposition="membership_ended:late_output_retained")
                return {"state": "cancelled", "reason": "membership_ended"}
            if db.execute(f"SELECT 1 FROM turns WHERE room=? AND addressee=? AND id<>? AND state IN "
                          f"({','.join('?' * len(ACTIVE))})", (t["room"], t["addressee"], t["id"], *ACTIVE)).fetchone():
                return {"state": "uncertain", "wait": True}
            claim_id = str(uuid4())
            set_turn(db, turn_id, state="recovering", claim_id=claim_id, lease_until=stamp(LEASE_S))
            return {"state": "recovering", "turn": self.work_view(db, turn_row(db, turn_id))}
