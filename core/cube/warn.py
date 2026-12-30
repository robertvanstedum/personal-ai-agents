"""What happens when the status is not "well" (contracts section 7). Runs right after each pass, in the process that made it.

    a known fault          the partners and the owner are told at once, once per incident
    cannot say             the partners are told after 30 minutes. The owner is told by the OUTSIDE service, which has
                           heard no "well" for 60 minutes; that holds also when this whole host is down
    well                   the outside service hears it, and open incidents close

The outside service hears one thing: "well", or a line that is not one. Its failure route is never used, because that
pages at once and the time is counted from the last "well". Its address is a stored secret (core/jobs/deadman); with none
stored nothing is sent. Partners are told through the record both read. The owner is sent words by core/owner_telegram,
which off production writes to a test file. Off unless MINIMOI_CUBE_NOTIFY=1.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

NOTIFY = "MINIMOI_CUBE_NOTIFY"
CHECK = "cube-status"                             # the name the outside service's address is stored under
PARTNERS_AFTER = timedelta(minutes=30)
RETRY_AFTER, ATTEMPTS = timedelta(minutes=15), 8  # only for a notice that was refused, so nothing of it went
TEST_HOURS = (14, 24)                             # UTC: the daily test of the route never wakes the owner
CANNOT_SAY = "cannot_say"
_log = logging.getLogger("cube.warn")


def notify(record, sender, level, reason_code, text, dedupe_key) -> str:
    """One message to the owner: ``sent``, ``refused`` or ``unknown``. The same key is sent once; a refusal, where nothing
    went, may be tried again later. The row is there before anything is sent."""
    text = text if len(text) <= 400 else text[:399].rstrip() + "…"

    def claim(cur):
        cur.execute("""INSERT INTO guild.owner_notices (level, reason_code, text, dedupe_key) VALUES (%s, %s, %s, %s)
            ON CONFLICT (dedupe_key) DO UPDATE SET at = clock_timestamp(), outcome = 'unknown', attempts = guild.owner_notices.attempts + 1
                WHERE guild.owner_notices.outcome = 'refused' AND guild.owner_notices.attempts < %s
                  AND guild.owner_notices.at < clock_timestamp() - %s
            RETURNING id""", (level, reason_code, text, dedupe_key, ATTEMPTS, RETRY_AFTER))
        mine = cur.fetchone()
        if mine:
            return mine["id"], None
        cur.execute("SELECT outcome FROM guild.owner_notices WHERE dedupe_key = %s", (dedupe_key,))
        return None, cur.fetchone()["outcome"]
    mine, before = record._run(claim)
    if mine is None:
        return before
    try:
        answer = sender.send(text, ref=dedupe_key)
    except Exception as exc:
        answer = {"state": "unknown", "code": type(exc).__name__}
    record._run(lambda cur: cur.execute("UPDATE guild.owner_notices SET outcome = %s, code = %s WHERE id = %s",
                                        (answer["state"], str(answer.get("code") or "")[:64], mine)))
    return answer["state"]


def signal(well, environ=None, *, get=None, url_for=None) -> str:
    """Tell the outside service: only a True is a "well". Never raises and never names the address."""
    from core.jobs import deadman
    try:
        url = (url_for or deadman.url_for)(CHECK, env=os.environ if environ is None else environ)
        if not url:
            return deadman.NOT_CONFIGURED
        url = url.strip()
        if not deadman.valid(url):
            return deadman.INVALID
        return deadman.SENT if (get or deadman._get)(url if well is True else url + "/log", 10.0) == 200 else deadman.NOT_SENT
    except Exception:                             # the text of the exception can hold the address
        return deadman.NOT_SENT


def causes(doc) -> dict:
    """{cause: impact} of what is wrong now. Known faults by name; only without any, the one cause "cannot say"."""
    faults = {name: i["why"] for name, i in doc["inputs"].items() if i["ok"] is False}
    if faults or doc["well"] is True:
        return faults
    return {CANNOT_SAY: "; ".join(doc["reasons"])}


def _incidents(cur, doc, now):
    """Open, keep and close; returns (open rows, rows closed now)."""
    found = causes(doc)
    for cause, impact in found.items():
        cur.execute("""INSERT INTO guild.incidents (cause, first_detected_at, impact) VALUES (%s, %s, %s)
            ON CONFLICT (cause) WHERE resolved_at IS NULL DO UPDATE SET impact = EXCLUDED.impact""", (cause, now, impact[:400]))
    # A fault is over when its input passes again; one that merely became unreadable is not known to be over.
    passing = [n for n, i in doc["inputs"].items() if i["ok"] is True] + ([CANNOT_SAY] if CANNOT_SAY not in found else [])
    cur.execute("UPDATE guild.incidents SET resolved_at = %s WHERE resolved_at IS NULL AND cause = ANY(%s) RETURNING *", (now, passing))
    closed = cur.fetchall()
    cur.execute("SELECT * FROM guild.incidents WHERE resolved_at IS NULL ORDER BY id")
    return cur.fetchall(), closed


def _say(cause) -> str:
    return "Whether this installation is well cannot be said" if cause == CANNOT_SAY else f"This installation is NOT well ({cause})"


def after(record, doc, *, where="dev", sender=None, environ=None, now=None, outside=signal) -> dict:
    """Everything that follows one stored status. Each part is tried apart: a failed message never stops the signal."""
    now, out = now or datetime.now(timezone.utc), {}

    def part(name, run):
        try:
            out[name] = run()
        except Exception as exc:
            out[name] = None
            _log.warning("cube: %s failed (%s)", name, type(exc).__name__)

    def tell():
        opened, closed = record._run(lambda cur: _incidents(cur, doc, now))
        told = []
        for i in opened:
            since = f"since {i['first_detected_at'].astimezone(timezone.utc):%d %b %H:%M} UTC"
            if i["partners_told_at"] is None and (i["cause"] != CANNOT_SAY or now - i["first_detected_at"] >= PARTNERS_AFTER):
                record.ingest("status", f"incident:{i['id']}", "open", "status", author="platform", happened_at=i["first_detected_at"],
                              body=f"{_say(i['cause'])}, {since}: {i['impact']}.", pointer="guild.incidents")
                record._run(lambda cur, no=i["id"]: cur.execute("UPDATE guild.incidents SET partners_told_at = %s WHERE id = %s", (now, no)))
                told.append(i["cause"])
            if i["cause"] != CANNOT_SAY:
                notify(record, sender, "fault", i["cause"], f"MiniMoi ({where}): {i['cause'].replace('_', ' ')} is not well "
                       f"{since}. {i['impact']}.", f"incident:{i['id']}")
        for i in closed:
            if i["partners_told_at"] is not None:
                record.ingest("status", f"incident:{i['id']}", "resolved", "status", author="platform", happened_at=now,
                              body=f"Over: {_say(i['cause'])}. It lasted from {i['first_detected_at'].astimezone(timezone.utc):%d %b %H:%M} "
                                   f"to {now:%d %b %H:%M} UTC.", pointer="guild.incidents")
        return told

    def route():
        if not TEST_HOURS[0] <= now.hour < TEST_HOURS[1]:
            return "not now"
        return notify(record, sender, "test", "route_test", f"MiniMoi ({where}): daily test of the warning route. Nothing is wrong.",
                      f"route_test:{now:%Y-%m-%d}")
    if sender is None:
        from core import owner_telegram
        sender = owner_telegram.from_environ(environ, partner="mc")
    part("outside", lambda: outside(doc["well"], environ))
    part("told", tell)
    part("route", route)
    return out
