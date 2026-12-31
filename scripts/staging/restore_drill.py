#!/usr/bin/env python3
"""The restore drill on a copy of a real database (docs/HARDENING.md). Run by restore_drill.sh, inside a throwaway container.

    restore_drill.py lose      take the witness, then withdraw access in the "live" copy after its backup was made
    restore_drill.py return    the backup is back: prove it is closed, make the withdrawals again, prove it is open

Prints counts and times, never a word of what is in the database. Exit 1 when anything does not hold."""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import occurrences  # noqa: E402
from core.cube import restore, where  # noqa: E402

FOLDER = Path(os.environ.get("DRILL_FOLDER", "/drill"))
WITNESS, NOTES = FOLDER / "witness.json", FOLDER / "drill.json"


def say(what, held, started=None):
    print(f"{'HOLDS ' if held else 'FAILED'} {what}" + (f" · {time.monotonic() - started:.2f} s" if started else ""), flush=True)
    return bool(held)


def lose(record):
    restore.create(record, WITNESS)

    def q(cur):
        cur.execute("SELECT max(no) AS no FROM guild.occurrences WHERE source = 'note' AND 'mc' = ANY(readers)")
        no = cur.fetchone()["no"]
        cur.execute("UPDATE guild.occurrences SET readers = '{cos}' WHERE no = %s", (no,))
        cur.execute("""UPDATE guild.mc_action_grants SET revoked_at = clock_timestamp() WHERE grant_id = (SELECT grant_id
            FROM guild.mc_action_grants WHERE revoked_at IS NULL ORDER BY created_at DESC LIMIT 1) RETURNING grant_id""")
        grant = cur.fetchone()
        return {"no": no, "grant": grant and str(grant["grant_id"])}
    noted = record._run(q)
    NOTES.write_text(json.dumps(noted))
    want = 1 + bool(noted["grant"])
    return [say(f"{want} withdrawals after the backup are in the witness", restore.refresh(record, {restore.FILE: str(WITNESS)}) == want)]


def back(record):
    noted, env = json.loads(NOTES.read_text()), {restore.FILE: str(WITNESS)}
    revoked = lambda: not noted["grant"] or record._run(lambda c: (c.execute(          # noqa: E731
        "SELECT revoked_at IS NOT NULL AS r FROM guild.mc_action_grants WHERE grant_id = %s", (noted["grant"],)), c.fetchone()["r"])[1])
    out = [say("without the check the hidden entry would be open again, and the approval valid", record.one("mc", noted["no"]) is not None
               and (not noted["grant"] or not revoked()))]
    os.environ.update(env)
    t = time.monotonic()
    out.append(say("the restored database is seen as behind", record._run(restore.why) == "withdrawals_missing", t))
    closed = 0
    for reader in ("mc", "cos"):
        for ask in (lambda: record.one(reader, noted["no"]), lambda: record.waiting(reader), lambda: record.pending(reader)):
            try:
                ask()
            except restore.Closed:
                closed += 1
        out.append(say(f"{reader} is told that the record could not be read", "could not be read" in where.where(reader, record).text))
    out.append(say("all six reads tried stay closed", closed == 6))
    out.append(say("it cannot overwrite the witness", restore.refresh(record) is None))
    t = time.monotonic()
    out.append(say("the lost withdrawals are made again", restore.replay(record, WITNESS) == 1 + bool(noted["grant"]), t))
    t = time.monotonic()
    out.append(say("it opens", record._run(restore.why) is None, t))
    out.append(say("the entry is hidden from the one and open to the other", record.one("mc", noted["no"]) is None
                   and record.one("cos", noted["no"]) is not None))
    out.append(say("the approval is revoked", revoked()))
    return out


if __name__ == "__main__":
    results = {"lose": lose, "return": back}[sys.argv[1]](occurrences.record())
    sys.exit(0 if all(results) else 1)
