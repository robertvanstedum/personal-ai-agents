"""Stop: bar new work and new effects, for one piece of work, one seat, or the whole installation (contracts section 9).

The authority is one small file on the host, not the database, so a stop can be set, and holds, with the database down,
and is still there after a reboot. Every place that hands out work or lets an effect go ahead asks here first, at that
moment (``reason``). It is read each time: nothing is cached.

It fails closed. Once a host has MINIMOI_STOP_FILE, a file that is missing, unreadable or not understood stops everything:
"no stops" is something the file says. With no setting, nothing is asked and nothing changes.

A stop never says that work HAS stopped. What was already sent out may still be running: ``standing`` names it, and says
"stopped" only when none is left. Status, results, cancelling and reconciling stay open throughout.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

FILE = "MINIMOI_STOP_FILE"
SCHEMA = "minimoi.stops.v1"
KINDS = ("installation", "work", "seat")
UNREADABLE = "stop_state_unreadable"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}")


class StopError(ValueError):
    pass


def _names(kind, ident) -> bool:
    """The one rule for what a stop names, for a file that is read and a stop that is set."""
    return kind in KINDS and isinstance(ident, str) and bool(_ID.fullmatch(ident)) and (kind != "installation" or ident == "all")


def _clean(doc):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or type(doc.get("revision")) is not int \
            or doc["revision"] < 1 or not isinstance(doc.get("stops"), list) or not isinstance(doc.get("history", []), list):
        raise StopError("not a stop file")
    for s in doc["stops"]:
        if not isinstance(s, dict) or not _names(s.get("kind"), s.get("id")):
            raise StopError("a stop is not understood")
    return doc


def read(path) -> dict:
    try:
        return _clean(json.loads(Path(path).read_text("utf-8")))
    except (OSError, ValueError) as exc:
        raise StopError(f"unreadable ({type(exc).__name__})") from None


def reason(*, work=(), seat=(), environ=None) -> str | None:
    """Why this may not start now, or None. ``work`` and ``seat``: every name the caller knows it by."""
    path = (os.environ if environ is None else environ).get(FILE)
    if not path:
        return None
    try:
        stops = read(path)["stops"]
    except StopError:
        return UNREADABLE
    names = {"work": {str(w) for w in work if w}, "seat": {str(s) for s in seat if s}}
    for s in stops:
        if s["kind"] == "installation" or s["id"] in names[s["kind"]]:
            return "stopped_" + s["kind"]
    return None


def named(environ=None) -> tuple[list, list]:
    """The work and the seats a stop names, so whoever picks the next job can leave them out and go on to other work.
    Ask ``reason()`` first: a file that cannot be read names nothing here."""
    path = (os.environ if environ is None else environ).get(FILE)
    try:
        stops = read(path)["stops"] if path else []
    except StopError:
        stops = []
    return [s["id"] for s in stops if s["kind"] == "work"], [s["id"] for s in stops if s["kind"] == "seat"]


@contextlib.contextmanager
def _locked(path):
    with open(str(path) + ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _write(path, doc):
    path, temp = Path(path), Path(str(path) + ".new")
    try:
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, 0o644)                          # containers that run as another user read it; only this one writes
        os.replace(temp, path)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create(path) -> dict:
    """An empty stop file, for a host that has none. Never over one that is there."""
    with _locked(path):
        if Path(path).exists():
            raise StopError("there is already a stop file")
        doc = {"schema": SCHEMA, "revision": 1, "stops": [], "history": []}
        _write(path, doc)
        return doc


def put(path, kind, ident, by) -> dict:
    """Stop this. When it cannot be written, a full disk for one, the file is moved aside, which stops everything: a stop
    that was asked for never fails open. That needs no space."""
    ident = "all" if kind == "installation" else str(ident or "")
    if not _names(kind, ident) or not _ID.fullmatch(str(by or "")):
        raise StopError("a stop names installation, work or seat, an id, and who set it")
    try:
        with _locked(path):
            doc = read(path)
            if not any((s["kind"], s["id"]) == (kind, ident) for s in doc["stops"]):
                doc["revision"] += 1
                doc["stops"].append({"kind": kind, "id": ident, "by": by, "at": _now(), "revision": doc["revision"]})
                _write(path, doc)
            return doc
    except (OSError, StopError) as exc:
        with contextlib.suppress(OSError):
            os.replace(path, str(path) + ".aside")
        try:
            read(path)
        except StopError:
            pass                                       # gone or unreadable: every reader now bars new work
        else:
            raise StopError(f"NOT STOPPED. The stop file could be neither written nor moved ({exc}). Only the stops that "
                            f"were set before still hold. Remove {path} by hand to stop everything") from None
        raise StopError(f"it could not be written ({exc}), so EVERYTHING is stopped until the file is put right") from None


def lift(path, kind, ident, by) -> dict:
    ident = "all" if kind == "installation" else str(ident or "")
    if not _ID.fullmatch(str(by or "")):
        raise StopError("say who lifts it")
    with _locked(path):
        doc = read(path)
        gone = [s for s in doc["stops"] if (s["kind"], s["id"]) == (kind, ident)]
        if not gone:
            raise StopError("there is no such stop")
        doc["revision"] += 1
        doc["stops"] = [s for s in doc["stops"] if s not in gone]
        doc["history"] = (doc.get("history") or [])[-199:] + [{**gone[0], "lifted_by": by, "lifted_at": _now()}]
        _write(path, doc)
        return doc


RUNNING = (
    ("delegated job", "guild.mc_delegations",
     "SELECT job_id AS id FROM guild.mc_delegations WHERE state IN ('claimed', 'running', 'unknown') ORDER BY created_at"),
    ("partner action", "guild.mc_action_receipts",
     "SELECT operation_id::text AS id FROM guild.mc_action_receipts WHERE state IN ('dispatched', 'unknown') ORDER BY created_at"),
)


def standing(cur, environ=None) -> dict:
    """What a stop of the whole installation has reached, inside the caller's transaction: {barred, left, not_read, say}.
    A merge under way is not listed: the work threads hold it, and this names that as not read."""
    barred, left, not_read = reason(environ=environ), [], ["merges under way (work threads)"]
    for name, table, query in RUNNING:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS there", (table,))
        if not cur.fetchone()["there"]:
            not_read.append(name + "s")
            continue
        cur.execute(query)
        left += [f"{name} {r['id']}" for r in cur.fetchall()]
    if barred == UNREADABLE:
        say = ("The stop file CANNOT BE READ, so whether a stop was set is not known. New work is barred to be safe; running "
               f"work was not told to end ({len(left)} not finished).")
    elif barred is None:
        say = "Not stopped."
    elif left:
        say = f"New work is barred. CANCELLATION PENDING for {len(left)}: " + ", ".join(left[:10]) + "."
    else:
        say = "New work is barred, and nothing that can be read here is still running. Not read: " + ", ".join(not_read) + "."
    return {"barred": barred, "left": left, "not_read": not_read, "say": say}
