"""Escalations with a severity, in the portal (specs/mm13-path2.md section 9): the platform's rules, the delivery to the
owner's phone, Master Craftsman's side and what the pages show.

Off unless MINIMOI_ESCALATIONS=1. Off, nothing is recorded and nothing is sent. The record is step 16 of the thread
record; the sender is core/owner_telegram.py, the one his other phone messages use.

A thread of the portal's own runs it, not the Mac's sync, because one thing it must notice is that the sync has stopped.
The database hands each message to one sender, so several portal processes never send it twice.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from core import escalations as words

LOG = logging.getLogger(__name__)
TICK_S = 60
PLAN_WAIT_S = 30 * 60            # a plan that waits for Master Craftsman this long
OFFLINE_S = 15 * 60              # the Mac's sync not heard from for this long, while asks wait
RECENT_H = 6                     # one-time events older than this are not raised, so switching on tells no old news
NIGHT, NIGHT_ZONE = (22, 7), ZoneInfo("America/Chicago")
MC_PER_HOUR = 6                  # what Master Craftsman can raise or re-level in an hour
SENT_PER_HOUR = 20               # messages to the phone in an hour; above it only S1 goes and the rest wait
_ROOT = _THREAD = None
_STOP = threading.Event()


def on():
    from . import work_threads as wt
    return words.on() and wt.enabled()


# ── what the platform raises by rule ──

def _name(who):
    from . import work_threads as wt
    return wt.NAMES.get(who, "An agent")


def _raise(store, key, severity, kind, *, work=None, settles="rule", **fill):
    from . import work_threads as wt
    return store.escalate(wt.LEAD, key, severity, kind, words.RAISED_BY_RULE[kind][1].format(**fill), work=work,
                          by_rule=True, settles=settles)


def _stopped_work(store, now):
    """S2: an ask that had all its follow-ups, and a plan Master Craftsman has not taken up."""
    from . import work_next_steps, work_threads as wt
    keys = []
    for a in store.overdue(wt.LEAD):
        if not a["needs_owner"]:
            continue
        keys.append(f"no_answer:{a['work']}:{a['no']}")
        _raise(store, keys[-1], "S2", "no_answer", work=a["work"], who=_name(a["target"]), n=a["follow_ups"])
    store.escalation_settle(wt.LEAD, "no_answer:", keys)
    keys = []
    for p in store.escalation_facts(wt.LEAD, RECENT_H)["waits"] if work_next_steps.on() else ():
        since = datetime.fromisoformat(p["since"]).timestamp() if p["since"] else 0
        if now - since < PLAN_WAIT_S:
            continue
        keys.append(f"plan:{p['work']}:{p['assignment']}:{p['step']}")
        _raise(store, keys[-1], "S2", "plan_waiting", work=p["work"], n=PLAN_WAIT_S // 60)
    store.escalation_settle(wt.LEAD, "plan:", keys)


def _workshop(store, now, root):
    """S3: asks wait and the Mac's sync has not called for OFFLINE_S. With nothing waiting a sleeping Mac is not a matter."""
    from . import work_delegation, work_threads as wt
    try:
        quiet = now - os.path.getmtime(os.path.join(root, "mac-sync.seen"))
    except FileNotFoundError:
        quiet = OFFLINE_S                                  # never heard from here
    waits = quiet >= OFFLINE_S and any(a["state"] != "waiting" and not wt.release.refusal(a["target"])
                                       for a in work_delegation.to_send(store))
    if waits:
        _raise(store, "workshop", "S3", "workshop_offline", n=OFFLINE_S // 60)
    store.escalation_settle(wt.LEAD, "workshop", ["workshop"] if waits else [])


def _night(stamp):
    hour = datetime.fromisoformat(stamp).astimezone(NIGHT_ZONE).hour
    return hour >= NIGHT[0] or hour < NIGHT[1]


def _for_information(store):
    """S3, once each and settled when raised: an ask that a follow-up brought back, and a chain that ran at night."""
    from . import work_threads as wt
    facts = store.escalation_facts(wt.LEAD, RECENT_H)
    for a in facts["recovered"]:
        _raise(store, f"recovered:{a['work']}:{a['no']}", "S3", "recovered", work=a["work"], settles="none", who=_name(a["target"]))
    for c in facts["finished"]:
        if _night(c["started"]) or _night(c["ended"]):
            _raise(store, f"finished:{c['work']}:{c['assignment']}", "S3", "run_finished", work=c["work"], settles="none", n=c["steps"])


def refused_reports(root, body, out):
    """S1: the relay refused a report because the agent that made it is not the one the request was sent to. The agent's own
    helper refuses that first, so one that arrives got past it. The other refusals of the relay are ordinary: a request
    that is already closed, a repeat, a limit."""
    if not on():
        return
    try:
        from core.agent_requests import ledger
        from core.mc_tools.work_threads_read import _find
        from . import work_threads as wt
        reports = {f"{e['request_id']}:{e['event_id']}": e for e in body.get("relay_events") or ()}
        for answer in out.get("relay_events") or ():
            if answer.get("code") != "not_recipient" or answer["key"] not in reports:
                continue
            e = reports[answer["key"]]
            ref = ledger.thread_of(ledger._request(root, e["request_id"]))
            found = _find(wt.ThreadReader(None), ref) if ref else None
            _raise(wt.client(), f"rights:{e['request_id']}:{e['actor']}", "S1", "rights", work=found and found["work"],
                   settles="hand", who=_name(e["actor"]))
    except Exception:
        LOG.exception("a refused report could not be escalated")


# ── to the phone ──

def deliver(store, sender):
    """Send what is due, once each. An unclear answer counts as sent; a clear refusal is tried again later."""
    from . import work_threads as wt
    for _ in range(SENT_PER_HOUR):
        due = store.escalation_claim(wt.LEAD, words.levels(), SENT_PER_HOUR)
        if not due:
            return
        try:
            came = sender.send(words.phone(due), ref=words.reference(due["no"]))
        except Exception:
            LOG.exception("escalation: the phone message's outcome is unknown")
            came = {"state": "unknown", "code": "unknown"}
        store.escalation_told(wt.LEAD, due["no"], due["version"], came["state"], came["code"])


def tick(root, *, now=None, sender=None):
    """One pass. A rule that fails is logged and costs neither the others nor the sending."""
    if not on():
        return
    from . import work_threads as wt
    now = time.time() if now is None else now
    store = wt.client()
    if sender is None:
        from core import owner_telegram
        sender = owner_telegram.from_environ(partner="mc")
    for what, run in (("stopped work", lambda: _stopped_work(store, now)), ("workshop", lambda: _workshop(store, now, root)),
                      ("for information", lambda: _for_information(store)), ("delivery", lambda: deliver(store, sender))):
        try:
            run()
        except Exception:
            LOG.exception("escalations: %s failed", what)


def attach(app, blueprint_name):
    """Keep the request ledger's folder for the thread that ``start`` runs."""
    global _ROOT
    asks = app.extensions[blueprint_name].get("agent_asks")
    if _ROOT is None and asks is not None:
        _ROOT = asks.root


def start():
    """Start the one thread, from the portal's main() only; nothing while the switch is off."""
    global _THREAD
    if _ROOT is None or not on() or (_THREAD is not None and _THREAD.is_alive()):
        return

    def run():
        while not _STOP.wait(TICK_S):
            try:
                tick(_ROOT)
            except Exception:
                LOG.exception("escalations: pass failed")
    _THREAD = threading.Thread(target=run, daemon=True, name="minimoi-escalations")
    _THREAD.start()


# ── Master Craftsman's side ──

class Escalator:
    """How his tool reaches the record. What he raises is his: the record is told so here, not by the tool's arguments."""

    def __init__(self, svc):
        self.svc = svc

    def on(self):
        return on()

    def act(self, args):
        """Raise ({severity, kind, text, thread?}) or change one ({escalation, state?, severity?}). {"ok": True, ...} after
        reading it back, or {"ok": False, "code", "error"} when nothing changed. Other failures are raised: unknown."""
        from core.mc_tools.work_threads_read import _find
        from native_coordination.threads import Refused
        from . import work_threads as wt
        store = wt.client()
        try:
            if "escalation" in args:
                made = store.escalation_change(wt.LEAD, args["escalation"], args.get("state"), args.get("severity"), MC_PER_HOUR)
            else:
                work, kind, said = None, args["kind"], self.svc.scrub(args["text"]).strip()
                if args.get("thread"):
                    found = _find(wt.ThreadReader(self.svc), args["thread"])
                    if not found:
                        return {"ok": False, "code": "thread_not_found", "error": f"You are on no work thread {args['thread']}."}
                    work = found["work"]
                note = kind == "information" and args["severity"] == "S3"
                about = str(work) if work and kind != "information" else hashlib.sha256(
                    " ".join(said.lower().split()).encode("utf-8")).hexdigest()[:16]
                made = store.escalate(wt.LEAD, f"mc:{kind}:{about}", args["severity"], kind, words.RAISED_BY_LEAD[kind][1],
                                      words=said, work=work, settles="none" if note else "hand", per_hour=MC_PER_HOUR)
        except Refused as exc:
            code, error = {"limit": ("escalation_limit", f"You raised {MC_PER_HOUR} in the last hour, which is the limit."),
                           "not_found": ("escalation_not_found", "There is no escalation with that number."),
                           "closed": ("escalation_closed", "That escalation is settled. Raise a new one if it is back."),
                           "by_rule": ("escalation_by_rule", "The platform raised that one and settles it when its cause ends."),
                           "forbidden": ("escalation_not_yours", "You can close or re-level only what you raised yourself."),
                           }.get(exc.code, ("escalation_refused", f"The record refused it ({exc.code.replace('_', ' ')})."))
            return {"ok": False, "code": code, "error": error}
        kept = store.escalations(wt.LEAD, 48)
        row = next((e for e in kept["open"] + kept["settled"] if e["no"] == made["no"]), None)
        if row is None:
            raise RuntimeError("the escalation did not read back")
        return {"ok": True, "no": made["no"], "severity": row["severity"], "state": row["state"], "thread": row["ref"],
                "created": made.get("created", False), "changed": made["changed"], "phone": row["severity"] in words.levels()}


def waiting():
    """The open ones, highest level first; empty while the switch is off. Raises when they can't be read."""
    from . import work_threads as wt
    return wt.client().escalations(wt.LEAD, 1)["open"] if on() else []


def guide():
    """What Master Craftsman is told in every turn: the open ones, and that agents reach the owner through him."""
    if not on():
        return []
    out = ["You are the escalation point: an agent reports a problem on its thread and never writes to the owner itself. When "
           "something needs him and you can't settle it, raise it with minimoi_escalate if you have that tool. "
           + "; ".join(f"{level} is {meaning}" for level, meaning in words.MEANING.items()) + "."]
    try:
        out += [f"Open escalation {words.reference(e['no'])}, {e['severity']}, {words.label(e['kind'])}"
                f"{' on ' + e['ref'] if e['ref'] else ''}: {e['line']} "
                f"{'Taken on.' if e['state'] == 'acknowledged' else 'Nobody has taken it on.'}" for e in waiting()[:10]]
    except Exception as exc:
        LOG.warning("escalations unavailable (%s)", type(exc).__name__)
        out.append("The open escalations could not be read just now; do not say there are none.")
    return out


# ── the owner's side ──

def shown():
    """The Work page's section: rows, [] for none, or None when they can't be read."""
    try:
        return [{**e, "reference": words.reference(e["no"]), "label": words.label(e["kind"]),
                 "meaning": words.MEANING[e["severity"]]} for e in waiting()]
    except Exception as exc:
        LOG.warning("escalations unavailable (%s)", type(exc).__name__)
        return None


def change_route(no):
    """The owner marks one as seen, or closes one that was raised by hand."""
    from flask import jsonify, request
    from native_coordination.threads import Refused
    from . import agent_ask, saved_handoff, work_threads as wt, work_threads_api
    from .security import check_write, json_error
    refusal = check_write(work_threads_api._base_url())
    if refusal is not None:
        return refusal
    if not on():
        return json_error("escalations_off", "Escalations are not switched on here.", 409)
    if agent_ask._api()._principal() != saved_handoff.owner():
        return json_error("forbidden", "Only the owner changes an escalation here.", 403)
    state = (request.get_json(silent=True) or {}).get("state")
    if state not in ("acknowledged", "resolved"):
        return json_error("invalid", "Bad request.", 422)
    try:
        done = wt.client().escalation_change(wt.OWNER, no, state)
    except Refused as exc:
        return json_error(exc.code, {"by_rule": "This one ends by itself when its cause ends.",
                                     "closed": "This one is already settled."}.get(exc.code, "Not changed."), 409)
    except Exception as exc:
        LOG.warning("escalation not changed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm the change. Try again.", 503)
    return jsonify({"ok": True, **done})


def for_owner(where="/guild/threads"):
    """The open S1 and S2 for the view that answers "what waits for me", in the platform's words only."""
    from core import owner_waiting as ow
    return [ow.item("escalations", f"{e['severity']} escalation {words.reference(e['no'])}",
                    f"{words.label(e['kind'])}{' on ' + e['ref'] if e['ref'] else ''}: {e['line']}", e["raised_at"], where)
            for e in waiting() if e["severity"] != "S3"]


def morning(hours=24):
    """The morning record's lines on work threads, in counts and the platform's words: {"lines", "urgent"}."""
    if not on():
        return {"lines": [], "urgent": []}
    from . import work_threads as wt
    store = wt.client()
    did, kept, counts = store.report(wt.LEAD, hours), store.escalations(wt.LEAD, hours), store.works_page(
        wt.LEAD, q="", state="", agent="", limit=1, offset=0, questions=())["counts"]
    lines = [f"Work threads, last {hours} hours: {did['asked']} asked, {did['handed_on']} handed on by rule, {did['answered']} answered, "
             f"{sum(e['kind'] == 'recovered' for e in kept['settled'])} recovered after a follow-up. Open threads: {counts['open']}",
             f"Escalations: {len(kept['open'])} open, {len(kept['settled'])} settled in the last {hours} hours"]
    lines += [f"Open {words.reference(e['no'])}: {e['severity']}, {words.label(e['kind'])}{' on ' + e['ref'] if e['ref'] else ''}"
              for e in kept["open"][:5]]
    return {"lines": lines, "urgent": [f"{words.reference(e['no'])} S1, {words.label(e['kind'])}: {e['line']}"
                                       for e in kept["open"] if e["severity"] == "S1"]}
