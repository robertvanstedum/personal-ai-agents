"""MiniMoi 1.3 B16 and B17 in the portal: each ask is followed after it is sent, from the thread record.

Off unless MINIMOI_THREAD_DELEGATION=1. With it off, nothing here runs and the thread route behaves as before.

What it adds to the pass the Mac's sync already drives (work_threads.tick):
  · a pickup is recorded when the recipient's own receipt is on the request ledger and its connection is seen;
  · an ask nobody picked up, or one whose recipient picked up and then dropped away, gets a dated follow-up on the
    thread from Master Craftsman, three at most and each later than the last, and then waits for the owner;
  · a superseded or cancelled ask is not handed out; a cancelled one is withdrawn from the ledger.

"Seen" is the connection the Mac keeps, as the page already shows it. It is not proof that an agent is thinking.
A question back from an agent keeps the existing route (work_threads.collect and the continuation rules); it only
holds the lease here, so a waiting agent is never chased."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from core import agent_requests as ar

LOG = logging.getLogger(__name__)
PICKUP_S = 300          # an ask nobody has picked up this long after it was posted is overdue
LEASE_S = 1800          # a picked-up ask with no connection seen for this long has gone quiet
WORDS = {
    "sent": "sent, not picked up yet",
    "picked_up": "picked up",
    "waiting": "asked for something first",
    "not_picked_up": "not picked up in time",
    "gone_quiet": "picked up, then nothing more was heard",
    "answered": "answered",
    "answered_stale": "answered the earlier wording; the corrected ask is separate",
    "answered_late": "called off; a reply is on the thread",
    "superseded": "replaced by a corrected ask",
    "cancel_requested": "cancel requested; it had already been picked up",
    "cancelled": "cancelled",
    "revoked": "no longer on this work",
}
NOT_SENT = ("not sent: it is from before this portal began to send asks this way, so the agent never got it and no answer is "
            "coming. It has to be asked again")
NOT_HANDED = "on the thread, not handed to the agent yet"


def on():
    return os.environ.get("MINIMOI_THREAD_DELEGATION") == "1"


def since():
    """When this portal began to follow and send asks (MINIMOI_THREAD_DELEGATION_SINCE), or None when every ask counts.
    An ask from before then that was no brief is left alone. One from then on is sent however it was posted. A value that
    is no time counts as a time that never comes: ``refusal`` then stops new asks before they are recorded."""
    value = (os.environ.get("MINIMOI_THREAD_DELEGATION_SINCE") or "").strip()
    if not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return found if found.tzinfo else found.replace(tzinfo=timezone.utc)
    except ValueError:
        LOG.error("MINIMOI_THREAD_DELEGATION_SINCE is not a time")
        return datetime.max.replace(tzinfo=timezone.utc)


def refusal():
    """Why an ask posted now would stay on the thread unsent, or None. Said before it is recorded."""
    start = since() if on() else None
    if start and start > datetime.now(timezone.utc):
        return "Sending from work threads has no valid start time here, so nothing can be sent. Nothing was recorded."


def _too_old(a, start):
    """``a`` is a row of store.asks()."""
    return bool(start) and not a.get("brief") and datetime.fromisoformat(a["sent_at"]) < start


def _ours(store, rows):
    """The waiting rows without the asks from before ``since``. A work whose times cannot be read waits for the next pass."""
    from . import work_threads as wt
    start = since()
    old = {}
    for work in {a["work"] for a in rows if start and not a.get("brief")}:
        try:
            old[work] = {a["no"] for a in store.asks(work, wt.LEAD) if _too_old(a, start)}
        except Exception as exc:
            LOG.warning("the asks of a thread could not be read (%s)", type(exc).__name__)
            old[work] = {a["no"] for a in rows if a["work"] == work and not a.get("brief")}
    return [a for a in rows if a["no"] not in old.get(a["work"], ())]


def to_send(store):
    """What dispatch may hand out: nothing superseded or cancelled, and nothing the owner is calling off."""
    from . import work_threads as wt
    return _ours(store, [a for a in store.waiting(wt.LEAD) if not a["cancel"]])


def asks(root, store, work, reader):
    """store.asks(), and for an open ask that no request was made for yet: ``handed_over`` False and ``words`` that say so,
    with ``not_sent`` True when none will be made. The record says "sent" of every ask that is on the thread."""
    from . import work_threads as wt
    start = since() if on() else None
    out = []
    for a in store.asks(work, reader):
        a = {**a, "handed_over": None, "not_sent": False}
        if a["state"] in ("sent", "not_picked_up") and a["attempt"] == 1:      # a second attempt follows a pickup
            current = wt._inspect_request(root, wt.request_id(work, a["no"], a["target"]))
            if current:                                    # None: it could not be read, and nothing is claimed
                a["handed_over"] = bool(current[1])
                if not current[1]:
                    a["not_sent"] = _too_old(a, start)
                    a["words"] = (NOT_SENT if a["not_sent"] else NOT_HANDED if a["state"] == "sent" else
                                  f"{WORDS[a['state']]}: {NOT_HANDED}")
        out.append(a)
    return out


def follow(root, svc=None, store=None):
    """One pass. Repeating it records nothing twice: a pickup is the record's own idempotent call, and each follow-up
    has a command id made from the ask and its count."""
    from . import work_threads as wt
    if svc is None:
        from .agent_ask import AskService
        svc = AskService(root)
    store = store or wt.client()
    done = {"picked_up": [], "followed_up": [], "needs_owner": []}
    start = since()
    ours = _ours(store, store.waiting(wt.LEAD))
    for a in ours:
        to = a["target"]
        try:
            first = wt.request_id(a["work"], a["no"], to)
            rid, doc = wt._current(root, first)
            if not doc:
                continue
            if a["cancel"]:                            # the agent has it: its reply or its confirmation settles it
                continue
            theirs = any(e["kind"] in ("receipt", "result", "needs_you") and e["actor"] == to for e in doc["events"])
            if a["resume"] and (rid == first or not theirs):
                continue          # answered, but the recipient has not taken the continuation yet: not resumed
            if theirs and (doc["needs_you"] or svc.listening(to)):
                if store.pickup(a["work"], to, a["no"], LEASE_S).get("first"):
                    done["picked_up"].append((a["work"], a["no"]))
        except Exception as exc:                       # this ask is looked at again next pass; the others still go
            LOG.warning("a thread ask could not be followed (%s)", type(exc).__name__)
    try:
        store.track(wt.LEAD, PICKUP_S, *([start] if start else []))      # the portal posts asks the earlier way; follow those too
    except Exception as exc:                           # the asks that are followed already still are
        LOG.warning("asks could not be followed (%s)", type(exc).__name__)
    try:
        late = store.overdue(wt.LEAD)
    except Exception as exc:
        LOG.warning("overdue asks could not be read (%s)", type(exc).__name__)
        return done
    if start:
        allowed = {(a["work"], a["no"]) for a in ours}
        late = [o for o in late if (o["work"], o["no"]) in allowed]
    for o in late:
        if not o["due"]:
            continue
        try:
            made = store.follow_up(o["work"], wt.LEAD, wt.key("follow-up", o["work"], o["no"], o["follow_ups"] + 1), o["no"])
            if made.get("created"):
                done["needs_owner" if made.get("needs_owner") else "followed_up"].append((o["work"], o["no"]))
        except Exception as exc:
            LOG.warning("a follow-up was not recorded (%s)", type(exc).__name__)
    return done


def question(store, a, command, body):
    """An agent's question back. On: it is the ask's own waiting state, so the agent is not chased while it waits. Off,
    or where the record will not take it (the ask was replaced or called off meanwhile): the note is kept as before."""
    from native_coordination.threads import Refused
    from . import work_threads as wt
    if on():
        # The question is tried first: a repeat of one already kept returns at once and touches nothing, so a pass
        # that sees the same question again can never use up the one resume.
        for attempt in (1, 2):
            try:
                return store.wait_for(a["work"], a["target"], command, a["no"], body)
            except Refused as exc:
                if exc.code == "key_conflict":         # kept the earlier way before the switch went on
                    return None
                if exc.code != "invalid":
                    raise
                if attempt == 1 and a.get("state", "sent") == "sent":
                    store.pickup(a["work"], a["target"], a["no"], LEASE_S)   # it asked, so it has it
                    continue
                break
    return store.post(a["work"], a["target"], command, "note", body)


def clarified(store, work, command, ask_no, body):
    """The lead's link to the owner's reply. On: it also ends the wait, and the recipient is resumed once. A plain note
    added to the thread never comes through here."""
    from native_coordination.threads import Refused
    from . import work_threads as wt
    if on():
        try:
            return store.clarify(work, wt.LEAD, command, ask_no, body)
        except Refused as exc:
            if exc.code != "invalid":                  # not waiting in the record: keep the link the earlier way
                raise
    return store.post(work, wt.LEAD, command, "note", body, reply_no=ask_no)


def states(root, store, work):
    """Every ask on the work and where it stands, in the page's words."""
    from . import work_threads as wt
    return [{"no": a["no"], "to": a["target"], "name": wt.NAMES.get(a["target"], a["target"]), "state": a["state"],
             "words": a.get("words") or WORDS.get(a["state"], a["state"]), "not_sent": a["not_sent"], "attempt": a["attempt"], "follow_ups": a["follow_ups"],
             "needs_owner": a["needs_owner"], "supersedes": a["supersedes"], "superseded_by": a["superseded_by"],
             "picked_at": a["picked_at"], "revision": a["revision"], "answer": a["answer"]}
            for a in asks(root, store, work, wt.OWNER)]


