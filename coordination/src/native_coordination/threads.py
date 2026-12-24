"""Work threads (Spec 60, annex 60A): the client for work_threads.*, and the operator's install and grant."""
from importlib.resources import files
import hashlib
import uuid
import os
import json

import psycopg2
from psycopg2 import sql

from . import transaction

CALLS = (
    "open_v1(text,text,uuid,text,text,text,text,text,text)",
    "post_v1(text,uuid,text,uuid,text,text,text,bigint,text[])",
    "member_v1(text,uuid,text,uuid,text,text)",
    "read_v1(text,uuid,text,bigint,integer)",
    "find_v1(text,text,text,text)",
    "pending_v1(text,text)",
    "ack_v1(text,uuid,text,bigint)",
    "cursors_v1(text,uuid,text)",
    "stop_v1(text,uuid,text,uuid,text)",
    "resume_v1(text,uuid,text,uuid,text)",
    "conclude_propose_v1(text,uuid,text,uuid,text)",
    "conclude_v1(text,uuid,text,uuid,bigint,boolean,text)",
    "reopen_v1(text,uuid,text,uuid,text)",
    "outcome_v1(text,uuid,text)",
    "list_page_v1(text,text,text,text,date,date,boolean,text,integer,integer)",
    "list_page_v2(text,text,text,text,date,date,boolean,text,integer,integer,uuid[])",
    "list_v1(text,text,integer)",
    "propose_manual_v1(text,uuid,text,uuid,text,text)",
    "done_by_owner_v1(text,uuid,text,uuid,bigint,text)",
    "propose_v1(text,uuid,text,uuid,text)",
    "propose_looked_up_v1(text,uuid,text,uuid,text,bigint)",
    "decide_v1(text,uuid,text,uuid,bigint,text,boolean)",
    "claim_v1(text,text)",
    "start_v1(text,uuid,text,bigint,bigint,uuid,text)",
    "finish_v1(text,uuid,text,bigint,uuid,text,text)",
    "effects_v1(text,uuid,text)",
    "brief_v1(text,uuid,text,uuid,text,text[],integer)",
    "pickup_v1(text,uuid,text,bigint,integer)",
    "await_v1(text,uuid,text,uuid,bigint,text)",
    "clarify_v1(text,uuid,text,uuid,bigint,text)",
    "correct_v1(text,uuid,text,uuid,bigint,text)",
    "cancel_v1(text,uuid,text,uuid,bigint,text)",
    "cancelled_v1(text,uuid,text,bigint)",
    "asks_v1(text,uuid,text)",
    "overdue_v1(text,text)",
    "follow_up_v1(text,uuid,text,uuid,bigint)",
    "pending_v2(text,text)",
    "track_v1(text,text,integer)",
    "track_v2(text,text,integer,timestamptz)",
    "lead_ask_v1(text,uuid,text,uuid,text,text[],integer)",
    "plan_v1(text,uuid,text,bigint,jsonb)",
    "steps_due_v1(text,text)",
    "advance_v1(text,uuid,text,bigint,text,integer)",
    "plans_v1(text,uuid,text)",
    "mark_work_v1(text,uuid,text,bigint[])",
    "escalate_v1(text,text,boolean,text,text,text,text,text,uuid,text,integer)",
    "escalation_change_v1(text,text,bigint,text,text,integer)",
    "escalation_settle_v1(text,text,text,text[])",
    "escalation_claim_v1(text,text,text[],integer)",
    "escalation_told_v1(text,text,bigint,integer,text,text)",
    "escalations_v1(text,text,integer)",
    "escalation_facts_v1(text,text,integer)",
    "report_v1(text,text,integer)",
    "mark_career_v1(text,uuid,text,uuid,boolean)",
)


