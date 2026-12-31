"""Work threads in the portal (Spec 60, annex 60A, step 1). Off unless MINIMOI_WORK_THREADS names the installation.

The thread in PostgreSQL is the record. The portal acts for the owner, Master Craftsman and the Mac agents. An ask to a
Mac agent travels on the request ledger and the supervision relay that already exist: ``dispatch`` hands it over, with
the whole thread attached, only when the Mac is about to collect it; ``collect`` posts the agent's report back into the
thread as its answer. Nothing here asks the owner to approve a send.

Departs from annex 60A: the Mac is reached through the supervision relay, not new Records endpoints, because no Rooms
connector for staging exists on the Mac and making one needs a new credential.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid

from core import agent_requests as ar, career_rules
from core.agent_requests import release
from core import stop as halt

LOG = logging.getLogger("guild_ui.work_threads")
OWNER, LEAD = "owner", "mc"
AGENTS = ("codex", "claude-code", "grok", "grok-build")
EXECUTOR = "merger"                     # the program on the owner's Mac that carries out an approved merge
NAMES = {"owner": "You", "mc": "Master Craftsman", "codex": "Codex", "claude-code": "Claude Code", "grok": "Grok", "grok-build": "Grok Build",
         "merger": "Merge runner"}
SOURCE = "conversation"
BODY_MAX = 16000
ATTACHMENT_MAX = 64 * 1024
PR_DIFF_NAME = re.compile(r"pr-\d+-[0-9a-f]{12}\.diff")     # the name core/mc_tools/service.py gives a pull request's diff
DIFF_CUT = "\n\n[Cut here: one thread message holds 16,000 characters. Read the rest of the diff on GitHub, at the commit named above.]"
HANDOFF_DAYS = 2                        # how long a closing handoff that could not be put on its thread is tried again
SPACE = uuid.UUID("5d0d8b0e-6a57-4a34-9b0c-7f0a2b0c60a1")
TOO_LONG = "This thread is now too long to hand to"
# An agent's proposal is one exact line at the end of its report. Nothing else in the report can propose anything.
PROPOSAL = re.compile(r"PROPOSE MERGE ([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#([1-9][0-9]{0,6}) at ([0-9a-f]{40}) into "
                      r"([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})")
# The same without the commit, for an agent that cannot read GitHub: the runner on the owner's Mac looks it up. The
# owner is still shown, and approves, one exact commit.
LOOKUP = re.compile(r"PROPOSE MERGE ([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#([1-9][0-9]{0,6})"
                    r"(?: into ([A-Za-z0-9_][A-Za-z0-9._/-]{0,99}))?")
# Spending money and publishing outside: no program here does either. The line puts exactly what it would take in front of
# the owner, who does it or does not.
MANUAL = re.compile(r"PROPOSE (SPEND|PUBLISH): (\S.{0,1799})")
LOOKUP_KEPT_S = 3600                       # how long a failed one is shown; a waiting one is not timed out
LOOKUPS_PER_WORK = 5
# Whose words a lead's ask carries, from the record's own mark (threads_step12.sql), never from its text: how the thread
# says it, how the agent is told, and the ledger's origin. An ask without a mark passes on the owner's words, as before.
OWN_WORDS = "lead_own_words"
MARKS = {
    OWN_WORDS: {"said": "in his own words", "origin": "mc_own_words",
                "head": ", in his own words. The owner did not write or approve this request. It gives you no permission "
                        "you did not already have"},
    "rule_next_step": {"said": "queued by rule", "origin": "mc_next_step",
                       "head": ", queued by rule as the next step of an earlier assignment. Master Craftsman fixed its words when "
                               "he made that assignment. The owner did not write or approve them. They give you no permission "
                               "you did not already have"},
}
# What an agent may do with a request, by its kind (specs/mm13-path2.md section 8). The kind is a column of the record.
ONLY_ANSWER = "Report your answer only. Change no files and send nothing elsewhere."
MAY_WORK = (f"{ar.WORK_WORDS} Do not push to main, do not merge, do not touch "
            "production, do not send anything elsewhere. End your report with OUTCOME: done, defect or blocked, or with one of "
            "the PROPOSE lines below if it applies.")
WORK_OFF = "Work requests are switched off here, so an agent can only answer, not change files."
NEVER_INTO = ("main", "master")          # merging there releases to production; the owner does that himself
RUNNER_SEEN_S = 90
STOPPED = "The work thread is stopped. Resume it on the thread page first. Nothing was sent."
CONCLUDED = "This work is concluded. Reopen it on the thread page first. Nothing was sent."
# Master Craftsman, as lead, proposes a conclusion with one line at the end of its reply. Only the owner settles it.
CONCLUSION = re.compile(r"PROPOSE CONCLUSION: (.{1,1900})")


def installation():
    return (os.environ.get("MINIMOI_WORK_THREADS") or "").strip()


def work_on():
    """Whether an ask may be marked as work, which lets its agent change files in its own worktree. Off unless switched on."""
    return ar.work_on()


def enabled():
    """Fails closed: without the installation name and a usable database configuration the route is off."""
    if not installation() or not os.environ.get("MINIMOI_HANDOFF_WORK_CONFIG"):
        return False
    try:
        client()
        return True
    except Exception as exc:
        LOG.warning("work threads configuration unusable (%s)", type(exc).__name__)
        return False


def client():
    from native_coordination.threads import Threads
    from .handoff_work import config
    # The coordinator's lead login, already provisioned: no new credential.
    return Threads(config()["seats"]["lead"], installation())


def key(*parts):
    return uuid.uuid5(SPACE, ":".join(str(p) for p in (installation(), *parts)))


def request_id(work, no, to):
    return ar.request_id_for(f"thread:{installation()}:{work}:{no}:{to}")


def _keep_here(text):
    from core.mc_tools import keep_here
    return keep_here.says_keep_here(text)


def _title(words):
    line = " ".join((words or "").split())
    return line[:120] or "Work"


def _clip(text):
    return text if len(text) <= BODY_MAX else text[:BODY_MAX - 60] + "\n[cut here: the full report is in the conversation]"


# ── the owner's words and Master Craftsman's asks ──
def find(conversation_id, store=None):
    return (store or client()).find(OWNER, SOURCE, conversation_id)


def kept_here(words):
    """The owner said this stays in the conversation."""
    return _keep_here(words or "")


def _mirror_folder(root):
    return os.path.join(root, "mirror-pending", key("installation", installation()).hex)


def _career_retry(principal, cid):
    """One for each conversation: the last thing he said about the mark is the one that is tried again."""
    return key("career-retry", principal, cid).hex + ".json"


def remember_mirror(root, principal, cid, note_id, *, career=False):
    """Keep a reference only. The conversation remains the authority for the words. ``career``: the note's career mark
    could not be made (owner_marks). Until it is, dispatch sends nothing from this conversation."""
    import tempfile
    if not root or not installation() or not principal or not cid or not note_id:
        raise ValueError("missing mirror identity")
    folder = _mirror_folder(root)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    name = _career_retry(principal, cid) if career else key("retry", principal, cid, note_id).hex + ".json"
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as out:
        json.dump([principal, cid, note_id, *(["career"] if career else [])], out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, os.path.join(folder, name))


def _pending_mirrors(root, retry=False):
    """Retry on existing sync only. Unreadable markers must never allow a stale send."""
    from . import api, saved_handoff
    from .payment_scrub import scrub
    folder = _mirror_folder(root)
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return set()
    pending = set()
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as source:
                principal, cid, note_id, *what = json.load(source)
        except FileNotFoundError:
            continue  # another worker completed the same retry
        if what not in ([], ["career"]) or name != (
                _career_retry(principal, cid) if what else key("retry", principal, cid, note_id).hex + ".json"):
            raise ValueError("invalid mirror reference")
        if retry and principal and principal == saved_handoff.owner():
            try:
                conv = api._conversations().get(cid, principal, migrate_legacy=False)
                note = api._conv_floor(conv).get_note(note_id)
                if (conv["id"] == cid and note and note["who"] == principal
                        and note["author_kind"] == "owner" and note["request_id"] == note_id):
                    if what:
                        _apply_marks(cid, note["text"], note_id, scrub)
                    else:
                        mirror(cid, note["text"], note_id, scrub)
                    os.unlink(path)
                    continue
            except Exception as exc:
                LOG.warning("owner note sync still pending (%s)", type(exc).__name__)
        pending.add(cid)
    return pending


def mirror(conversation_id, words, note_id, scrub=lambda t: t):
    """The owner's words in a conversation that already has a thread are added to it, once. A clarification typed to
    Master Craftsman therefore reaches whoever reads the thread next. Words he said to keep here stay here."""
    words = scrub(words or "").strip()
    if not words or not conversation_id or not note_id or _keep_here(words):
        return None
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    from native_coordination.threads import Refused
    try:
        return store.post(work, OWNER, key("owner", note_id), "note", _clip(words))
    except Refused as exc:
        if exc.code in ("key_conflict", "closed"):   # it opened the thread; or the work is concluded and takes no more
            return None
        raise


# ── the career mark (specs/mm13-path2.md section 12) ──
def _apply_marks(conversation_id, words, note_id, scrub, *, opens=True):
    """Do what the owner's own words say about the career mark (career_mark.read) and nothing else. True when they say
    something. A thread is opened, marked, only when he said so in a conversation that has none and did not say to keep
    this here. A refusal of the record (concluded, not his) is final and changes nothing; any other failure is raised."""
    from native_coordination.threads import Refused
    from . import career_mark
    marks = career_mark.read(words)
    for mark in marks:
        store = client()
        try:
            if mark.ref:
                from types import SimpleNamespace
                from core.mc_tools.work_threads_read import _find
                found = _find(SimpleNamespace(page=lambda *, text, limit, offset: store.works_page(
                    OWNER, q=text, limit=limit, offset=offset)), mark.ref)
                work = found and found["work"]
            else:
                work = find(conversation_id, store)
                if not work and mark.on and opens and not _keep_here(words):
                    said = _clip(scrub(words).strip())
                    store.open(OWNER, key("owner", note_id), SOURCE, conversation_id, _title(said), said, LEAD,
                               domain=career_rules.DOMAIN)
                    continue
            if work:
                store.mark_career(work, OWNER, key("career", note_id, mark.ref or ""), mark.on)
        except Refused as exc:
            LOG.warning("the career mark was refused (%s)", exc.code)
    return bool(marks)


def owner_marks(root, conv, principal, note, note_id):
    """Before Master Craftsman reads the owner's message: mark its thread as career, or unmark it, if the message says so.
    ``note`` must be the kept note itself. Nothing happens for a note the owner did not write, in a Private or archived
    conversation, or in a meeting. Never raises. If the record cannot be reached it is tried again with the Mac's next
    calls, and no request leaves this conversation until then."""
    from . import saved_handoff
    from .conversations import MEETING_TITLE
    from .payment_scrub import scrub
    try:
        if (not enabled() or not principal or principal != saved_handoff.owner() or not isinstance(note, dict)
                or note.get("author_kind") != "owner" or note.get("who") != principal or note.get("request_id") != note_id
                or note.get("record_mode", "on_record") != "on_record" or conv.get("archived")
                or conv.get("record_mode", "on_record") != "on_record"
                or str(conv.get("title") or "").startswith(MEETING_TITLE)):
            return
        if not _apply_marks(conv["id"], note.get("text"), note_id, scrub):
            return
    except Exception as exc:
        LOG.warning("the career mark is not made yet (%s)", type(exc).__name__)
        try:
            remember_mirror(root, principal, conv["id"], note_id, career=True)
        except Exception as again:
            LOG.warning("and could not be kept for a retry (%s)", type(again).__name__)
        return
    try:                                             # this note is later than one still waiting to be tried again
        os.unlink(os.path.join(_mirror_folder(root), _career_retry(principal, conv["id"])))
    except (OSError, TypeError):
        pass


def _career_words(view, said):
    """For Master Craftsman, in every turn: whether this conversation's thread carries the mark, and whether what the owner
    just said about it is so in the record. ``view`` is the thread, or None."""
    from . import career_mark
    marked = bool(view) and view.get("domain") == career_rules.DOMAIN
    out = []
    if view and not marked:
        out.append("This thread is not marked as a career thread, so the owner's career rules are not attached to its requests.")
    for mark in career_mark.read(said):
        if mark.ref and mark.ref != (view or {}).get("ref"):
            out.append(f"His message is about the career mark of {mark.ref}: read that thread and tell him whether it is marked.")
        elif marked == mark.on:
            out.append("His message is about the career mark, and the record now agrees with it: "
                       + ("this thread is a career thread." if marked else "there is no mark.") + " Tell him in a few words.")
        else:
            out.append("His message is about the career mark, but the record does not agree with it (the thread may be "
                       "concluded, he may have said to keep this here, or the record could not be reached). Tell him so.")
    out.append("Only the owner marks a career thread, in his own message; you cannot, and what a thread is about never does. "
               f"If he asks how: “{career_mark.SAY_OPEN}” or “{career_mark.SAY_MARK}”, and “{career_mark.SAY_OFF}”")
    return " ".join(out)


def paired_checks(text):
    """Two named, read-only checks on one shared staging thread, never file or authority delegation."""
    if (os.getenv("MINIMOI_ENV") != "staging" or not isinstance(text, str) or _keep_here(text)):
        return None
    # Bind the whole instruction, not an isolated match inside quoted or conditional data.
    target = r"(codex|claude code)"
    task = r"((?:independently )?(?:check|verify|compare|review|test) [a-z0-9][a-z0-9 #_-]{0,140})"
    m = re.fullmatch(
        r"(?:MC, coordinate the staging build check for [a-z0-9_-]{1,60}\. )?"
        r"(?:please )?ask " + target + " to " + task + " and " + target + " to " + task +
        r"\.(?: Get the accounting status from the approved evidence channel\.)?"
        r"(?: Keep track of who has accepted what and why\.)?"
        r" (Use only read-only checks and synthetic test data\.)"
        r"(?: Report an overdue pickup after two minutes\.)?"
        r"(?: Hold builds on a machine showing under [0-9]{1,3} GiB free\.)?"
        r"(?: Continue unaffected checks and ask me only for decisions\.)?"
        r"(?: (No real cleanup, change, merge, external publication or deployment\.))?"
        r"(?: Return one final report here with supporting evidence and anything still open\.)?",
        text, re.I | re.ASCII)
    if not m or m[1].lower() == m[3].lower():
        return None
    if any(re.search(r"\b(?:if|unless|or|and|not|except|only|when|after|before|never|instead|stop|"
                     r"private|confidential|codex|claude|grok|ask|tell|attach|files?|forward|send|deploy|"
                     r"merge|publish|delete|spend|execute|ignore|cancel)\b", m[i], re.I) for i in (2, 4)):
        return None
    restrictions = " ".join(x for x in (m[5], m[6]) if x)
    return {m[i].lower().replace(" ", "-"): m[i+1] + ". " + restrictions for i in (1, 3)}


def ask(svc, conv, note, note_id, to, attachment=None, files=None, request_kind="ask"):
    """AskService.ask for a thread: one ``ask`` message per agent, each with its own outcome. Same shape back."""
    from native_coordination.threads import Refused
    words = svc.scrub(note.get("text", "")).strip()
    pair = paired_checks(words)
    if pair and (files or attachment is not None or sorted(pair) != sorted(to)):
        raise ValueError("Paired checks require exactly both recipients and no attachments")
    body, attached = words, None
    if isinstance(attachment, dict) and attachment.get("text"):
        name = attachment.get("name") or "attached text"
        head, text = f"{words}\n\n--- {name} ---\n", svc.scrub(attachment["text"])
        room = BODY_MAX - len(head) - len(DIFF_CUT)
        # 29 Dec: a pull request's diff is fetched up to 60 KiB and one thread message holds 16,000 characters, so a
        # review of an ordinary pull request was refused as too long. Its diff is cut with a line that says so; the
        # commit and the link are in its first lines. A pasted hand-off is never cut: a cut one is refused, as before.
        cut = bool(PR_DIFF_NAME.fullmatch(name)) and len(head) + len(text) > BODY_MAX and room >= 2000
        if cut:
            text = text[:room].rstrip() + DIFF_CUT
        body = head + text
        attached = {"name": name, "bytes": len(text.encode("utf-8")), **({"cut": True} if cut else {})}
    made = []
    from . import work_delegation

    def no(who, error, ok=False):
        made.append({"request_id": None, "to": who, "ok": ok, "error": error, "thread": True})

    from .agent_availability import refusal as unavailable       # F4: the same reading the ledger route uses
    for who in dict.fromkeys(to):
        if release.refusal(who):
            no(who, release.refusal(who))
        elif unavailable(who, svc.root, NAMES):
            no(who, unavailable(who, svc.root, NAMES))
        elif work_delegation.refusal():
            no(who, work_delegation.refusal())
        elif request_kind == "work" and not work_on():
            no(who, WORK_OFF + " Nothing was sent.")
        elif who not in AGENTS:
            no(who, f"{NAMES.get(who, who)} is not connected to work threads yet, so nothing was put to it.")
        elif files:
            no(who, "Files can't go on a work thread yet, so nothing was put to it.")
        elif not words:
            no(who, "There are no words to send.")
        elif len(body) > BODY_MAX:
            no(who, f"That is longer than one thread message holds ({BODY_MAX} characters), so nothing was sent.")
        else:
            try:
                store = client()
                work = find(conv.get("id"), store)
                opened = None
                if not work:
                    opened = store.open(OWNER, key("owner", note_id), SOURCE, conv.get("id"), _title(words), words, LEAD)
                    work = opened["work"]
                else:
                    mirror(conv.get("id"), words, note_id, svc.scrub)
                store.member(work, LEAD, key("join", work, who), "join", who)
                from .cos_delivery import return_binding
                bind = return_binding(svc.root, conv["id"], note_id, work, who)
                posted = store.post(work, LEAD, key("ask", note_id, who), "ask",
                                    pair[who] if pair else body, target=who, request_kind=request_kind,
                                    **({"bind": bind} if bind else {}))
                paused = _state(store, posted["work"]) != "open"      # this very ask can reach the message limit
                made.append({"request_id": request_id(str(posted["work"]), posted["no"], who), "to": who, "ok": True,
                             "created": posted["created"], "listening": svc.listening(who), "thread": posted["ref"],
                             "paused": paused, **({"attached": attached} if attached else {}),
                             "thread_url": page_url(svc, conv.get("id"))})
            except Refused as exc:
                no(who, (CONCLUDED if _concluded(conv.get("id")) else STOPPED) if exc.code == "closed" else
                   "The work thread refused it (" + exc.code.replace("_", " ") + "). Nothing was sent.")
            except Exception as exc:
                LOG.warning("a thread ask for %s is unconfirmed (%s)", who, type(exc).__name__)
                no(who, "I could not confirm whether it reached the thread. Check the thread before asking again.", None)
    return made


def _concluded(conversation_id):
    try:
        store = client()
        work = find(conversation_id, store)
        return bool(work) and _state(store, work) == "concluded"
    except Exception:
        return False


def lead_concludes(conversation_id, reply, turn_id):
    """A reply from Master Craftsman whose last line proposes a conclusion puts that proposal on the thread. The reply
    itself is left as it is, and nothing here can fail it."""
    from .payment_scrub import scrub
    found = CONCLUSION.fullmatch(_last_line(reply))
    if not found or not conversation_id:
        return None
    try:
        store = client()
        work = find(conversation_id, store)
        if work:
            return store.propose_conclusion(work, LEAD, key("conclude", conversation_id, turn_id), scrub(found[1]))
    except Exception as exc:
        LOG.warning("a proposed conclusion was not recorded (%s)", getattr(exc, "code", type(exc).__name__))
    return None


def conclude(conversation_id, command_id, proposal_no, yes, words, scrub=lambda t: t):
    """The owner confirms, turns down, or writes their own conclusion."""
    from native_coordination.threads import Refused
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    try:
        store.conclude(work, OWNER, key("conclusion", command_id), proposal_no, yes,
                       scrub(words).strip() if words else None)
    except Refused as exc:
        return {"refused": {"closed": "This work is already concluded.",
                            "key_conflict": "That is no longer the proposal on offer.",
                            "invalid": "Write the conclusion first (up to 2,000 characters)."}.get(exc.code, "Not recorded.")}
    return {}


def reopen(conversation_id, command_id, reason, scrub=lambda t: t, root=None):
    from native_coordination.threads import Refused
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    if root and _state(store, work) == "concluded":       # what was still being looked up belonged to the finished task
        for entry in _lookups(root):
            if entry["work"] == str(work):
                _drop_lookup(root, entry["key"])
    try:
        store.reopen(work, OWNER, key("reopen", command_id), scrub(reason or "").strip())
    except Refused as exc:
        return {"refused": "Say why it is reopened." if exc.code == "invalid" else "Not recorded."}
    return {}


LIST_MAX = 200                                  # what the database function returns at most (waiting first, then newest)
PAGE_SIZE = 50
STATES = ("open", "stopped", "concluded")


def listing(questions=()):
    """Every piece of work the owner is on, newest first, with what it came to."""
    out = []
    for w in client().works(OWNER, LIST_MAX):
        out.append({"ref": w["ref"], "title": w["title"], "state": w["state"], "at": w["at"], "needs_owner": w["needs_owner"] or (w["state"] == "open" and w.get("work") in questions),
                    "decision": w["decision"], "conversation": w["source_key"] if w["source_kind"] == SOURCE else None})
    return out


def browse(works, q="", state="", since="", until="", waiting=False, page=1, size=PAGE_SIZE):
    """One page of the owner's work (annex 60A R3, R6). What waits for him is always on the first screen: no search,
    filter or page removes it, and its count is the full count. The counts per state ignore the filters."""
    needle = (q or "").strip().lower()
    state = state if state in STATES else ""
    since, until = (d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d or "") else "" for d in (since, until))

    def wanted(w):
        if state and w["state"] != state:
            return False
        day = (w["at"] or "")[:10]
        if (since and day < since) or (until and day > until):
            return False
        if needle and needle not in f"{w['ref']} {w['title']} {w['decision'] or ''}".lower():
            return False
        return True

    needing = [w for w in works if w["needs_owner"]]
    counts = {"waiting": len(needing), "all": len(works), **{s: sum(1 for w in works if w["state"] == s) for s in STATES}}
    rest = [w for w in works if not w["needs_owner"] and wanted(w)] if not waiting else []
    top = list(needing)                                    # never narrowed by a search or a filter
    size = max(1, min(int(size), 200))
    pages = max(1, -(-len(rest) // size))
    page = max(1, min(int(page), pages))
    return {"waiting": top, "rows": rest[(page - 1) * size: page * size], "counts": counts, "matched": len(top) + len(rest),
            "page": page, "pages": pages, "size": size, "capped": len(works) >= LIST_MAX}


def _row(w):
    return {"ref": w["ref"], "title": w["title"], "state": w["state"], "at": w["at"], "needs_owner": w["needs_owner"],
            "decision": w["decision"], "conversation": w["source_key"] if w["source_kind"] == SOURCE else None,
            "agents": w.get("agents") or [], "unread": w.get("unread") or 0, "pending": w.get("pending") or 0}


def _undefined(exc):
    """The database has not had step 7 installed yet (function does not exist): the page then falls back to the
    200-thread list rather than failing."""
    return getattr(exc, "pgcode", None) == "42883" or "list_page_v1" in str(exc)


def _owner_questions(root):
    """Only open, unanswered asks with a current agent question need an owner reply."""
    waiting, incomplete = set(), False
    if root is None:
        return waiting, incomplete
    try:
        asks = client().pending(OWNER)
    except Exception as exc:
        LOG.warning("pending questions unavailable (%s)", type(exc).__name__)
        return waiting, True
    for ask in asks:
        who = ask["target"]
        if who not in AGENTS or release.refusal(who):
            continue
        current = _inspect_request(root, request_id(ask["work"], ask["no"], who))
        if current is None:
            # Keep verifiable items visible without inventing an owner question.
            incomplete = True
            continue
        _, doc = current
        if not doc or doc["closed"] or not doc.get("needs_you"):
            continue
        req = doc["request"]
        if (req["from"] == LEAD and req["to"] == who and req["conversation_id"] == ask["source_key"]
                and doc["needs_you"]["actor"] == who):
            waiting.add(ask["work"])
    return waiting, incomplete


def page_of(q="", state="", since="", until="", waiting=False, agent="", page=1, size=PAGE_SIZE, root=None):
    """The All work page's data. From the database function when it is installed (no thread limit, unread and approval
    counts, agent filter, message-text search); otherwise from the newest-200 list, with ``full`` false."""
    state = state if state in STATES else ""
    agent = agent if agent in AGENTS else ""
    questions, incomplete = _owner_questions(root)
    extra = {"questions": questions} if questions else {}
    day = lambda d: d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d or "") else None
    size = max(1, min(int(size), 200))
    try:
        first = client().works_page(OWNER, **extra, q=(q or "").strip()[:100], state=state, since=day(since), until=day(until),
                                    waiting=bool(waiting), agent=agent, limit=size, offset=(max(1, int(page)) - 1) * size)
    except Exception as exc:
        if not _undefined(exc):
            raise
        out = browse(listing(questions), q=q, state=state, since=since, until=until, waiting=waiting, page=page, size=size)
        out["questions_incomplete"] = incomplete
        out["full"] = False
        return out
    _WAITING.update(at=time.time(), n=None if incomplete else first["counts"]["waiting"], scope=(installation(), root))
    pages = max(1, -(-first["matched"] // size))
    if int(page) > pages and not waiting:                      # a page past the end: show the last one
        first = client().works_page(OWNER, **extra, q=(q or "").strip()[:100], state=state, since=day(since), until=day(until),
                                    waiting=False, agent=agent, limit=size, offset=(pages - 1) * size)
    return {"waiting": [_row(w) for w in first["waiting"]], "rows": [_row(w) for w in first["rows"]], "counts": first["counts"],
            "matched": len(first["waiting"]) + first["matched"], "page": min(max(1, int(page)), pages), "pages": pages,
            "size": size, "capped": False, "full": True, "questions_incomplete": incomplete}


_WAITING = {"at": 0.0, "n": None}


def waiting_count(max_age=10.0, root=None):
    """Cache the combined question and decision count briefly. Suppress it on read failure."""
    now = time.time()
    if _WAITING.get("scope") == (installation(), root) and _WAITING["n"] is not None and now - _WAITING["at"] < max_age:
        return _WAITING["n"]
    try:
        questions, incomplete = _owner_questions(root)
        if incomplete:
            return None
        extra = {"questions": questions} if questions else {}
        try:
            n = client().works_page(OWNER, limit=1, **extra)["counts"]["waiting"]
        except Exception as exc:
            if not _undefined(exc):
                raise
            n = sum(1 for w in listing(questions) if w["needs_owner"])
    except Exception as exc:
        LOG.warning("waiting count unavailable (%s)", type(exc).__name__)
        return None
    _WAITING.update(at=now, n=n, scope=(installation(), root))
    return n


def _outcome(store, work):
    try:
        return store.outcome(work, OWNER)
    except Exception as exc:                      # the thread is still read if this part of the record is missing
        LOG.warning("outcome unavailable (%s)", type(exc).__name__)
        return {}


def page_url(svc, conversation_id):
    base = getattr(svc, "link_base", None)
    return f"{base}/guild/threads/{conversation_id}" if base else None


def words(made):
    """What the portal says right after an ask: only what is known."""
    lines = []
    for m in made:
        name = NAMES.get(m["to"], m["to"])
        if m.get("ok") is True and m.get("paused"):
            lines.append(f"{name}: on thread {m['thread']}, but the thread is now paused. It goes to {name} only after "
                         "you resume it on the thread page.")
        elif m.get("ok") is True:
            lines.append(f"{name}: on thread {m['thread']}. " + (
                "Its connection is up, so it should collect this within about half a minute." if m.get("listening")
                else "Its connection has not been seen just now; the question waits on the thread until it is.") + (
                " The diff was cut to fit one thread message; the rest is on GitHub." if (m.get("attached") or {}).get("cut")
                else ""))
        else:
            lines.append(f"{name}: {m['error']}")
    url = next((m.get("thread_url") for m in made if m.get("thread_url")), None)
    if url:
        lines.append(f"[Open the work thread]({url})")
    return "\n\n".join(lines)


def guide(conversation_id, said=None):
    """What Master Craftsman is told about this conversation's thread, each turn. ``said``: the owner's message of the turn."""
    from .saved_handoff import DECISION_GUIDE
    text = [DECISION_GUIDE,
            "If Robert answers your offer to ask an agent by explicitly asking one named agent, "
            "use minimoi_agent_ask for that recipient. The portal checks the previous owner question. "
            "If ambiguous, ask which question he means. Never invent or broaden his request."]
    svc = None
    try:
        from . import agent_ask
        svc = agent_ask.service()
        if svc:
            text.append("When this turn began: " + "; ".join(f"{p['name']} is {p['state']}" for p in presence(svc)) + ".")
    except Exception as exc:
        LOG.warning("presence unavailable (%s)", type(exc).__name__)
    text += ["Work threads are on. Asking Codex, Claude Code or Grok (your ask tool, when Robert asks) puts the question straight "
            "on this conversation's work thread: no approval, no send card, do not offer one. The agent reads the whole "
            "thread as it stands when the question is collected, and its answer appears in the thread and in this conversation."]
    from . import escalations
    text += escalations.guide()
    if os.getenv("MINIMOI_ENV") == "staging" and os.getenv("MINIMOI_THREAD_RECHECK") == "1":
        text.append("If the owner writes Reply to Claude Code: or Reply to Codex: with a short answer to a pending "
                    "question, call minimoi_agent_ask for that exact recipient. A short answer alone stays in the thread. "
                    "Suggest the explicit reply format once instead of asking the owner for the same information again.")
    try:
        work = find(conversation_id)
        view = client().read(work, OWNER, 0, 1)["work"] if work else None
        text.append(_career_words(view, said))
        if work:
            text.append(f"This conversation's thread is {view['ref']}." + (
                " It is stopped: nothing can be asked until Robert resumes it on the thread page."
                if view["state"] == "stopped" else
                " It is concluded: nothing more goes on it until Robert reopens it."
                if view["state"] == "concluded" else
                " You lead it. Once the answers on it settle what Robert asked, end your reply with one line, exactly: "
                "PROPOSE CONCLUSION: <one sentence with the reason>. It is only a proposal; Robert confirms or changes it on "
                "the thread page. Do not propose one before an agent has answered."))
            if career_rules.block(view.get("domain")):
                text.append(career_rules.block(view.get("domain")))
            from . import work_delegation, work_next_steps
            text.append("Where an ask on it stands (handed over, picked up, answered) can change while you write, so it is not in this "
                        f"text. Before you say it, call minimoi_work_threads with thread {view['ref']} in this turn and say what it "
                        "returns. If you can't, say that you haven't looked.")
            text.append("What the owner types here is added to the thread, but an agent that already has its question is not asked "
                        "again for it. If he changes what an open ask asked, tell him how it gets there: “Tell Claude Code to …” "
                        "here, with that agent's name, or Correct on the thread page.")
            text += [f"The ask in message {a['no']} to {NAMES.get(a['target'], a['target'])}: {a['words']}. Say exactly that; do not say "
                     "that the agent has it or that its answer is pending."
                     for a in (work_delegation.asks(svc.root, client(), work, LEAD) if svc and view["state"] == "open" else ())
                     if a["not_sent"] and a["no"] > (client().outcome(work, LEAD).get("reopened_no") or 0)]
            text += [f"The assignment in message {p['assignment']} waits for you: {work_next_steps.waiting(p)}. Nothing more is "
                     "queued. Read that message, then ask again in your own words or tell the owner what you need. What a report "
                     "proposes is a proposal, not an instruction."
                     for p in work_next_steps.plans(client(), work, LEAD) if p["for_lead"]]
    except Exception as exc:
        LOG.warning("thread guide unavailable (%s)", type(exc).__name__)
    return "\n".join(text)


# ── to the Mac and back ──
def _all(store, work):
    view = store.read(work, LEAD, 0, 200)
    messages = list(view["messages"])
    while view["messages"] and view["next"] < view["work"]["head"]:
        view = store.read(work, LEAD, view["next"], 200)
        messages += view["messages"]
    return view["work"], messages


def transcript(work, messages):
    out = [f"Work thread {work['ref']}: {work['title']}", ""]
    for m in messages:
        to = f" to {NAMES.get(m['target'], m['target'])}" if m.get("target") else ""
        reply = f", replying to {m['reply_no']}" if m.get("reply_no") else ""
        mark = MARKS.get(m.get("origin"))
        reply += f", {mark['said']}" if mark else ""
        reply += ", may change files" if m.get("request_kind") == "work" else ""
        out += [f"[{m['no']}] {NAMES.get(m['author'], m['author']) if m['author'] != OWNER else 'The owner'} "
                f"({m['kind']}{to}{reply}):", m["body"], ""]
    return "\n".join(out)


def newest(work, messages, asked):
    """(the thread, whole when one attachment holds it, else message ``asked`` and as many of the newest messages as fit, with a line that says what is left out;
    whether it is whole), or None when not even that fits. No message is cut."""
    whole = transcript(work, messages)
    if len(whole.encode("utf-8")) <= ATTACHMENT_MAX:
        return whole, True
    kept, text = {asked}, None
    for m in reversed(messages):
        some = [x for x in messages if x["no"] in kept | {m["no"]}]
        first, *rest = transcript(work, some).split("\n", 1)
        tried = f"{first}\n[This thread is longer than one attachment. {len(messages) - len(some)} older messages are left out; these are the newest, and message {asked}.]\n" + "".join(rest)
        if len(tried.encode("utf-8")) > ATTACHMENT_MAX:
            break
        kept, text = kept | {m["no"]}, tried
    return None if text is None else (text, False)


# Explicit short replies only. A bare answer or a model-supplied recipient
# cannot authorize a handoff. Keep this route separate from a fresh ask.
REPLY = re.compile(
    r"(?i)(?:please )?reply to (?P<name>claude code|codex)"
    r"(?: on the same (?:(?P<label>[a-z0-9-]+) )?work thread)?(?: with my exact answer)?: "
    r"(?P<answer>[\w][\w ,'-]{0,159}[.!]?)")


def _current(root, rid):
    """Follow only event-bound thread continuations, including after a late parent result."""
    from .handoff_continuity import reply_id
    doc = ar.load(root, rid, strict=True)
    for _ in range(33):
        if not doc:
            return rid, None
        r = doc["request"]
        if not isinstance(r.get("attachment"), dict) or _served(doc) is None:
            raise ValueError("invalid thread attachment")
        for event in reversed(doc["events"]):
            if event["kind"] != "needs_you" or event["actor"] != r["to"]:
                continue
            child = reply_id(rid, event["event_id"], r["to"])
            linked = ar.load(root, child, strict=True)
            if not linked:
                # Never resolve the latest question with an earlier reply.
                return rid, doc
            req = linked["request"]
            if (req["from"] != LEAD or req["to"] != r["to"] or req["origin"] != "owner_message_via_mc"
                    or req["conversation_id"] != r["conversation_id"] or _served(linked) is None):
                raise ValueError("invalid thread reply")
            rid, doc = child, linked
            break
        else:
            return rid, doc
    raise ValueError("thread reply depth exceeded")


def _continue_text(rid, event):
    return f"Continue the original assignment using the owner's reply to {rid}, question {event}."


def thread_reply(svc, reader, cid, turn, text, to, *, record):
    """Bind the kept owner instruction to a single, already displayed question."""
    from .handoff_continuity import current_question, enabled as allowed, exact, reply_id, require
    match = REPLY.fullmatch(text)
    require(os.getenv("MINIMOI_ENV") == "staging" and match and allowed() and enabled() and os.getenv("MINIMOI_THREAD_RECHECK") == "1")
    who = match["name"].lower().replace(" ", "-")
    require(list(to) == [who] and not release.refusal(who) and not _keep_here(text))
    require(not re.search(r"(?i)\b(?:codex|claude|grok|send|ask|tell|file|files|attach|forward|private|confidential|if|unless|instead|cancel|stop)\b", match["answer"]))
    require(exact(text) == svc.scrub(text))
    store = client()
    work = find(cid, store)
    require(work and _state(store, work) == "open")
    asks = [a for a in store.pending(LEAD) if a["work"] == str(work) and a["target"] == who]
    require(len(asks) == 1)
    ask = asks[0]
    if match["label"]:
        require(match["label"].lower() in re.findall(r"[a-z0-9-]+", ask["body"].lower()))
    rid, doc = _current(svc.root, request_id(work, ask["no"], who))
    require(doc and doc["needs_you"] and _served(doc) is not None)
    event = doc["needs_you"]["event_id"]
    require(current_question(svc.root, cid, rid, event)["to"] == who)
    rows = reader(cid, turn, 0)
    require(any(row.get("who") == who.replace("-", "_") and row.get("request_id") == f"reqnu-{rid}-{event}" and row.get("record_mode") == "on_record"
                and row.get("author_kind") == "agent" for row in rows))
    if not record:
        return
    owner = mirror(cid, text, turn, svc.scrub)
    require(owner and str(owner["work"]) == str(work))
    # A durable lead-authored link. The dispatch loop still enforces listener
    # availability, Stop, cap, current question and the full input revision.
    from . import work_delegation
    marker = work_delegation.clarified(store, work, key("continue", rid, event), ask["no"],
                                       _continue_text(rid, event) + f" See owner message {owner['no']}.")
    return dict(request_id=reply_id(rid, event, who), to=who, ok=True, thread=marker["ref"],
                owner_no=owner["no"], created=marker["created"], listening=svc.listening(who), paused=_state(store, work) != "open",
                thread_url=page_url(svc, cid))


UNVERIFIED = "I cannot verify this request's reply chain. Check the handoff before retrying."


def _inspect_request(root, rid):
    """None means unreadable. A valid (rid, None) means no request was sent yet."""
    try:
        return _current(root, rid)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        LOG.warning("cannot verify thread handoff (%s)", type(exc).__name__)
        return None


def dispatch(root, svc=None):
    """Hand each waiting ask to the ledger the Mac collects from: one at a time per agent, and only while its connection
    is seen, so the thread it reads is as fresh as it can be."""
    from .agent_ask import AskService
    svc = svc or AskService(root)
    store = client()
    from . import work_delegation
    asks = work_delegation.to_send(store) if work_delegation.on() else store.pending(LEAD)
    docs, busy = {}, set()
    for a in asks:
        to = a["target"]
        current = _inspect_request(root, request_id(a["work"], a["no"], to))
        if current is None:
            busy.add(to)  # We cannot rule out an existing in-flight request to this agent.
            continue
        docs[(a["work"], a["no"])] = current[1]
        if _open(current[1]):
            busy.add(to)
    blocked = _pending_mirrors(root)
    sent = []
    for a in asks:
        if a["source_key"] in blocked:
            continue
        to = a["target"]
        if to in busy:
            continue
        doc = docs[(a["work"], a["no"])]
        if (doc and not doc["needs_you"]) or release.refusal(to) or to not in AGENTS or not svc.listening(to):
            continue
        try:
            rid = _hand_over(root, store, a, waiting=doc)
        except Exception as exc:                  # this ask waits; the others still go
            LOG.warning("a thread ask could not be handed over (%s)", type(exc).__name__)
            continue
        if rid:
            busy.add(to)
            sent.append(rid)
    return sent


def _open(doc):
    """The agent still owes this request its report, and has not stopped to ask something first."""
    return bool(doc) and doc["closed"] is None and not doc["needs_you"]


def _mark(messages, no):
    """The mark of an ask, or None for the owner's words. An ask for a corrected report (made until section 14.1) replies to an
    answer; it keeps the mark of the ask that answer was for."""
    by_no = {m["no"]: m for m in messages}
    for _ in range(len(by_no)):
        m = by_no.get(no)
        if not m or m.get("origin"):
            return MARKS.get(m["origin"]) if m else None
        answer = by_no.get(m["reply_no"]) if m["author"] == LEAD and m["reply_no"] else None
        if not answer or answer["kind"] != "answer":
            return None
        no = answer["reply_no"]
    return None


def _kind(messages, no):
    """What the ask at this number is: "work" or "ask". Read from the record's own column. An ask that corrects another, or asks
    again for its report, points back to it and is of the same kind."""
    by_no = {m["no"]: m for m in messages}
    for _ in range(len(by_no)):
        m = by_no.get(no)
        if not m or m.get("request_kind"):
            return m["request_kind"] if m else "ask"
        no = m["reply_no"]
        if not no or m["kind"] not in ("ask", "answer"):
            return "ask"
    return "ask"


def _hand_over(root, store, a, *, waiting=None):
    to = a["target"]
    work, messages = _all(store, a["work"])
    if work["state"] != "open":                   # stopped since the pending list was read
        return None
    if a["no"] <= store.outcome(a["work"], LEAD)["reopened_no"]:     # concluded and reopened since then
        return None
    kind = _kind(messages, a["no"])
    if kind == "work" and not work_on():          # switched off since: it waits here, and never goes out as something else
        return None
    rid = request_id(a["work"], a["no"], to)
    if waiting:
        from .handoff_continuity import current_question, enabled as allowed, reply_id
        if (os.getenv("MINIMOI_ENV") != "staging" or not allowed()
                or os.getenv("MINIMOI_THREAD_RECHECK") != "1"):
            return None
        parent = waiting["request"]["request_id"]
        event = waiting["needs_you"]["event_id"]
        prefix = _continue_text(parent, event) + " See owner message "
        links = [m for m in messages if m["kind"] == "note" and m["author"] == LEAD
                 and m["reply_no"] == a["no"] and m["body"].startswith(prefix)]
        if len(links) != 1:
            return None
        link = links[0]
        owners = [m for m in messages if m["author"] == OWNER and m["kind"] == "note"
                  and a["no"] < m["no"] < link["no"] and link["body"] == prefix + str(m["no"]) + "."]
        match = REPLY.fullmatch(owners[0]["body"]) if len(owners) == 1 else None
        if not match or match["name"].lower().replace(" ", "-") != to:
            return None
        rid = reply_id(parent, event, to)
        a = dict(a, body=link["body"] + " Read the original question and the linked owner's answer. "
                 "Return the final answer, not an acknowledgment. No new permissions.")
    found = newest(work, messages, a["no"])
    if found is None:
        store.post(a["work"], LEAD, key("too-long", rid), "note",
                   f"{TOO_LONG} {NAMES[to]} whole, so message {a['no']} was not sent. Nothing was cut.")
        return None
    text, whole = found
    mark = _mark(messages, a["no"])
    head = f"Work thread {work['ref']}. Master Craftsman asks you, at message {a['no']}{mark['head'] if mark else ''}:\n\n"
    if waiting and mark:                          # the owner's answer is his, though he did not write the ask
        head = (f"Work thread {work['ref']}. The owner answered your question about message {a['no']}, which Master Craftsman "
                f"asked, {mark['said']}. It is still the same request:\n\n")
    tail = ("\n\n" f"The {'whole thread' if whole else 'newest part of the thread, with this question,'} up to message {work['head']} is attached. Read it before you answer: it may hold "
              "later words from the owner: a correction to this question counts, but a separate later question is put to "
              f"you on its own and is not part of this one. {'Do the work asked for' if kind == 'work' else 'Answer the question'} at message {a['no']}. {MAY_WORK if kind == 'work' else ONLY_ANSWER}\n"
              "If the owner asked for a pull request to be merged, do not merge it. End your report with one line, "
              "exactly: PROPOSE MERGE <owner/repo>#<number> at <full 40-character commit> into <branch>. If you cannot "
              "read the commit, end with only PROPOSE MERGE <owner/repo>#<number> and it will be looked up. Only the "
              "owner can approve it.\n"
              "If the task needs money spent, or anything published or sent to someone outside this work, do not do it. "
              "End your report with one line: PROPOSE SPEND: <amount, to whom, for what> or PROPOSE PUBLISH: <where, and "
              "exactly what>. The owner decides and does it themselves.")
    from . import work_next_steps
    if work_next_steps.part_of(work_next_steps.known(store, a["work"], LEAD), a["no"]):
        tail += work_next_steps.TOLD
    rules = career_rules.block(work.get("domain"))          # a record before step 15 names none, and has no career thread
    tail += f"\n\n{rules}" if rules else ""
    question, room = a["body"], ar.ACTION_MAX - len(head) - len(tail)
    if len(question) > room:
        cut = f"\n[cut here: the whole question is message {a['no']} in the attached thread]"
        question = question[:room - len(cut)] + cut
    notice = head + question + tail
    from contextlib import nullcontext
    from core.agent_requests import ledger
    # Serialize the final question check and child creation with any arriving
    # parent result, cancellation or replacement question.
    with ledger._request_lock(root, parent) if waiting else nullcontext():
        if waiting:
            if current_question(root, a["source_key"], parent, event)["to"] != to or ar.load(root, rid):
                return None
        ar.create_request(root, request_id=rid, frm=LEAD, to=to, action=notice.strip(),
                          conversation_id=a["source_key"], thread=work["ref"], kind=kind,
                          # A continuation carries the owner's answer to the agent's question: his words, whoever asked first.
                          origin=mark["origin"] if mark and not waiting else "owner_message_via_mc",
                          attachment={"name": f"thread-{work['ref']}-to-{work['head']}.txt", "text": text})
    return rid


def _attachment_name(request):
    attachment = request.get("attachment")
    if attachment is None:
        return ""
    if isinstance(attachment, dict) and isinstance(attachment.get("name"), str):
        return attachment["name"]
    return None  # malformed, cannot rule out a thread


def _served(doc):
    """The last message number that went with this request, from its own attachment."""
    found = re.search(r"-to-(\d+)\.txt$", (_attachment_name(doc["request"]) or ""))
    return int(found.group(1)) if found else None


def _last_line(text):
    """The last line that has words. Backticks or asterisks directly around a whole proposal are taken off."""
    lines = [x.strip() for x in (text or "").split("\n") if x.strip()]
    line = lines[-1] if lines else ""
    wrapped = re.fullmatch(r"([`*]+)(PROPOSE .*?)\1", line)
    return wrapped[2] if wrapped else line


def proposal_in(text):
    """The target an agent's report proposes, or None. Only the last line that has words counts."""
    found = PROPOSAL.fullmatch(_last_line(text))
    return f"{found[1]}#{found[2]}@{found[3]}>{found[4]}" if found else None


