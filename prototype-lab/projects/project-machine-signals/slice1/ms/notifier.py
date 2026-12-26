"""Notifier: store the attempt before sending, then send, then record the answer.
The intent id is the provider's idempotency key, reused by every retry (retries are slice 2).

A message has three moments: claimed (attempt stored), handed off (the provider call is made, or may have been) and
recorded (the provider's answer is stored). Until it is handed off it can still be withdrawn, for example when the
fault returns and one combined message replaces a queued clear. After the hand-off nothing is recalled.

Test hooks (never used by a real run): hold("before_call") stops after the claim, hold("before_answer") stops after
the hand-off. release_sends() lets the held ones go, in order.
"""
import json
from datetime import datetime

from . import common, infra
from .intents import schedule, limit_reached
from .kafka_io import TopicReader
from .provider import ScriptedProvider

def _dt(v):
    return datetime.fromisoformat(v) if isinstance(v, str) else v


def render(fleet, i, case):
    f = i["facts"]
    site = fleet["sites"][case["site"]]["name"]
    info = common.fault_info(fleet, case["spn"], case["fmi"])
    m, cid = case["machine_id"], case["case_id"]
    label = info["label"]
    cap = label[0].upper() + label[1:]
    t = lambda v: common.tstr(_dt(v), fleet)
    if i["purpose"] == "initial":
        if i["combined"]:
            return f"{m}, {site} · {cap} cleared {t(f['cleared_at'])} and returned {t(f['returned_at'])}. Active now. Acknowledge case {cid}."
        return (f"{m}, {site} · {info['severity'].capitalize()} {label} confirmed {t(f['confirmed_at'])}. "
                f"Contact the operator under site procedure. Acknowledge case {cid}.")
    if i["purpose"] == "escalation":
        since = f"Case {cid} has not been acknowledged since {t(f['decided_at'])}."
        if i["step"] == 1:
            return f"{m} · {since} Acknowledge it. Escalation step 1."
        return f"{m} · {since} Acknowledge or assign. Escalation step {i['step']}: escalation exhausted."
    if i["purpose"] == "assigned":
        return f"{m} · Case {cid} is assigned to you by {f['by']}. Acknowledge it."
    if i["purpose"] == "cleared":
        return f"{m} · {cap} no longer reported as of {t(f['cleared_at'])}. Nothing further needed."
    if i["purpose"] == "summary":
        n = f["count"]
        return f"{site} · {n} more alarm{'s' if n != 1 else ''}, see the list."
    raise ValueError(i["purpose"])


def still_relevant(i, case):
    """Recheck at claim: the case may have moved on since the intent was decided."""
    if i["purpose"] in ("cleared", "summary"):
        return True, None
    if case["occurrence"] != i["occurrence"]:
        return False, "a newer occurrence of the case exists"
    ok = case["status"] == "Unacknowledged"
    return ok, None if ok else f"case is {case['status']}"