def brief(svc, conv, note, note_id, to):
    """Master Craftsman's brief: the same words to several agents as one step, every ask or none. Same shape back as
    work_threads.ask, one entry per recipient, so a caller can use either. Off, it refuses and sends nothing.
    It carries no file and no CoS return binding; an ask that needs either still goes through work_threads.ask."""
    from native_coordination.threads import Refused
    from . import work_threads as wt
    words = svc.scrub((note or {}).get("text", "")).strip()
    targets = list(dict.fromkeys(to or ()))

    def none(error, ok=False):
        return [{"request_id": None, "to": who, "ok": ok, "error": error, "thread": True} for who in targets]

    if not on():
        return none("Briefs to several agents are not switched on here. Nothing was sent.")
    for who in targets:                                # one recipient that cannot take it stops the whole brief
        gone = wt.release.refusal(who) or (
            f"{wt.NAMES.get(who, who)} is not connected to work threads yet." if who not in wt.AGENTS else "")
        if gone:
            return none(f"{gone} The brief went to nobody.")
    if not targets or len(targets) > 8:
        return none("A brief goes to between one and eight agents. Nothing was sent.")
    if not words:
        return none("There are no words to send.")
    if len(words) > wt.BODY_MAX:
        return none(f"That is longer than one thread message holds ({wt.BODY_MAX} characters), so nothing was sent.")
    try:
        # Typed by the owner on the thread page: what he says about the career mark counts before anything is asked.
        wt._apply_marks(conv.get("id"), words, note_id, svc.scrub)
        store = wt.client()
        work = wt.find(conv.get("id"), store)
        if not work:
            work = store.open(wt.OWNER, wt.key("owner", note_id), wt.SOURCE, conv.get("id"), wt._title(words), words,
                              wt.LEAD)["work"]
        else:
            wt.mirror(conv.get("id"), words, note_id, svc.scrub)
        for who in targets:
            store.member(work, wt.LEAD, wt.key("join", work, who), "join", who)
        sent = store.brief(work, wt.LEAD, wt.key("brief", note_id), words, targets, PICKUP_S)
        paused = wt._state(store, work) != "open"
        return [{"request_id": wt.request_id(str(work), a["no"], a["target"]), "to": a["target"], "ok": True,
                 "no": a["no"], "brief": sent["brief"], "created": sent["created"], "listening": svc.listening(a["target"]),
                 "thread": sent["ref"], "paused": paused, "thread_url": wt.page_url(svc, conv.get("id"))}
                for a in sent["asks"]]
    except Refused as exc:
        return none((wt.CONCLUDED if wt._concluded(conv.get("id")) else wt.STOPPED) if exc.code == "closed" else
                    "The work thread refused it (" + exc.code.replace("_", " ") + "). Nothing was sent.")
    except Exception as exc:
        LOG.warning("a brief is unconfirmed (%s)", type(exc).__name__)
        return none("I could not confirm whether it reached the thread. Check the thread before asking again.", None)


