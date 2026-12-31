"""After a restore, nothing is read and nothing goes out until it is known that no withdrawal was lost.

A backup is older than the database it replaces. What was asked or answered since is missed work and shows as such. A
withdrawal made since is worse: an entry hidden from a partner is visible again, a revoked grant works again, and nothing in
the restored database says so. So each change of access is numbered and sealed in the database (migration 012) and copied to
a file outside it, the witness. The database is trusted while it holds the witness's last change with the same seal.

Not so, or the witness missing or not understood: reads for a partner and effects under a grant stay closed (``require``).
What still works: bringing things in, revoking, reconciling, the status. ``replay`` makes the lost withdrawals again from the
witness and proves the result by the seal. It never guesses: a database whose history differs stays closed.

With MINIMOI_GRANT_WITNESS_FILE not set, nothing is asked and nothing changes. The copy is taken about once a minute, so a
withdrawal made in the last minute before a loss can be missing from it: that is this check's limit.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path

from core import stop

FILE = "MINIMOI_GRANT_WITNESS_FILE"
SCHEMA = "minimoi.access-witness.v1"
CLOSED = "access_state_unconfirmed"
_log = logging.getLogger("cube.restore")


class Closed(RuntimeError):
    """This database is not known to hold every withdrawal, so nothing is read from it for a partner."""


class WitnessError(ValueError):
    pass


def _seal(before, kind, key) -> str:
    return hashlib.sha256(f"{before}\n{kind}\n{key}".encode()).hexdigest()


def read(path) -> dict:
    """The witness, its own seals checked: a line changed or taken out in the middle is not believed."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        chain = ""
        if doc["schema"] != SCHEMA or not isinstance(doc["changes"], list) or doc["no"] != len(doc["changes"]):
            raise WitnessError("not a witness file")
        for c in doc["changes"]:
            chain = _seal(chain, c["kind"], c["key"])
            if chain != c["chain"]:
                raise WitnessError("a change does not match its seal")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WitnessError(f"the witness cannot be read ({type(exc).__name__})") from None
    return doc


def _last(doc) -> str:
    return doc["changes"][-1]["chain"] if doc["changes"] else ""


def _ready(cur) -> bool:
    cur.execute("SELECT to_regclass('guild.access_changes') IS NOT NULL AS there")
    return bool(cur.fetchone()["there"])


def why(cur, environ=None) -> str | None:
    """Why this database is not to be trusted with who may do what, or None. ``cur`` gives rows as dicts."""
    path = (os.environ if environ is None else environ).get(FILE)
    if not path:
        return None
    try:
        doc = read(path)
    except WitnessError:
        return "witness_unreadable"
    if not _ready(cur):
        return "not_recorded_here"
    if not doc["no"]:
        return None
    cur.execute("SELECT chain FROM guild.access_changes WHERE no = %s", (doc["no"],))
    row = cur.fetchone()
    return "withdrawals_missing" if row is None else None if row["chain"] == _last(doc) else "history_differs"


def require(cur, environ=None) -> None:
    code = why(cur, environ)
    if code:
        _log.warning("restore: reads stay closed (%s)", code)
        raise Closed(code)


def _doc(changes) -> dict:
    return {"schema": SCHEMA, "no": len(changes), "at": stop._now(), "changes": changes}


def _since(cur, no) -> list[dict]:
    cur.execute("SELECT no, kind, key, chain FROM guild.access_changes WHERE no > %s ORDER BY no", (no,))
    return [{"kind": r["kind"], "key": r["key"], "chain": r["chain"]} for r in cur.fetchall()]


def create(record, path) -> dict:
    """The first witness of a host, from a database known to be right. Never over one that is there."""
    with stop._locked(path):
        if Path(path).exists():
            raise WitnessError("there is already a witness file")
        doc = _doc(record._run(lambda cur: _since(cur, 0)))
        stop._write(path, doc)
        return doc


def refresh(record, environ=None) -> int | None:
    """Copy what was withdrawn since. A database that is behind or differs never overwrites the witness: that is when it
    is needed. Returns how many were added, or None when the state is not trusted."""
    path = (os.environ if environ is None else environ).get(FILE)
    if not path:
        return 0
    with stop._locked(path):
        def q(cur):
            code = why(cur, {FILE: path})
            return (code, [] if code else _since(cur, read(path)["no"]))
        code, new = record._run(q)
        if code:
            _log.warning("restore: the witness was not renewed (%s)", code)
            return None
        if new:
            stop._write(path, _doc(read(path)["changes"] + new))
        return len(new)


def replay(record, path) -> int:
    """Make again, in one transaction, the changes the restored database does not have. All of them with the seal the
    witness holds, or none. Returns how many."""
    with stop._locked(path):
        changes = read(path)["changes"]

        def q(cur):
            if not _ready(cur):
                raise WitnessError("migration 012 is not applied here")
            cur.execute("SELECT pg_advisory_xact_lock(731241939)")
            cur.execute("SELECT no, chain FROM guild.access_changes ORDER BY no DESC LIMIT 1")
            last = cur.fetchone() or {"no": 0, "chain": ""}
            if last["no"] and (last["no"] > len(changes) or changes[last["no"] - 1]["chain"] != last["chain"]):
                raise WitnessError("this database's changes are not the beginning of the witness's: look at both by hand")
            for no, c in enumerate(changes[last["no"]:], last["no"] + 1):
                key = json.loads(c["key"])
                if c["kind"] == "readers":
                    cur.execute("UPDATE guild.occurrences SET readers = %s WHERE source = %s AND source_id = %s AND revision = %s",
                                (key["readers"], key["source"], key["id"], key["revision"]))
                else:
                    cur.execute("SELECT to_regclass('guild.mc_action_grants') IS NOT NULL AS there")
                    if cur.fetchone()["there"]:
                        cur.execute("UPDATE guild.mc_action_grants SET revoked_at = COALESCE(revoked_at, clock_timestamp()) "
                                    "WHERE grant_id = %s", (key["grant"],))
                cur.execute("SELECT count(*) AS n FROM guild.access_changes WHERE no = %s", (no,))
                if not cur.fetchone()["n"]:                  # nothing here to change (it came after the backup): still on record
                    cur.execute("SELECT guild.access_changed(%s, %s)", (c["kind"], c["key"]))
                cur.execute("SELECT chain FROM guild.access_changes WHERE no = %s", (no,))
                if cur.fetchone()["chain"] != c["chain"]:
                    raise WitnessError("a change made again does not match its seal: nothing was changed")
            return len(changes) - last["no"]
        return record._run(q)