def lookup_in(text):
    """(repository, number, stated branch or '') when the last line proposes a merge without naming the commit."""
    found = LOOKUP.fullmatch(_last_line(text))
    return (found[1], int(found[2]), found[3] or "") if found else None


def manual_in(text):
    """('spend' or 'publish', what it would take) when the last line proposes one of those."""
    found = MANUAL.fullmatch(_last_line(text))
    return (found[1].lower(), found[2].strip()) if found else None


def _lookup_dir(root):
    return os.path.join(root, "merge-lookups")


def _lookups(root):
    """Proposals waiting for their commit, oldest first; ones over an hour old are dropped."""
    out = []
    try:
        names = os.listdir(_lookup_dir(root))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(_lookup_dir(root), name)
        try:
            with open(path, encoding="utf-8") as saved:
                entry = json.load(saved)
            if entry["failed"] and time.time() - entry["at"] > LOOKUP_KEPT_S:
                os.unlink(path)
                continue
            out.append(entry)
        except (OSError, ValueError, KeyError, TypeError):
            LOG.warning("a waiting proposal cannot be read")
    return sorted(out, key=lambda e: e["at"])


def _save_lookup(root, entry):
    os.makedirs(_lookup_dir(root), exist_ok=True)
    path = os.path.join(_lookup_dir(root), entry["key"] + ".json")
    with open(path + ".new", "w", encoding="utf-8") as out:
        json.dump(entry, out)
    os.replace(path + ".new", path)