class Refused(Exception):
    """A refusal the database made on purpose: ``code`` is one of forbidden, not_found, closed, key_conflict, answered,
    invalid, not_enabled; for an escalation also limit and by_rule."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def install(dsn):
    """Run with the deployment owner. An existing record is left as it is; later steps only add. True when new."""
    with transaction(dsn) as cur:
        cur.execute("SELECT to_regnamespace('work_threads') IS NOT NULL")
        new = not cur.fetchone()[0]
        for name in (["threads.sql"] if new else []) + ["threads_step2.sql", "threads_step3.sql", "threads_step4.sql",
                                                  "threads_step5.sql", "threads_step6.sql", "threads_step7.sql", "threads_step8.sql",
                                                  "threads_step9.sql", "threads_step10.sql",
                                                  "threads_step11.sql", "threads_step12.sql",
                                                  "threads_step13.sql", "threads_step14.sql",
                                                  "threads_step15.sql", "threads_step16.sql",
                                                  "threads_step17.sql", "threads_step18.sql"]:
            cur.execute(files(__package__).joinpath(name).read_text(encoding="utf8"))
        return new


def grant(dsn, installation, login, participants):
    """Operator-only. ``participants`` is {participant: 'person'|'agent'|'program'}. The login must already exist."""
    with transaction(dsn) as cur:
        cur.execute("""SELECT 1 FROM pg_catalog.pg_roles WHERE rolname::text=%s AND rolcanlogin AND NOT rolsuper
            AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls""", (login,))
        if not cur.fetchone():
            raise ValueError("Expected an unprivileged login")
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA work_threads TO {}").format(sql.Identifier(login)))
        for call in CALLS:
            cur.execute(sql.SQL("GRANT EXECUTE ON FUNCTION work_threads." + call + " TO {}").format(sql.Identifier(login)))
        for participant, kind in participants.items():
            cur.execute("""INSERT INTO work_threads.acts_for (installation,login,participant,kind) VALUES (%s,%s,%s,%s)
                ON CONFLICT (installation,login,participant) DO NOTHING""", (installation, login, participant, kind))


class Threads:
    """One authenticated connection per call. Reuse the command ID on an uncertain reply."""

    def __init__(self, dsn, installation):
        self._dsn, self.installation = dsn, installation

    def record_review(self, work, agent, served, ask, answer_id, body, lead, owner, refresh_id):
        """Serialize the served revision check with the answer and any corrective ask.

        ack_v1 locks the work row. Use the same client credentials and existing
        membership, replay, Stop and cap checks for every operation.
        """
        if (os.getenv("MINIMOI_ENV") != "staging" or os.getenv("MINIMOI_THREAD_RECHECK") != "1"
                or self.installation != os.getenv("MINIMOI_WORK_THREADS")):
            raise Refused("not_enabled")
        with transaction(self._dsn) as cur:
            def call(name, *args):
                cur.execute("SELECT work_threads." + name + "(" +
                            ",".join(["%s"] * (len(args) + 2)) + ")",
                            (self.installation, str(work), *args))
                return cur.fetchone()[0]

            if type(served) is not int or served < ask:
                raise Refused("invalid")
            call("ack_v1", agent, served)
            offset = served
            latest = None
            held = None
            if not body.strip() or len(body) > 16000:
                raise Refused("invalid")

            def annotated(prefix):
                value = prefix + body
                if len(value) > 16000:
                    return value[:15930] + "\n[cut here: the full report is in the conversation]"
                return value

            held_text = annotated(f"[Outdated report on #{ask}, held at the cap. Input through #{served}.]\n")
            while True:
                page = call("read_v1", lead, offset, 200)
                for message in page["messages"]:
                    if message["kind"] == "answer" and message["reply_no"] == ask:
                        return "already_recorded"
                    if (message["kind"] == "note" and message["author"] == agent
                            and message["reply_no"] == ask and message["body"] == held_text):
                        held = message["no"]
                    if message["kind"] == "note" and message["author"] == owner:
                        latest = message["no"]
                if not page["messages"] or page["next"] >= page["work"]["head"]:
                    break
                offset = page["next"]
            if page["work"]["state"] != "open":
                return "held"
            if latest:
                question = (f"Update your answer to message {ask}. Your previous input ended at "
                            f"message {served}. Read the owner's later notes through #{latest} "
                            "in the attached thread and return a corrected report only.")
                if held:
                    body = f"Report held at message #{held}."
                body = annotated(f"[Outdated answer to #{ask}. Input through #{served}, owner update #{latest}.]\n")
                cur.execute("SAVEPOINT before_reply")
            result = call("post_v1", agent, str(answer_id), "answer", body, None, ask, None)
            stopped = call("read_v1", lead, result["no"], 1)["work"]["state"] == "stopped"
            if latest:
                if stopped:
                    # Message 20 pauses this work. Keep the report as a linked note
                    # and the original ask outstanding until the owner resumes.
                    cur.execute("ROLLBACK TO SAVEPOINT before_reply")
                    # Bind the hold to the locked append position. A second cap after
                    # a resume gets a distinct receipt and references the first report.
                    stamp = f"cap-hold:{work}:{ask}:{result['no']}"
                    hold_id = uuid.UUID(bytes=hashlib.sha256(stamp.encode()).digest()[:16])
                    if held:
                        held_text = f"Correction still held at the cap. See report #{held}."
                    call("post_v1", agent, str(hold_id), "note", held_text, None, ask, None)
                    return "held_at_cap"
                call("post_v1", lead, str(refresh_id), "ask", question, agent, result["no"], None)
                return "refresh_requested"
            return "recorded_at_cap" if stopped else "current"

    def _call(self, query, args, *, before_commit=None):
        try:
            with transaction(self._dsn) as cur:
                cur.execute(query, args)
                result = cur.fetchone()[0]
                if before_commit is not None:
                    before_commit(cur, result)
                return result
        except psycopg2.Error as exc:
            message = (exc.diag.message_primary or "")
            if message.startswith("work_threads:"):
                raise Refused(message.split(":", 1)[1]) from None
            raise

    def open(self, actor, command, source_kind, source_key, title, body, lead, domain="platform"):
        return self._call("SELECT work_threads.open_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, actor, str(command), source_kind, source_key, title, domain, lead, body))

    def post(self, work, actor, command, kind, body, target=None, reply_no=None, *, bind=None, request_kind="ask"):
        """A binding failure must roll back a new ask before agents can see it. ``request_kind`` work: the ask may
        change files; marked in this same transaction (mark_work_v1)."""
        def remember(cur, posted):
            cur.execute("SELECT work_threads.read_v1(%s,%s,%s,%s,%s)",
                        (self.installation, str(work), actor, posted["no"] - 1, 1))
            message, = cur.fetchone()[0]["messages"]
            if (message["no"], message["author"], message["kind"], message["target"]) != (posted["no"], actor, "ask", target):
                raise ValueError("unconfirmed ask")
            bind(message)

        def settle(cur, posted):
            if request_kind == "work":
                self._mark_work(cur, work, actor, [posted["no"]])
            if bind:
                remember(cur, posted)
        return self._call("SELECT work_threads.post_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), kind, body, target, reply_no, None),
                          before_commit=settle if bind or request_kind == "work" else None)

    def _mark_work(self, cur, work, actor, numbers):
        cur.execute("SELECT work_threads.mark_work_v1(%s,%s,%s,%s)", (self.installation, str(work), actor, numbers))

    def member(self, work, actor, command, op, participant):
        return self._call("SELECT work_threads.member_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), op, participant))

    def read(self, work, actor, after=0, limit=100):
        return self._call("SELECT work_threads.read_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, after, limit))

    def find(self, actor, source_kind, source_key):
        return self._call("SELECT work_threads.find_v1(%s,%s,%s,%s)",
                          (self.installation, actor, source_kind, source_key))

    def ack(self, work, actor, through):
        return self._call("SELECT work_threads.ack_v1(%s,%s,%s,%s)", (self.installation, str(work), actor, through))

    def cursors(self, work, actor):
        return self._call("SELECT work_threads.cursors_v1(%s,%s,%s)", (self.installation, str(work), actor))

    def stop(self, work, actor, command, reason=""):
        return self._call("SELECT work_threads.stop_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), reason))

    def resume(self, work, actor, command, reason=""):
        return self._call("SELECT work_threads.resume_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), reason))

    def mark_career(self, work, actor, command, on):
        """The work's owner marks it as a career thread, or takes the mark off. Refused for everybody else. The caller has
        read it in the owner's own words; the database does not know them."""
        return self._call("SELECT work_threads.mark_career_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), on))

    # ── the guard ──
    def propose(self, work, actor, command, target):
        return self._call("SELECT work_threads.propose_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), target))

    def propose_looked_up(self, work, actor, command, target, asked):
        return self._call("SELECT work_threads.propose_looked_up_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), target, asked))

    def decide(self, work, actor, command, proposal_no, digest, yes):
        return self._call("SELECT work_threads.decide_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), proposal_no, digest, yes))

    def claim(self, actor):
        return self._call("SELECT work_threads.claim_v1(%s,%s)", (self.installation, actor))

    def start(self, work, actor, proposal_no, approval_no, execution, target):
        return self._call("SELECT work_threads.start_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, proposal_no, approval_no, str(execution), target))

    def finish(self, work, actor, proposal_no, execution, outcome, detail=""):
        return self._call("SELECT work_threads.finish_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, proposal_no, str(execution), outcome, detail))

    def effects(self, work, actor):
        return self._call("SELECT work_threads.effects_v1(%s,%s,%s)", (self.installation, str(work), actor))

    def propose_conclusion(self, work, actor, command, words):
        return self._call("SELECT work_threads.conclude_propose_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), words))

    def conclude(self, work, actor, command, proposal_no=None, yes=True, words=None):
        return self._call("SELECT work_threads.conclude_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), proposal_no, yes, words))

    def reopen(self, work, actor, command, reason):
        return self._call("SELECT work_threads.reopen_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), reason))

    def outcome(self, work, actor):
        return self._call("SELECT work_threads.outcome_v1(%s,%s,%s)", (self.installation, str(work), actor))

    def works(self, actor, limit=100):
        return self._call("SELECT work_threads.list_v1(%s,%s,%s)", (self.installation, actor, limit))

    def works_page(self, actor, q="", state="", since=None, until=None, waiting=False, agent="", limit=50, offset=0, questions=()):
        """One page of the actor's threads, with what waits for them always included (ticket 959)."""
        args = (self.installation, actor, q, state, since, until, waiting, agent, limit, offset)
        if questions:
            found = self._call("SELECT work_threads.list_page_v2(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::uuid[])",
                               (*args, sorted(questions)))
        else:
            found = self._call("SELECT work_threads.list_page_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", args)
        return json.loads(found) if isinstance(found, str) else found

    def propose_manual(self, work, actor, command, what, content):
        return self._call("SELECT work_threads.propose_manual_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), what, content))

    def done_by_owner(self, work, actor, command, proposal_no, digest):
        return self._call("SELECT work_threads.done_by_owner_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), proposal_no, digest))

    def pending(self, actor):
        found = self._call("SELECT work_threads.pending_v1(%s,%s)", (self.installation, actor))
        return json.loads(found) if isinstance(found, str) else found

    # Step 10 (MiniMoi 1.3 B16, B17): what became of each ask. An answer is still posted with post().
    def brief(self, work, actor, command, body, targets, pickup_within_s=120):
        """The same words to several members as one command: every ask or none."""
        return self._call("SELECT work_threads.brief_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), body, list(targets), pickup_within_s))

    def lead_ask(self, work, actor, command, body, targets, pickup_within_s=120, steps=None, request_kind="ask"):
        """The lead's own words to one or several members, every ask or none. The record marks each ask as his own
        (``origin`` lead_own_words). Refused: a work he does not lead, one no person opened, and one that is not open.
        ``steps`` (plan) are named in the same transaction: the ask is never on the work without them.
        ``request_kind`` work: they may change files, marked in the same transaction too."""
        def settle(cur, made):
            if request_kind == "work":
                self._mark_work(cur, work, actor, [a["no"] for a in made["asks"]])
            if steps:
                cur.execute("SELECT work_threads.plan_v1(%s,%s,%s,%s,%s::jsonb)",
                            (self.installation, str(work), actor, made["asks"][0]["no"], json.dumps(steps)))
        return self._call("SELECT work_threads.lead_ask_v1(%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), body, list(targets), pickup_within_s),
                          before_commit=settle if steps or request_kind == "work" else None)

    def plan(self, work, actor, ask_no, steps):
        """Name what follows an unanswered ask: a list of {target, body, after, on, kind}. They can't be changed afterwards."""
        return self._call("SELECT work_threads.plan_v1(%s,%s,%s,%s,%s::jsonb)",
                          (self.installation, str(work), actor, ask_no, json.dumps(steps)))

    def steps_due(self, actor):
        return self._call("SELECT work_threads.steps_due_v1(%s,%s)", (self.installation, actor))

    def advance(self, work, actor, ask_no, outcome, pickup_within_s=120):
        """Record how a step ended and post the step named for that, once. ``outcome``: done, defect, blocked or unclear."""
        return self._call("SELECT work_threads.advance_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, ask_no, outcome, pickup_within_s))

    def plans(self, work, actor):
        return self._call("SELECT work_threads.plans_v1(%s,%s,%s)", (self.installation, str(work), actor))

    def pickup(self, work, actor, ask_no, lease_s=300):
        """The recipient has the ask. Safe to repeat: after a lost reply, a reconnect, or as a sign of life."""
        return self._call("SELECT work_threads.pickup_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, ask_no, lease_s))

    def wait_for(self, work, actor, command, ask_no, question):
        return self._call("SELECT work_threads.await_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), ask_no, question))

    def clarify(self, work, actor, command, ask_no, words):
        return self._call("SELECT work_threads.clarify_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), ask_no, words))

    def correct(self, work, actor, command, ask_no, words):
        return self._call("SELECT work_threads.correct_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), ask_no, words))

    def cancel(self, work, actor, command, ask_no, reason=""):
        return self._call("SELECT work_threads.cancel_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), ask_no, reason))

    def cancelled(self, work, actor, ask_no):
        return self._call("SELECT work_threads.cancelled_v1(%s,%s,%s,%s)", (self.installation, str(work), actor, ask_no))

    def asks(self, work, actor):
        return self._call("SELECT work_threads.asks_v1(%s,%s,%s)", (self.installation, str(work), actor))

    def track(self, actor, pickup_within_s=120, since=None):
        """Follow every unanswered ask on the lead's open work, including those posted with post(). Adds nothing twice.
        With ``since``, a time, only the asks posted from then on (step 18)."""
        if since is not None:
            return self._call("SELECT work_threads.track_v2(%s,%s,%s,%s)", (self.installation, actor, pickup_within_s, since))
        return self._call("SELECT work_threads.track_v1(%s,%s,%s)", (self.installation, actor, pickup_within_s))

    def overdue(self, actor):
        return self._call("SELECT work_threads.overdue_v1(%s,%s)", (self.installation, actor))

    def follow_up(self, work, actor, command, ask_no):
        return self._call("SELECT work_threads.follow_up_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), ask_no))

    def waiting(self, actor):
        """pending() without superseded and cancelled asks, with the attempt, a stop request and a clarification."""
        return self._call("SELECT work_threads.pending_v2(%s,%s)", (self.installation, actor))

    # Escalations (step 16). ``actor`` is a person or a lead. What an escalation says on a phone is ``line`` only.
    def escalate(self, actor, key, severity, kind, line, *, words=None, work=None, by_rule=False, settles="hand", per_hour=1):
        """Raise one matter once: the same open ``key`` is returned, not repeated. ``by_rule`` is for the platform's own
        program and never comes from a tool's arguments. ``settles``: rule, hand, or none (settled when raised)."""
        return self._call("SELECT work_threads.escalate_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, actor, by_rule, key, severity, kind, line, words,
                           str(work) if work else None, settles, per_hour))

    def escalation_change(self, actor, no, state=None, severity=None, per_hour=1):
        return self._call("SELECT work_threads.escalation_change_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, actor, no, state, severity, per_hour))

    def escalation_settle(self, actor, prefix, keys):
        """End every open matter of one rule that is not in ``keys``. Call it only after that rule's read succeeded."""
        return self._call("SELECT work_threads.escalation_settle_v1(%s,%s,%s,%s)", (self.installation, actor, prefix, list(keys)))

    def escalation_claim(self, actor, levels, per_hour):
        """The next one the owner's phone has not been told of, for this sender only, or None."""
        return self._call("SELECT work_threads.escalation_claim_v1(%s,%s,%s,%s)", (self.installation, actor, list(levels), per_hour))

    def escalation_told(self, actor, no, version, outcome, code):
        self._call("SELECT work_threads.escalation_told_v1(%s,%s,%s,%s,%s,%s)",
                   (self.installation, actor, no, version, outcome, code))

    def escalations(self, actor, hours=24):
        return self._call("SELECT work_threads.escalations_v1(%s,%s,%s)", (self.installation, actor, hours))

    def escalation_facts(self, actor, hours):
        return self._call("SELECT work_threads.escalation_facts_v1(%s,%s,%s)", (self.installation, actor, hours))

    def report(self, actor, hours=24):
        return self._call("SELECT work_threads.report_v1(%s,%s,%s)", (self.installation, actor, hours))