def correct(svc, conversation_id, command_id, ask_no, words):
    """The owner's corrected wording replaces an ask that has no answer yet. The old request is withdrawn from the
    ledger if the Mac has not collected it; one already collected cannot be recalled, and its late answer is kept."""
    from . import work_threads as wt
    store = wt.client()
    work = wt.find(conversation_id, store)
    if not work:
        return None
    text = svc.scrub(words or "").strip()
    target = next((a["target"] for a in store.asks(work, wt.OWNER) if a["no"] == ask_no), None)
    made = store.correct(work, wt.OWNER, wt.key("correct", command_id), ask_no, text)
    _withdraw(svc.root, work, ask_no, target)
    return {"no": made["no"], "supersedes": ask_no, "state": wt._state(store, work)}


def cancel(svc, conversation_id, command_id, ask_no, reason=""):
    """One ask is called off; the rest of the work goes on. The record says "cancel requested" for an ask its recipient
    already has, and stays that way until a reply or a confirmation arrives."""
    from . import work_threads as wt
    store = wt.client()
    work = wt.find(conversation_id, store)
    if not work:
        return None
    target = next((a["target"] for a in store.asks(work, wt.OWNER) if a["no"] == ask_no), None)
    made = store.cancel(work, wt.OWNER, wt.key("cancel-ask", command_id), ask_no, svc.scrub(reason or "").strip())
    state = made.get("state") or next(a["state"] for a in store.asks(work, wt.OWNER) if a["no"] == ask_no)
    _withdraw(svc.root, work, ask_no, target)
    return {"no": ask_no, "state": state, "words": WORDS.get(state, state)}


