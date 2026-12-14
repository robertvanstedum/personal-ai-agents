"""Bounded, lead-only oversight sweep for native coordination v1."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import psycopg2
from . import Client

HOLDABLE = {"claimed", "returned", "verified"}
OPEN_PHASES = {"requested", "assigned", "offered", "queued", *HOLDABLE, "held"}


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (ValueError, OverflowError):
        return None


def _ledger(path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(target, timeout=3)
    os.chmod(target, 0o600)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS alert (
          work_id TEXT NOT NULL, condition TEXT NOT NULL, revision INTEGER NOT NULL,
          phase TEXT NOT NULL, created_at TEXT NOT NULL,
          PRIMARY KEY(work_id, condition, revision));
        CREATE TABLE IF NOT EXISTS hold_action (
          work_id TEXT NOT NULL, revision INTEGER NOT NULL, command_id TEXT NOT NULL,
          body TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          state TEXT NOT NULL DEFAULT 'pending', result TEXT,
          PRIMARY KEY(work_id, revision));
        CREATE TABLE IF NOT EXISTS sweep_state (
          name TEXT PRIMARY KEY, cursor TEXT);
    """)
    return db


def _emit(db, work_id, condition, item, detail=None):
    cur = db.execute("""INSERT OR IGNORE INTO alert
        (work_id,condition,revision,phase,created_at) VALUES (?,?,?,?,?)""",
        (str(work_id), condition, int(item["revision"]), item["phase"],
         datetime.now(timezone.utc).isoformat()))
    db.commit()
    if cur.rowcount:
        message = {"type": "oversight_alert", "work_id": str(work_id),
                   "condition": condition, "revision": int(item["revision"]),
                   "phase": item["phase"]}
        if detail:
            message["detail"] = detail
        print(json.dumps(message, separators=(",", ":")), flush=True)


def _prepare_hold(db, work_id, revision):
    command = str(uuid4())
    body = json.dumps({"reason": "Oversight hold: stalled work requires operator review"},
                      sort_keys=True, separators=(",", ":"))
    db.execute("INSERT OR IGNORE INTO hold_action(work_id,revision,command_id,body) VALUES (?,?,?,?)",
               (str(work_id), revision, command, body))
    db.commit()


def _attempt_hold(client, db, row, started, budget_seconds):
    work_id, revision, command, body_json, attempts, state = row
    if state != "pending":
        return False
    if time.monotonic() - started >= budget_seconds:
        return False
    # The lead can read revoked work, so explicitly decline to mutate it.
    current = client.read(UUID(work_id))
    if (attempts >= 2 or not current or current.get("blocked") or current.get("revision") != revision
            or current.get("phase") not in HOLDABLE):
        events = current.get("history") or [] if current else []
        packet_seen = any(isinstance(event, dict) and
                          event.get("command_id") == command and event.get("action") == "stop" and event.get("revision") == revision + 1 for event in events)
        new_state = "complete" if packet_seen else "unresolved"
        print(json.dumps({"type": "oversight_hold_reconciled" if packet_seen else "oversight_hold_abandoned",
                          "work_id": work_id, "revision": revision}, separators=(",", ":")), flush=True)
        db.execute("UPDATE hold_action SET state=?,result=? WHERE work_id=? AND revision=?",
                   (new_state, json.dumps({"reconciled_by_command_id": packet_seen,
                                           "error": None if packet_seen else "state_changed_or_blocked"}),
                    work_id, revision))
        db.commit()
        return new_state == "complete"
    # Persist the attempt before the call. At most one retry of the same packet is allowed.
    db.execute("UPDATE hold_action SET attempts=attempts+1 WHERE work_id=? AND revision=?",
               (work_id, revision))
    db.commit()
    print(json.dumps({"type": "oversight_hold_attempt", "work_id": work_id,
                      "revision": revision, "attempt": attempts + 1}, separators=(",", ":")), flush=True)
    try:
        result = client.apply(UUID(work_id), UUID(command), revision, "stop", **json.loads(body_json))
    except psycopg2.OperationalError as exc:
        result = {"error": type(exc).__name__}
        state = "pending"  # next sweep reads back before any retry
    except Exception as exc:
        result = {"error": type(exc).__name__}
        state = "failed"
    else:
        state = "complete"
    db.execute("UPDATE hold_action SET state=?,result=? WHERE work_id=? AND revision=?",
               (state, json.dumps(result, sort_keys=True, default=str), work_id, revision))
    db.commit()
    print(json.dumps({"type": "oversight_hold_result", "work_id": work_id,
                      "revision": revision, "state": state,
                      "result": result}, separators=(",", ":")), flush=True)
    return state == "complete"