class Notifier:
    def __init__(self):
        self.conn = common.connect()
        self.fleet = common.load_fleet()
        self.provider = ScriptedProvider()
        self.reader = TopicReader(common.TOPIC_OUT, infra.run_info(self.conn)["group_notify"])
        self.hold = None            # None | "before_call" | "before_answer"
        self.held = []

    def hold_sends(self, where):
        self.hold = where

    def release_sends(self):
        self.hold = None
        held, self.held = self.held, []
        for kind, args in held:
            if kind == "call":
                self._deliver(*args)
            else:
                self._record(*args)

    def drain(self):
        return self.reader.drain(self.handle, commit=True)

    def handle(self, msg):
        iid = json.loads(msg.value())["intent_id"]
        c = self.conn
        with c.transaction():
            i = c.execute("SELECT * FROM intents WHERE intent_id=%s FOR UPDATE", (iid,)).fetchone()
            now = common.get_clock(c)
            if i is None or i["status"] != "Pending":
                common.trail(c, now, "send_skipped", i["case_id"] if i else None, intent_id=iid,
                             reason=f"intent is {i['status'] if i else 'unknown'}")
                return
            case = c.execute("SELECT * FROM cases WHERE case_id=%s", (i["case_id"],)).fetchone()
            ok, why = still_relevant(i, case)
            if not ok:
                c.execute("UPDATE intents SET status='Cancelled', cancel_reason=%s WHERE intent_id=%s", (why, iid))
                common.trail(c, now, "intent_cancelled", i["case_id"], purpose=i["purpose"], recipient=i["recipient"],
                             reason=f"recheck at send: {why}")
                return
            body = render(self.fleet, i, case)
            c.execute("INSERT INTO attempts (intent_id, channel, number, status, body) VALUES (%s,%s,1,'In flight',%s)"
                      " ON CONFLICT (intent_id,channel,number) DO UPDATE SET status='In flight',"
                      " request_wall=clock_timestamp(), answer_wall=NULL, body=EXCLUDED.body"
                      " WHERE attempts.status='Cancelled' AND attempts.provider_ref IS NULL",
                      (iid, i["channel"], body))
            c.execute("UPDATE intents SET status='In flight' WHERE intent_id=%s", (iid,))
            common.trail(c, now, "attempt_stored", i["case_id"], purpose=i["purpose"], recipient=i["recipient"],
                         channel=i["channel"], attempt=1)
        # The attempt is committed (claimed). The hand-off to the provider is a separate, later step.
        args = (iid, i["channel"], i["recipient"], body, i["case_id"], i["purpose"])
        if self.hold == "before_call":
            self.held.append(("call", args))
            return
        self._deliver(*args)

    def _deliver(self, iid, channel, recipient, body, case_id, purpose):
        """Last-moment gate, then the call. The gate locks the intent: a return or acknowledgement that got there first
        has already withdrawn it; one that arrives after finds it handed off and leaves it alone."""
        c = self.conn
        with c.transaction():
            i = c.execute("SELECT * FROM intents WHERE intent_id=%s FOR UPDATE", (iid,)).fetchone()
            now = common.get_clock(c)
            if i["status"] != "In flight" or i["handed_off"]:
                common.trail(c, now, "send_skipped", case_id, intent_id=str(iid),
                             reason=f"withdrawn before the hand-off ({i['status']})")
                return
            case = c.execute("SELECT * FROM cases WHERE case_id=%s", (case_id,)).fetchone()
            ok, why = still_relevant(i, case)
            if not ok:
                self._withdraw(i, now, why)
                return
            # Serialize the rolling window and summary membership for this recipient.
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (recipient,))
            now = common.get_clock(c)
            members = []
            if purpose == "summary":
                members = c.execute(
                    "SELECT intent_id FROM intents WHERE recipient=%s AND status='Held'"
                    " AND purpose IN ('initial','escalation','assigned')"
                    " AND NOT summarised ORDER BY seq FOR UPDATE", (recipient,)).fetchall()
                if not members:
                    self._withdraw(i, now, "no alarms still held")
                    return
            if self._over_cap(i, case, now):
                return
            if members:
                ids = [m["intent_id"] for m in members]
                i["facts"].update(count=len(ids), members=[str(mid) for mid in ids])
                body = render(self.fleet, i, case)
                c.execute("UPDATE intents SET facts=%s WHERE intent_id=%s", (json.dumps(i["facts"]), iid))
                c.execute("UPDATE attempts SET body=%s WHERE intent_id=%s", (body, iid))
                c.execute("UPDATE intents SET summarised=true WHERE intent_id = ANY(%s)", (ids,))
            c.execute("UPDATE intents SET handed_off=true, sent_at=%s WHERE intent_id=%s", (now, iid))
        resp = self.provider.send(str(iid), channel, recipient, body)
        if self.hold == "before_answer":
            self.held.append(("record", (iid, channel, recipient, body, case_id, purpose, resp)))
            return
        self._record(iid, channel, recipient, body, case_id, purpose, resp)

    def _record(self, iid, channel, recipient, body, case_id, purpose, resp):
        c = self.conn
        with c.transaction():
            now = common.get_clock(c)
            c.execute("UPDATE attempts SET status='Accepted', answer_wall=clock_timestamp(), provider_ref=%s"
                      " WHERE intent_id=%s AND channel=%s AND number=1", (resp["ref"], iid, channel))
            c.execute("UPDATE intents SET status='Accepted' WHERE intent_id=%s", (iid,))
            common.trail(c, now, "delivery_accepted", case_id, purpose=purpose, recipient=recipient,
                         channel=channel, provider_ref=resp["ref"], body=body)

    def _withdraw(self, i, now, why):
        self.conn.execute("UPDATE intents SET status='Cancelled', cancel_reason=%s WHERE intent_id=%s",
                          (why, i["intent_id"]))
        self.conn.execute("UPDATE attempts SET status='Cancelled', answer_wall=clock_timestamp() WHERE intent_id=%s",
                          (i["intent_id"],))
        common.trail(self.conn, now, "intent_cancelled", i["case_id"], purpose=i["purpose"],
                     recipient=i["recipient"], reason=f"recheck at hand-off: {why}")

    def _over_cap(self, i, case, now):
        """max_messages_per_recipient inside message_window: further alarms are held and become one summary.
        Every text counts, a summary included: it takes a place in the window like any other."""
        c = self.conn
        pol = common.load_policy(c)
        window = common.dur(pol["message_window"])
        row = c.execute(
            "SELECT count(*) AS n, min(sent_at) AS oldest FROM intents WHERE recipient=%s AND sent_at > %s", (i["recipient"], now - window)).fetchone()
        if row["n"] < pol["max_messages_per_recipient"]:
            return False
        limit_reached(c, now, "max_messages_per_recipient", i["case_id"], recipient=i["recipient"])
        if i["purpose"] == "summary":
            # Leave its members uncovered and retry with a fresh count next window.
            self._withdraw(i, now, "message limit reached, summary rescheduled")
        else:
            c.execute("UPDATE intents SET status='Held' WHERE intent_id=%s", (i["intent_id"],))
            c.execute("UPDATE attempts SET status='Cancelled', answer_wall=clock_timestamp() WHERE intent_id=%s",
                      (i["intent_id"],))
            common.trail(c, now, "intent_held", i["case_id"], case["machine_id"],
                         purpose=i["purpose"], recipient=i["recipient"],
                         reason=("message limit; clear deferred until a slot opens" if i["purpose"] == "cleared"
                                 else "message limit for this recipient; a summary follows"))
        if not c.execute("SELECT 1 FROM timers WHERE kind='summary' AND recipient=%s AND status='pending'",
                         (i["recipient"],)).fetchone():
            schedule(c, now, case, "summary", row["oldest"] + window, recipient=i["recipient"])
        return True

    def close(self):
        self.reader.close()
        self.provider.close()
        self.conn.close()