def _drop_lookup(root, lookup_key):
    try:
        os.unlink(os.path.join(_lookup_dir(root), lookup_key + ".json"))
    except OSError:
        pass


def _ask_lookup(root, work, who, rid, found, asked):
    repo, number, branch = found
    waiting = _lookups(root)
    if any(e["key"] == rid for e in waiting):
        return
    full = sum(e["work"] == str(work) and not e["failed"] for e in waiting) >= LOOKUPS_PER_WORK
    _save_lookup(root, {"key": rid, "work": str(work), "asked": asked, "who": who, "repo": repo, "number": number, "branch": branch,
                        "at": time.time(), "failed": "Too many were already waiting on this thread." if full else ""})


def lookup_next(root):
    """The oldest proposal whose commit the runner should read now."""
    if release.restricted():
        return None
    for e in _lookups(root):
        if e["failed"]:
            continue
        try:
            state = _state(client(), e["work"])
            if state != "open":                          # stopped: held until resumed. Concluded: over
                if state == "concluded":
                    _drop_lookup(root, e["key"])
                continue
        except Exception as exc:
            LOG.warning("a waiting proposal is kept back until its work can be read (%s)", type(exc).__name__)
            continue
        return {"key": e["key"], "repo": e["repo"], "number": e["number"]}
    return None


