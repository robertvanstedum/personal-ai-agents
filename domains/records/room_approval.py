"""Approval cards and Guildhall: a meeting is talk only (owner, 24 December 2026; specs/mm13-path2.md section 3).

No partner's card is posted in a meeting and none is answered there: cards live in the owner's private chats with MC and
CoS. What stays here keeps that true for what is typed and for what was posted before:

- ``route``: "yes P-XXXX" or "no P-XXXX" from the owner in a meeting calls nobody and changes no card. The page shows a
  note that says where to answer it.
- ``for_turn`` and ``decide``: an answer that was already queued when this rule came in still reaches the partner's
  host, which refuses it, and the card stays open. ``room_proposals`` holds the cards posted until then.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS room_proposals(
    room TEXT NOT NULL,code TEXT NOT NULL,partner TEXT NOT NULL,source_ref TEXT NOT NULL,payload_digest TEXT NOT NULL,
    summary TEXT NOT NULL,card_event TEXT NOT NULL,published_turn TEXT NOT NULL,expires_at TEXT NOT NULL,
    state TEXT NOT NULL,decided_turn TEXT,decision TEXT,created TEXT NOT NULL,updated TEXT NOT NULL,
    PRIMARY KEY(room,code));
CREATE TABLE IF NOT EXISTS room_approval_turns(
    turn_id TEXT PRIMARY KEY,room TEXT NOT NULL,code TEXT NOT NULL,kind TEXT NOT NULL);
"""

PARTNERS = {"mc": "MC", "cos": "CoS"}
DECISIONS = {"confirmed", "cancelled", "failed", "refused"}
# The whole message: an optional teammate name, yes or no, the code, an optional full stop. Nothing else.
_COMMAND = re.compile(
    r"^\s*(?:@?(?P<who>mc|cos|master\s+craftsman|chief\s+of\s+staff)\s*[,:]?\s+)?"
    r"(?P<word>yes|no)\s*[,:]?\s+(?:proposal\s+)?p-(?P<code>[a-z0-9]{4})\s*[.!]?\s*$", re.I)
_WHO = {"mc": "mc", "master craftsman": "mc", "cos": "cos", "chief of staff": "cos"}


def parse(text):
    """(kind, code, named) for an exact room command, else None. kind is 'confirm' or 'cancel'; named is the partner
    the owner addressed ('mc', 'cos') or None. Anything more ("yes P-7K3M, wait", two codes, a question) is not a
    command: it routes as an ordinary message and never cancels anything."""
    if not isinstance(text, str) or len(text) > 80:
        return None
    m = _COMMAND.match(text)
    if not m:
        return None
    who = m.group("who")
    named = _WHO[re.sub(r"\s+", " ", who.lower())] if who else None
    return ("confirm" if m.group("word").lower() == "yes" else "cancel"), "P-" + m.group("code").upper(), named


def ensure_schema(db):
    db.executescript(SCHEMA)


def _now():
    return datetime.now(timezone.utc)


def _iso(moment):
    return moment.isoformat()


def route(db, room, event, meeting):
    """Called first for an owner message. True when it was an answer to a card, which is noted and goes to nobody; False
    to route the message as usual."""
    if meeting.get("kind") == "proof":
        return False
    parsed = parse(event["body"])
    if parsed is None:
        return False
    code = parsed[1]
    db.execute("INSERT OR IGNORE INTO routing_notes VALUES(?,?,?,?,?,?)",
               (room, event["seq"], code.lower(), code, "answer_in_private_chat", _iso(_now())))
    db.execute("UPDATE meetings SET cursor=MAX(cursor,?),updated=? WHERE room=?", (event["seq"], _iso(_now()), room))
    return True


def for_turn(db, turn_id):
    """What an approval turn's snapshot carries, or None for any other turn."""
    link = db.execute("SELECT * FROM room_approval_turns WHERE turn_id=?", (turn_id,)).fetchone()
    if link is None:
        return None
    row = db.execute("SELECT * FROM room_proposals WHERE room=? AND code=?", (link["room"], link["code"])).fetchone()
    if row is None:
        return None
    return {"code": row["code"], "kind": link["kind"], "partner": row["partner"], "source_ref": row["source_ref"],
            "payload_digest": row["payload_digest"], "expires_at": row["expires_at"], "state": row["state"],
            "decided_turn": row["decided_turn"],
            "decision": json.loads(row["decision"]) if row["decision"] else None}


def decide(db, turn, decision):
    """Inside the commit's transaction: record the approval turn's outcome once."""
    link = db.execute("SELECT * FROM room_approval_turns WHERE turn_id=?", (turn["id"],)).fetchone()
    if link is None:
        raise ValueError("room_decision_without_approval_turn")
    if (not isinstance(decision, dict) or set(decision) - {"code", "state", "receipt"}
            or decision.get("code") != link["code"] or decision.get("state") not in DECISIONS
            or not isinstance(decision.get("receipt", ""), str) or len(decision.get("receipt", "")) > 500):
        raise ValueError("room_decision_invalid")
    row = db.execute("SELECT * FROM room_proposals WHERE room=? AND code=?", (link["room"], link["code"])).fetchone()
    if row is None:
        raise ValueError("room_decision_invalid")
    if row["decided_turn"] is not None:
        return                                          # first decision stands; a replay changes nothing
    final = decision["state"] if decision["state"] != "refused" else "published"   # a refusal leaves it approvable
    if decision["state"] == "refused":
        db.execute("UPDATE room_proposals SET decision=?,updated=? WHERE room=? AND code=?",
                   (json.dumps(decision, sort_keys=True), _iso(_now()), link["room"], link["code"]))
        return
    db.execute("UPDATE room_proposals SET state=?,decided_turn=?,decision=?,updated=? WHERE room=? AND code=?",
               (final, turn["id"], json.dumps(decision, sort_keys=True), _iso(_now()), link["room"], link["code"]))