def _withdraw(root, work, ask_no, target):
    from . import work_threads as wt
    if not target:
        return
    try:
        rid, doc = wt._current(root, wt.request_id(str(work), ask_no, target))
        theirs = doc and any(e["actor"] == target for e in doc["events"])
        if doc and doc["closed"] is None and not theirs and not wt._collected(root, rid):
            ar.cancel(root, rid, wt.LEAD)             # nobody has it yet; one an agent holds cannot be recalled
    except Exception as exc:                           # the record already says it; the ledger is tried again by follow()
        LOG.warning("a replaced or cancelled request was not withdrawn (%s)", type(exc).__name__)


def brief_route(cid):
    """POST /conversations/<cid>/thread/asks/brief {id, text, to}. The signed-in owner only."""
    from flask import jsonify, request
    from . import work_threads_api as api
    if not on():
        return api.json_error("not_found", "Not available.", 404)
    svc, conv, command_id, refusal = api._command()
    if refusal is not None:
        return refusal
    body = request.get_json(silent=True) or {}
    text = body.get("text")
    to = body.get("to")
    if not isinstance(text, str) or not text.strip() or not isinstance(to, list) or not to:
        return api.json_error("invalid", "Bad request.", 422)
    if any(not isinstance(who, str) or not who for who in to):
        return api.json_error("invalid", "Bad request.", 422)
    from native_coordination.threads import Refused
    try:
        sent = brief(svc, conv, {"text": text}, command_id, to)
    except Refused as exc:
        return api.json_error(exc.code, "That brief cannot be sent (" + exc.code.replace("_", " ") + ").", 409)
    except Exception as exc:
        LOG.warning("thread brief failed (%s)", type(exc).__name__)
        return api.json_error("unavailable", "I could not confirm the brief. Try again.", 503)
    if sent and sent[0].get("error") and not sent[0].get("ok"):
        return api.json_error("refused", sent[0]["error"], 409)
    return jsonify({"ok": True, "asks": sent})


def correct_route(cid):
    """POST /conversations/<cid>/thread/asks/correct {id, no, text}. The signed-in owner only."""
    from flask import jsonify, request
    from . import work_threads_api as api
    if not on():
        return api.json_error("not_found", "Not available.", 404)
    svc, conv, command_id, refusal = api._command()
    if refusal is not None:
        return refusal
    body = request.get_json(silent=True) or {}
    if type(body.get("no")) is not int or body["no"] < 1 or not isinstance(body.get("text"), str) \
            or not body.get("text", "").strip() or len(body.get("text", "")) > 16000:
        return api.json_error("invalid", "Bad request.", 422)
    from native_coordination.threads import Refused
    try:
        done = correct(svc, conv["id"], command_id, body["no"], body["text"])
    except Refused as exc:
        return api.json_error(exc.code, "That ask cannot be corrected (" + exc.code.replace("_", " ") + ").", 409)
    except Exception as exc:
        LOG.warning("thread ask correct failed (%s)", type(exc).__name__)
        return api.json_error("unavailable", "I could not confirm the correction. Try again.", 503)
    if done is None:
        return api.json_error("not_found", "This conversation has no work thread yet.", 404)
    return jsonify({"ok": True, **done})


def cancel_route(cid):
    """POST /conversations/<cid>/thread/asks/cancel {id, no, reason}. The signed-in owner only."""
    from flask import jsonify, request
    from . import work_threads_api as api
    if not on():
        return api.json_error("not_found", "Not available.", 404)
    from native_coordination.threads import Refused
    svc, conv, command_id, refusal = api._command()
    if refusal is not None:
        return refusal
    body = request.get_json(silent=True) or {}
    if type(body.get("no")) is not int or body["no"] < 1 or not isinstance(body.get("reason", ""), str) \
            or len(body.get("reason", "")) > 500:
        return api.json_error("invalid", "Bad request.", 422)
    try:
        done = cancel(svc, conv["id"], command_id, body["no"], body.get("reason", ""))
    except Refused as exc:
        return api.json_error(exc.code, "That ask cannot be cancelled (" + exc.code.replace("_", " ") + ").", 409)
    except Exception as exc:
        LOG.warning("thread ask cancel failed (%s)", type(exc).__name__)
        return api.json_error("unavailable", "I could not confirm the cancel. Try again.", 503)
    if done is None:
        return api.json_error("not_found", "This conversation has no work thread yet.", 404)
    return jsonify({"ok": True, **done})