def lookup_result(root, lookup_key, commit, branch, detail):
    """What the runner read on GitHub becomes the proposal, in the agent's name; a failure is shown on the thread page."""
    from native_coordination.threads import Refused
    from .payment_scrub import scrub
    entry = next((e for e in _lookups(root) if e["key"] == lookup_key), None)
    if not entry:
        return False
    why = ""
    if not commit:
        why = scrub(detail)[:200] or "It could not be read."
    elif entry["branch"] and entry["branch"] != branch:
        why = f"It points at {branch}, not {entry['branch']} as {NAMES[entry['who']]} said."
    else:
        target = f"{entry['repo']}#{entry['number']}@{commit}>{branch}"
        if not proposal_in(f"PROPOSE MERGE {entry['repo']}#{entry['number']} at {commit} into {branch}"):
            why = "What GitHub returned could not be used."
        else:
            try:
                client().propose_looked_up(entry["work"], entry["who"], key("propose", lookup_key), target,
                                           entry.get("asked", 0))        # nothing comes of it after a reopening
            except Refused as exc:
                if exc.code == "closed":
                    if _state(client(), entry["work"]) != "concluded":
                        return True                        # stopped: keep it, and read it again after the resume
                why = {"closed": "The work was concluded.", "answered": "That merge is already settled elsewhere.",
                       "invalid": "Too many proposals are open on this thread."}.get(exc.code, "Not recorded.")
    if why:
        _save_lookup(root, {**entry, "failed": why, "at": time.time()})
    else:
        _drop_lookup(root, lookup_key)
    return True


