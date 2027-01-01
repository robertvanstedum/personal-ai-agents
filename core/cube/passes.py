"""The timer: every five minutes, compare what is owed with what arrived, then say whether this installation is well.

Any process with the record may run it, and more than one should: the portal and the supervisor each start one, so the
status goes on when either is down. A lock in the database lets one pass through at a time, and a pass made a moment ago
by another process is not made again.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from core import restore

from . import OBLIGATIONS, STATUS, enabled, judgments, obligations, status, warn

EVERY_S = 300
LOCK = 731241938
_log = logging.getLogger("cube.passes")
PLACES = {"ec2": "production", "dev": "staging"}             # the same hosts, in words the owner reads


def host(environ=None) -> str:
    """This host by the name its own watchdog signs with (scripts/jobs/host_watchdog.sh): production's is ``ec2``."""
    env = os.environ if environ is None else environ
    return "ec2" if env.get("MINIMOI_ROLE") == "production" else "dev"


def once(record, *, owed=True, well=True, judged=False, where="dev", every_s=EVERY_S):
    """One pass, or None when another process has just made one. The comparison is kept even if the status fails."""
    def turn(cur):
        cur.execute("SELECT pg_try_advisory_xact_lock(%s) AS mine", (LOCK,))
        if not cur.fetchone()["mine"]:
            return None
        table, at = ("status_passes", "as_of") if well else ("verifier_runs", "finished_at")
        cur.execute(f"SELECT max({at}) > clock_timestamp() - make_interval(secs => %s) AS done FROM guild.{table}", (every_s * 0.8,))
        if cur.fetchone()["done"]:
            return None
        out = {}
        for name, on, make in (("judgments", judged and judgments.ready(cur), judgments.bring), ("verifier", owed, obligations.verify),
                               ("status", well, lambda c: status.keep(c, status.compute(c, host=where)))):
            if not on:
                continue
            cur.execute("SAVEPOINT part")
            try:
                out[name] = make(cur)
                cur.execute("RELEASE SAVEPOINT part")
            except Exception as exc:
                cur.execute("ROLLBACK TO SAVEPOINT part")
                out[name] = None
                _log.warning("cube: %s not made (%s)", name, type(exc).__name__)
        return out
    return record._run(turn)


def start(environ=None, *, every_s=EVERY_S, wait=time.sleep):
    """The thread, or None when both are switched off."""
    owed, well = enabled(OBLIGATIONS, environ), enabled(STATUS, environ)
    if not (owed or well):
        return None
    judged = enabled(judgments.JUDGMENTS, environ)
    warned = well and enabled(warn.NOTIFY, environ)

    def run():
        from core import occurrences
        while True:
            try:
                restore.refresh(occurrences.record(), environ)
            except Exception as exc:
                _log.warning("cube: the access witness was not renewed (%s)", type(exc).__name__)
            try:
                record = occurrences.record()
                made = once(record, owed=owed, well=well, judged=judged, where=host(environ), every_s=every_s)
                if warned and made and made.get("status"):          # after the pass is stored; only by who made it
                    warn.after(record, made["status"], where=PLACES[host(environ)], environ=environ)
            except Exception as exc:
                _log.warning("cube: pass failed (%s)", type(exc).__name__)
            wait(every_s / 5)
    thread = threading.Thread(target=run, name="cube-passes", daemon=True)
    thread.start()
    return thread