def sweep(client, ledger_path, *, idle_seconds=1800, max_pages=2,
          hold_stalled=False, max_holds=5, budget_seconds=60, grace_seconds=300):
    if not (1 <= max_pages <= 100 and 0 <= max_holds <= 20 and
            1 <= budget_seconds <= 600 and idle_seconds >= 1 and grace_seconds >= 1):
        raise ValueError("configured bounds exceeded")
    Path(ledger_path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_file = open(str(ledger_path) + ".lock", "a+b")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock_file.close()
        raise RuntimeError("another oversight sweep owns this ledger") from exc
    try:
        db = _ledger(ledger_path)
    except Exception:
        lock_file.close()
        raise
    start = time.monotonic()
    held = 0
    attempted = 0
    attempted_work = set()
    try:
        # Drain only previously persisted, exact command packets; one call each per sweep.
        if hold_stalled and max_holds:
            for row in db.execute("SELECT work_id,revision,command_id,body,attempts,state FROM hold_action "
                                  "WHERE state='pending' ORDER BY work_id LIMIT ?",
                                  (max_holds,)).fetchall():
                if attempted >= max_holds or time.monotonic() - start >= budget_seconds:
                    break
                attempted_work.add(row[0])
                attempted += 1
                held += int(_attempt_hold(client, db, row, start, budget_seconds))

        cursor_row = db.execute("SELECT cursor FROM sweep_state WHERE name='lead' ").fetchone()
        after = cursor_row[0] if cursor_row else None
        pages = 0
        while pages < max_pages:
            if time.monotonic() - start >= budget_seconds:
                print(json.dumps({"type": "oversight_budget_exhausted", "pages": pages}), flush=True)
                break
            rows = client.inbox(after)
            pages += 1
            if not rows:
                db.execute("INSERT INTO sweep_state(name,cursor) VALUES('lead',NULL) "
                           "ON CONFLICT(name) DO UPDATE SET cursor=NULL")
                db.commit()
                break
            complete_page = True
            for item in rows:
                if time.monotonic() - start >= budget_seconds:
                    print(json.dumps({"type": "oversight_budget_exhausted", "pages": pages}), flush=True)
                    complete_page = False
                    break
                work_id = UUID(str(item["id"]))
                phase = item["phase"]
                if phase not in OPEN_PHASES:
                    _emit(db, work_id, "unexpected_phase", item)
                elif item.get("blocked"):
                    _emit(db, work_id, "route_revoked_or_expired", item)
                elif phase == "held":
                    _emit(db, work_id, "held_for_review", item)
                else:
                    try:
                        state = client.read(work_id)
                    except Exception as exc:
                        _emit(db, work_id, "inspection_failed", item, type(exc).__name__)
                        state = None
                    if (state and state.get("revision")==item["revision"] and
                            state.get("phase")==phase and not state.get("blocked")):
                        history = state.get("history") or []
                        latest = _timestamp(history[-1].get("at")) if history else None
                        due = _timestamp(state.get("due")) if phase=="queued" else 0
                        if latest is None or due is None or len(history)!=item["revision"]:
                            _emit(db, work_id, "missing_event_time", item)
                        elif time.time()-max(latest,due) >= idle_seconds:
                            warned = db.execute("SELECT created_at FROM alert WHERE work_id=? AND "
                                                "condition='stalled' AND revision=?",
                                                (str(work_id),item["revision"])).fetchone()
                            _emit(db, work_id, "stalled", item)
                            if (hold_stalled and phase in HOLDABLE and attempted < max_holds
                                    and str(work_id) not in attempted_work and warned
                                    and time.time()-_timestamp(warned[0]) >= grace_seconds):
                                _prepare_hold(db, work_id, int(item["revision"]))
                                action = db.execute("SELECT work_id,revision,command_id,body,attempts,state "
                                                    "FROM hold_action WHERE work_id=? AND revision=?",
                                                    (str(work_id), int(item["revision"]))).fetchone()
                                if action and action[5] == "pending":
                                    attempted_work.add(str(work_id))
                                    attempted += 1
                                    held += int(_attempt_hold(client, db, action, start, budget_seconds))
                after = item["id"]
                db.execute("INSERT INTO sweep_state(name,cursor) VALUES('lead',?) "
                           "ON CONFLICT(name) DO UPDATE SET cursor=excluded.cursor", (str(after),))
                db.commit()
                if max_holds and attempted >= max_holds and hold_stalled:
                    complete_page = False
                    break
            if complete_page and (after is None or len(rows) < 100):
                db.execute("INSERT INTO sweep_state(name,cursor) VALUES('lead',NULL) "
                           "ON CONFLICT(name) DO UPDATE SET cursor=NULL")
                db.commit()
                break
        print(json.dumps({"type": "oversight_sweep_complete", "pages": pages,
                          "holds_completed": held}, separators=(",", ":")), flush=True)
        return {"pages": pages, "holds_completed": held}
    finally:
        db.close()
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, help="private durable SQLite alert ledger")
    parser.add_argument("--idle-seconds", type=int, default=1800)
    parser.add_argument("--max-pages", type=int, default=2)
    parser.add_argument("--budget-seconds", type=int, default=60)
    parser.add_argument("--hold-stalled", action="store_true", help="allow bounded lead stop commands")
    parser.add_argument("--grace-seconds", type=int, default=300)
    parser.add_argument("--max-holds", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        sweep(Client(os.environ.get("COORDINATION_DSN", "")), args.ledger, idle_seconds=args.idle_seconds,
              max_pages=args.max_pages, hold_stalled=args.hold_stalled,
              max_holds=args.max_holds, budget_seconds=args.budget_seconds, grace_seconds=args.grace_seconds)
    except Exception as exc:
        print(json.dumps({"type": "oversight_failed", "error": type(exc).__name__, "check": "lead libpq service and private ledger path"}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