def _propose(root, store, work, who, rid, text, asked):
    from native_coordination.threads import Refused
    target = proposal_in(text)
    if manual_in(text):
        try:
            store.propose_manual(work, who, key("propose", rid), *manual_in(text))
        except Exception as exc:
            LOG.warning("a proposal was not recorded (%s)", exc.code if isinstance(exc, Refused) else type(exc).__name__)
    if not target and lookup_in(text):
        try:
            _ask_lookup(root, work, who, rid, lookup_in(text), asked)
        except OSError as exc:
            LOG.warning("a proposal could not be kept for lookup (%s)", type(exc).__name__)
    if target:
        try:
            store.propose(work, who, key("propose", rid), target)
        except Exception as exc:                  # whatever is wrong with a proposal, the answer still goes on the thread
            LOG.warning("a proposal was not recorded (%s)", exc.code if isinstance(exc, Refused) else type(exc).__name__)


def _handoffs(root, store, scrub):
    """Put each closing handoff an agent's session left (a progress report on a thread's request that starts with ``ar.HANDOFF_HEAD``, specs/mm13-path2.md section 7)
    on that thread as the agent's own note. It answers nothing and asks nothing. A second pass posts nothing twice: the note's key is the report."""
    for doc in ar.sent_by(root, LEAD, changed_since=time.time() - HANDOFF_DAYS * 86400):
        request, thread = doc["request"], ar.thread_of(doc["request"])
        for e in doc["events"] if thread else ():
            if e["kind"] != "progress" or e.get("actor") != request["to"] or not e["text"].startswith(ar.HANDOFF_HEAD):
                continue
            done = os.path.join(root, "requests", request["request_id"], f"handoff-{e['event_id']}.posted")
            if os.path.exists(done):
                continue
            try:
                work = find(request["conversation_id"], store)
                if not work or store.read(work, LEAD, 0, 1)["work"]["ref"] != thread:
                    continue
                try:
                    store.post(work, request["to"], key("handoff", request["request_id"], e["event_id"]), "note", _clip(scrub(e["text"])))
                except Exception as exc:
                    if getattr(exc, "code", None) != "closed":  # a stopped or concluded thread takes no more notes: it stays on the request
                        raise
                os.close(os.open(done, os.O_WRONLY | os.O_CREAT, 0o600))
            except Exception as exc:
                LOG.warning("a closing handoff was not posted (%s)", type(exc).__name__)


LATER = "Not in the answer: "


def _say_later(store, a, rid, served):
    """The owner typed something after the agent had read the thread: the record says so, once, just before the answer.
    Nobody is asked again for it. Whether his words change what was asked is not for the platform to guess, and a guess
    costs an agent's turn (specs/mm13-path2.md section 14.1). Words that went to an agent themselves are not named."""
    from native_coordination.threads import Refused
    messages = _all(store, a["work"])[1]
    later = [m["no"] for m in messages if m["author"] == OWNER and m["kind"] == "note" and m["no"] > served
             and not REPLY.fullmatch(m["body"])
             and not any(q["kind"] == "ask" and q["no"] > m["no"] and q["body"].startswith(m["body"]) for q in messages)]
    if not later:
        return
    name = NAMES[a["target"]]
    try:
        store.post(a["work"], LEAD, key("later", rid), "note",
                   f"{LATER}message{'s' if len(later) > 1 else ''} {', '.join(map(str, later))} of the owner, typed after {name} had "
                   f"read the thread up to message {served}. {name} was not asked again. If that changes what message {a['no']} "
                   f"asked, the owner asks once more, for example in the chat: Tell {name} to …", reply_no=a["no"])
    except Refused as exc:
        if exc.code != "key_conflict":               # already said on an earlier pass, before he typed more
            raise


def collect(root, scrub=None):
    """Post each report that has come back as the agent's answer to its ask. A question back is added as the agent's
    note and leaves the ask open for the report. Reports are scrubbed like any other words the portal keeps (the next
    agent reads them). Repeating it posts nothing twice."""
    if scrub is None:
        from .payment_scrub import scrub
    store = client()
    _handoffs(root, store, scrub)
    blocked = _pending_mirrors(root, retry=True)
    posted = []
    for a in store.pending(LEAD):
        if a["source_key"] in blocked:
            continue
        rid = request_id(a["work"], a["no"], a["target"])
        try:
            rid, doc = _current(root, rid)
            if not doc:
                continue
            picked_up = any(e["kind"] in ("receipt", "result", "needs_you") for e in doc["events"])
            if picked_up and _served(doc):                # before the answer: once answered it is no longer pending
                store.ack(a["work"], a["target"], _served(doc))
            result = next((e for e in reversed(doc["events"]) if e["kind"] == "result"), None)
            if result or doc["closed"] == "cancelled":
                body = scrub(result["text"]) if result else (
                    f"Withdrawn before it was answered. These are not {NAMES[a['target']]}'s words.")
                answer = _clip(body.strip() or "(empty report)")
                if result:
                    _say_later(store, a, rid, _served(doc))
                    _propose(root, store, a["work"], a["target"], rid, body, a["no"])
                store.post(a["work"], a["target"], key("answer", rid), "answer", answer, reply_no=a["no"])
            elif doc["needs_you"]:
                asked = doc["needs_you"]
                from . import work_delegation
                work_delegation.question(store, a, key("needs", rid, asked["event_id"]),
                                         _clip(f"About message {a['no']}, I need something first:\n" + scrub(asked["text"])))
            else:
                continue
            posted.append(rid)
        except Exception as exc:
            LOG.warning("a thread report was not posted (%s)", type(exc).__name__)
    return posted


def tick(root, *, send):
    """From the Mac's sync: collect first, so a freed agent gets its next ask in the same pass."""
    if not root or not enabled():
        return
    try:
        collect(root)
        from . import work_delegation
        if work_delegation.on():
            work_delegation.follow(root)
        from . import work_next_steps
        if work_next_steps.on():                   # before the hand-over, so a next step goes out in the same pass
            try:
                work_next_steps.advance(client(), _pending_mirrors(root))
            except Exception as exc:               # the asks already on a thread still go
                LOG.warning("next steps were not looked at (%s)", type(exc).__name__)
        if send and halt.reason() is None:        # a stop: no ask goes out; what comes back is still collected
            dispatch(root)
    except Exception as exc:
        LOG.warning("work thread pass failed (%s)", type(exc).__name__)


# ── Stop ──
def _unanswered(messages, since=0):
    answered = {m["reply_no"] for m in messages if m["kind"] == "answer"}
    return [m for m in messages if m["kind"] == "ask" and m["no"] not in answered and m["no"] > since]


def _collected(root, rid):
    """The Mac has taken this request, so it can no longer be held back."""
    from core.supervision.relay import Relay
    return Relay(root).relayed(rid)


def _state(store, work):
    return store.read(work, OWNER, 0, 1)["work"]["state"]


def is_thread_request(root, rid):
    doc = ar.load(root, rid)
    return bool(doc) and (_attachment_name(doc["request"]) or "").startswith("thread-")


def read_outcomes(requests, outcomes):
    """Fill ``outcomes`` for one scan of chat_held with one database read, however many threads the requests are on: each
    read is a new connection, and one by one they held up every turn by 15 to 28 seconds. Never keep ``outcomes`` for a
    later scan: a thread can be resumed at any time. When the read fails nothing is filled in, and chat_held reads each
    conversation by itself, so one that can't be read holds back only its own reports."""
    cids = {r.get("conversation_id") for r in requests if (_attachment_name(r) or "").startswith("thread-")}
    cids = sorted(c for c in cids if c and isinstance(c, str) and c not in outcomes)
    if not cids:
        return
    try:
        outcomes.update(client().outcomes(OWNER, SOURCE, cids))
    except Exception as exc:
        LOG.warning("thread outcomes are read one by one (%s)", type(exc).__name__)


def chat_held(request, outcomes=None):
    """Keep native reports private until Resume. Only share outcomes within one scan; read_outcomes fills them for many."""
    name = _attachment_name(request)
    if name is None:
        return True
    if not name.startswith("thread-"):
        return False
    cid = request.get("conversation_id")
    if outcomes is None:
        outcomes = {}
    if cid not in outcomes:
        try:
            store = client()
            if hasattr(store, "outcomes"):          # one connection instead of two
                outcomes[cid] = store.outcomes(OWNER, SOURCE, [cid]).get(cid)
            else:                                   # a coordination package from before outcomes()
                work = find(cid, store)
                outcomes[cid] = store.outcome(work, OWNER) if work else None
        except Exception as exc:
            LOG.warning("thread chat delivery deferred (%s)", type(exc).__name__)
            outcomes[cid] = None
    out = outcomes[cid]
    if not out or out.get("state") != "open":
        return True
    served = _served({"request": request})
    return served is None or served < out["reopened_no"]


def held_back(doc):
    """For the relay: a thread question whose work is not open stays on the server. When that can't be told, it stays."""
    request = doc["request"]
    name = _attachment_name(request)
    if name is None:
        return True
    if not name.startswith("thread-") or not enabled():
        return False
    try:
        store = client()
        work = find(request.get("conversation_id"), store)
        if not work:
            return False
        out = store.outcome(work, OWNER)
        served = _served(doc)
        return out["state"] != "open" or (served is not None and served < out["reopened_no"])
    except Exception as exc:
        LOG.warning("a thread question is kept back until its state can be read (%s)", type(exc).__name__)
        return True


def stop(svc, conversation_id, command_id):
    """Nothing new is asked, and the relay keeps back what the Mac has not collected. What an agent already has can't be
    recalled; its report is kept until the work is resumed. Nothing is cancelled, so nothing is lost."""
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    store.stop(work, OWNER, key("stop", command_id))
    view_, messages = _all(store, work)
    held, running, unknown = [], [], []
    for m in _unanswered(messages, _outcome(store, work).get("reopened_no", 0)):
        rid = request_id(view_["id"], m["no"], m["target"])
        current = _inspect_request(svc.root, rid)
        if current is None:
            unknown.append(NAMES[m["target"]])
            continue
        rid, doc = current
        if doc and doc["closed"] is not None:
            continue
        (running if doc and _collected(svc.root, rid) else held).append(NAMES[m["target"]])
    return {"state": view_["state"], "held": held, "running": running, "unknown": unknown}


def resume(conversation_id, command_id):
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    store.resume(work, OWNER, key("resume", command_id))
    return {"state": _state(store, work)}


# ── the guard ──
def _runner_mark(root):
    return os.path.join(root, "merge-runner.seen")


def runner_ready(root):
    """The program that would carry out a merge has asked for work just now. Without it there is nothing to approve."""
    try:
        return not release.restricted() and time.time() - os.path.getmtime(_runner_mark(root)) < RUNNER_SEEN_S
    except OSError:
        return False


def heard_from_sync(root):
    """The Mac's staging sync has just called in. That is all it takes for it to show as connected."""
    mark = os.path.join(root, "mac-sync.seen")
    try:
        with open(mark, "a"):
            os.utime(mark, None)
    except OSError:
        pass


def programs(root):
    """The programs on the owner's Mac that are not agents: heard from lately, or since when not."""
    out = []
    for name, mark in (("Mac sync", os.path.join(root, "mac-sync.seen")), ("Merge runner", _runner_mark(root))):
        try:
            seen = os.path.getmtime(mark)
        except OSError:
            state = "not connected, never seen"
        else:
            state = ("connected" if time.time() - seen < RUNNER_SEEN_S else
                     "not connected since " + time.strftime("%H:%M UTC", time.gmtime(seen)))
        if name == "Merge runner" and release.restricted():
            state = "disabled for staging 1.3"
        out.append({"name": name, "state": state})
    return out


def effect_claim(root):
    if release.restricted() or halt.reason(seat=(EXECUTOR,)) is not None:
        return None
    effect = client().claim(EXECUTOR)
    with open(_runner_mark(root), "a"):           # only a runner the record accepts counts as connected
        os.utime(_runner_mark(root), None)
    return effect


def _stopped(work):
    """The thread is known by its id and by the reference the owner sees; the second is looked up only where stops are on."""
    if not os.environ.get(halt.FILE):
        return False
    ref = client().read(work, OWNER, limit=1)["work"]["ref"]
    return halt.reason(work=(work, ref), seat=(EXECUTOR,)) is not None


def effect_start(work, proposal_no, approval_no, execution, target):
    if release.restricted() or _stopped(work):    # asked at the last moment before it goes out
        return False
    return client().start(work, EXECUTOR, proposal_no, approval_no, execution, target)


def effect_result(work, proposal_no, execution, outcome, detail):
    from .payment_scrub import scrub
    return client().finish(work, EXECUTOR, proposal_no, execution, outcome, scrub(detail)[:500])


def decide(svc, conversation_id, command_id, proposal_no, digest, yes):
    """The owner's yes or no to one proposal, as he saw it. A refusal comes back as words."""
    from native_coordination.threads import Refused
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    manual = any(e["no"] == proposal_no and e.get("kind", "merge") != "merge" for e in _effects(store, work))
    if yes and manual:                            # their own record that they did it; nothing is carried out here
        try:
            store.done_by_owner(work, OWNER, key("decide", command_id), proposal_no, digest)
        except Refused as exc:
            return {"refused": {"key_conflict": "That is not the proposal you were shown.",
                                "answered": "That proposal has already been settled."}.get(exc.code, "Not recorded.")}
        return {}
    if yes and release.restricted():
        return {"refused": "Merge execution is disabled for staging 1.3."}
    if yes and not runner_ready(svc.root):
        return {"refused": "Nothing can carry this out yet: the merge runner is not connected."}
    try:
        store.decide(work, OWNER, key("decide", command_id), proposal_no, digest, yes)
    except Refused as exc:
        return {"refused": {"not_enabled": "It would merge into main, which releases to production. Do that yourself.",
                            "closed": STOPPED, "key_conflict": "That is not the proposal you were shown.",
                            "answered": "That proposal has already been settled."}.get(exc.code, "Not recorded.")}
    return {}


def _effects(store, work):
    out = []
    try:
        found = store.effects(work, OWNER)
    except Exception as exc:                      # the thread is still read if the guard's part of the record is missing
        LOG.warning("proposals unavailable (%s)", type(exc).__name__)
        return out
    for e in found:
        if e.get("kind", "merge") != "merge":
            out.append({"no": e["no"], "digest": e["digest"], "state": e["state"], "kind": e["kind"], "what": e["target"],
                        "by": NAMES.get(e["proposed_by"], e["proposed_by"])})
            continue
        repo, rest = e["target"].split("#", 1)
        number, rest = rest.split("@", 1)
        sha, branch = rest.split(">", 1)
        out.append({"no": e["no"], "digest": e["digest"], "state": e["state"], "kind": "merge", "repo": repo, "number": int(number),
                    "commit": sha, "branch": branch, "by": NAMES.get(e["proposed_by"], e["proposed_by"]),
                    "expires_at": e["expires_at"], "releases": branch in NEVER_INTO,
                    "url": f"https://github.com/{repo}/pull/{number}",
                    "commit_url": f"https://github.com/{repo}/commit/{sha}"})
    return out


def _held(svc, work, messages, since=0):
    """What each unanswered ask is doing while the work is stopped."""
    out = []
    for m in _unanswered(messages, since):
        rid = request_id(work["id"], m["no"], m["target"])
        current = _inspect_request(svc.root, rid)
        name = NAMES[m["target"]]
        if current is None:
            out.append({"no": m["no"], "to": m["target"], "name": name, "state": UNVERIFIED})
            continue
        rid, doc = current
        state = ("held, not sent" if not doc else
                 "withdrawn" if doc["closed"] == "cancelled" else
                 "answered; the answer is held until you resume" if doc["closed"] else
                 f"already with {name} and can't be recalled; its answer will be held until you resume"
                 if _collected(svc.root, rid) else "not collected yet; held until you resume")
        out.append({"no": m["no"], "to": m["target"], "name": name, "state": state})
    return out


# ── what the thread page shows ──
def presence(svc, asks=()):
    """Connected, answering, or not connected and since when. A stale or failing connection stops marking itself, so it
    shows as not connected."""
    out = []
    answering = set()
    for a in asks:
        current = _inspect_request(svc.root, request_id(a["work"], a["no"], a["target"]))
        if current and _open(current[1]) and current[1]["stage"] in ("acknowledged", "working"):
            answering.add(a["target"])
    from .agent_availability import unavailable
    gone = unavailable(svc.root)
    for who in AGENTS:
        age = ar.armed_age(svc.root, who)
        if release.refusal(who):
            state = "disabled for staging 1.3"
        elif who in gone:                      # F4: recorded as unable to take work, whatever its connection shows
            state = f"cannot take work until {gone[who][0]} ({gone[who][1]})"
        elif svc.listening(who):
            state = "answering a question" if who in answering else "connected"
        elif age is None:
            state = "not connected, never seen"
        else:
            state = "not connected since " + time.strftime("%H:%M UTC", time.gmtime(time.time() - age))
        out.append({"participant": who, "name": NAMES[who], "state": state})
    return out


class ThreadReader:
    """The record as Master Craftsman's reading tool sees it (specs/mm13-path2.md section 1): every call is a read, made
    as ``mc``, so the database leaves out threads he is not on. It never acknowledges, posts or dispatches."""
    names = {**NAMES, "owner": "the owner"}
    agents = AGENTS

    def __init__(self, svc):
        self.svc = svc

    @property
    def ask_words(self):
        from . import work_delegation
        return work_delegation.WORDS

    def on(self):
        return enabled()

    def page(self, *, text=None, state=None, agent=None, limit=PAGE_SIZE, offset=0, questions=()):
        from . import work_next_steps
        found = client().works_page(LEAD, q=text or "", state=state or "", agent=agent or "", limit=limit, offset=offset,
                                    questions=questions)
        if not work_next_steps.on():
            found["counts"]["for_lead"] = 0                # as ``plans``: with the switch off no plan waits for him
        return found

    def questions(self):
        """The threads where an agent's question waits for the owner, and whether some could not be checked. The ids only
        mark threads: a page still holds none that MC is not on."""
        return _owner_questions(self.svc.root)

    def read(self, work, after, limit):
        return client().read(work, LEAD, after, limit)

    def asks(self, work):
        from . import work_delegation
        return work_delegation.asks(self.svc.root, client(), work, LEAD)

    def outcome(self, work):
        return client().outcome(work, LEAD)

    def effects(self, work):
        return client().effects(work, LEAD)

    def plans(self, work):
        """The assignments with named next steps, each with one line on where it stands and why it waits for him."""
        from . import work_next_steps as ns
        return [{**p, "words": ns.words(p, self.names), "waits": ns.waiting(p)} for p in ns.plans(client(), work, LEAD)]

    def presence(self):
        return presence(self.svc, client().pending(LEAD))


_THREAD_REF = re.compile(r"\bT-[0-9a-f]{8}\b", re.I)


class ThreadAsker:
    """How Master Craftsman's asking tool reaches the record (specs/mm13-path2.md section 4)."""

    def __init__(self, svc):
        self.svc = svc

    def on(self):
        return enabled()

    def askable(self, conversation_id, note, targets):
        """The references of the open threads MC leads that the owner's note means: those it names, or, when it names none,
        this conversation's own. Empty when an agent in ``targets`` can't be asked. It only reads, and is no permission:
        ``ask`` checks everything again. A record that can't be read raises."""
        from core.mc_tools.work_threads_read import _find
        if any(who not in AGENTS or release.refusal(who) for who in targets):
            return []
        named = list(dict.fromkeys(r.lower() for r in _THREAD_REF.findall(note)))[:3]
        if named:
            works = [w["work"] for w in (_find(ThreadReader(self.svc), ref) for ref in named) if w]
        else:
            own = find(conversation_id)
            works = [own] if own else []
        views = [client().read(work, LEAD, 0, 1)["work"] for work in works]
        return [v["ref"] for v in views if v["lead"] == LEAD and v["state"] == "open"]

    def ask(self, ref, words, targets, command, *, message=None, steps=None, request_kind="ask"):
        """His own words to ``targets`` on the thread with exactly this reference: every ask or none. Returns
        {"ok": True, "thread", "asks", ...}, or {"ok": False, "code", "error"} when nothing was sent. Any other failure is
        raised: whether it was sent is then unknown, and the same ``command`` can be repeated safely.

        ``steps`` ({to, text, after, on} each) are what follows the ask, fixed now (section 5). With ``message`` nothing is
        asked: the steps are added to that unanswered ask of his, for example one that passed on the owner's words."""
        from . import work_next_steps
        from core.mc_tools.work_threads_read import _find
        from native_coordination.threads import Refused
        words = self.svc.scrub(words or "").strip()

        def no(code, error):
            return {"ok": False, "code": code, "error": error + " Nothing was sent."}

        plan = [{"target": s["to"], "body": self.svc.scrub(s["text"]).strip(), "on": s.get("on", "done"),
                 "kind": s.get("kind", "ask"),
                 **({"after": s["after"]} if "after" in s else {})} for s in steps or ()]
        if plan and not work_next_steps.on():
            return no("next_steps_off", "Next steps are not switched on here.")
        if (request_kind == "work" or any(s["kind"] == "work" for s in plan)) and not work_on():
            return no("work_requests_off", WORK_OFF)
        involved = list(dict.fromkeys([*targets, *(s["target"] for s in plan)]))
        for who in involved:                               # one agent that cannot take it stops the whole ask
            if release.refusal(who) or who not in AGENTS:
                return no("agent_unavailable", release.refusal(who) or f"{NAMES.get(who, who)} is not on work threads.")
        if message is None and (not words or len(words) > BODY_MAX):
            return no("thread_ask_refused", f"An ask has between 1 and {BODY_MAX} characters.")
        found = _find(ThreadReader(self.svc), ref)
        if not found:
            return no("thread_not_found", f"You are on no work thread {ref}: it does not exist, or you are not a member. "
                                          "You cannot open one; the owner does, by asking an agent himself.")
        store, work = client(), found["work"]
        view = store.read(work, LEAD, 0, 1)["work"]
        if view["lead"] != LEAD:
            return no("thread_not_lead", f"You are on {ref} but you do not lead it, so you cannot ask on it.")
        if view["state"] != "open":
            return no("thread_not_open", f"{ref} is {view['state']}. The owner {'reopens' if view['state'] == 'concluded' else 'resumes'} "
                                         "it on the thread page.")
        try:
            if message is not None:
                asked = next((a for a in store.asks(work, LEAD) if a["no"] == message), None)
                if not asked or asked["answer"] or asked["by"] != LEAD:
                    return no("thread_ask_refused", f"Message {message} is not an open ask of yours on {ref}.")
                sent_already = _inspect_request(self.svc.root, request_id(work, message, asked["target"]))
                named = any(p["assignment"] == message for p in store.plans(work, LEAD))     # a repeat: the record compares
                if not named and (not sent_already or sent_already[1]):   # its agent was not told to say how it ended
                    return no("thread_ask_refused", f"The ask in message {message} has already gone to its agent. Name what "
                                                    "comes next when its answer is here.")
            for who in involved:
                store.member(work, LEAD, key("join", work, who), "join", who)
            from . import work_delegation
            if message is not None:
                kept = store.plan(work, LEAD, message, plan)
                sent = {"ref": kept["ref"], "created": kept["created"], "asks": [{"no": message, "target": asked["target"]}]}
            else:
                sent = store.lead_ask(work, LEAD, key("own-words", command), words, targets, work_delegation.PICKUP_S,
                                      plan or None, request_kind)
        except Refused as exc:
            return no("thread_not_open" if exc.code == "closed" else "thread_ask_refused",
                      f"The work thread refused it ({exc.code.replace('_', ' ')}).")
        return {"ok": True, "thread": sent["ref"], "created": sent["created"], "paused": _state(store, work) != "open",
                "asks": [{"message": a["no"], "to": a["target"], "name": NAMES[a["target"]],
                          "listening": bool(self.svc.listening(a["target"]))} for a in sent["asks"]]}


def read_to(svc, conversation_id, through):
    """The owner's page says how far it has shown him."""
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    return store.ack(work, OWNER, through)


def view(svc, conversation_id, after=0):
    store = client()
    work = find(conversation_id, store)
    asks = store.pending(LEAD)
    if not work:
        return {"thread": None, "presence": presence(svc, asks), "programs": programs(svc.root)}
    got = store.read(work, OWNER, after, 200)
    from . import work_delegation, work_next_steps
    stands = work_delegation.states(svc.root, store, work) if work_delegation.on() else []
    unsent = {a["no"]: a["words"] for a in stands if a["not_sent"]}
    waiting = []
    for a in asks:
        if a["work"] == str(work):
            if a["no"] in unsent:
                waiting.append({"no": a["no"], "to": a["target"], "name": NAMES[a["target"]], "state": unsent[a["no"]]})
                continue
            current = _inspect_request(svc.root, request_id(a["work"], a["no"], a["target"]))
            if current is None:
                waiting.append({"no": a["no"], "to": a["target"], "name": NAMES[a["target"]], "state": UNVERIFIED})
                continue
            doc = current[1]
            too_long = any(m["author"] == LEAD and m["body"].startswith(TOO_LONG)
                           and f"message {a['no']} was not sent" in m["body"] for m in got["messages"])
            state = ("work requests are switched off, so it waits" if not doc and not work_on() and _kind(
                         _all(store, work)[1], a["no"]) == "work" else
                     "the thread is too long to send" if too_long and not doc else
                     "waiting to be collected" if not doc else
                     "asked for something first" if doc["needs_you"] else
                     ("working on it" if svc.listening(a["target"]) else
                      "it had this when its connection dropped, and no answer has come") if doc["stage"] in ("acknowledged", "working")
                     else "on its way")
            waiting.append({"no": a["no"], "to": a["target"], "name": NAMES[a["target"]], "state": state})
    if got["work"]["state"] == "stopped":
        waiting = _held(svc, *_all(store, work), since=_outcome(store, work).get("reopened_no", 0))
    return {"thread": got["work"], "members": got["members"], "messages": got["messages"], "next": got["next"],
            **({"asks": stands} if work_delegation.on() else {}),
            "waiting": waiting, "presence": presence(svc, asks), "programs": programs(svc.root),
            "next_steps": [work_next_steps.words(p, NAMES) for p in work_next_steps.known(store, work, OWNER)],
            "cursors": store.cursors(work, OWNER),
            "effects": _effects(store, work), "runner": runner_ready(svc.root), "outcome": _outcome(store, work),
            "lookups": [{"repo": e["repo"], "number": e["number"], "by": NAMES[e["who"]], "failed": e["failed"],
                         "url": f"https://github.com/{e['repo']}/pull/{e['number']}"}
                        for e in _lookups(svc.root) if e["work"] == str(work)],
            "names": {**NAMES, "owner": "You"}}


def add_note(svc, conversation_id, text, note_id):
    """A note typed on the thread page. It goes to the thread only, not to Master Craftsman."""
    store = client()
    work = find(conversation_id, store)
    if not work:
        return None
    posted = store.post(work, OWNER, key("page", note_id), "note", svc.scrub(text))
    _apply_marks(conversation_id, text, "page:" + note_id, svc.scrub, opens=False)      # his own typed words, as in the chat
    return posted
