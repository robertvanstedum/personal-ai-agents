#!/usr/bin/env python3
"""Give the Action Log's permissions to the seats that use it, or take them away (specs/action-log.md, production steps).

    python3 -B scripts/operations/action_log_seats.py on  --bindings <the task service's bindings.json> --environment prod
    python3 -B scripts/operations/action_log_seats.py off --bindings <the same file> --environment prod

on:  Master Craftsman's and Chief of Staff's seats may read and write; the worker's seat (outbox-drainer) may only deliver
     reminders. off: the permission is removed from every seat.

Run it as root on the host, by hand. The task service reads the file when it starts, so restart it afterwards. A task
service older than the Action Log refuses to start on a file that names the permission: put the new code there before
``on``, and run ``off`` before going back to older code.

Changes nothing else in the file, keeps its owner and mode, and replaces it whole. Refuses, changing nothing, unless each
seat has exactly one live record in that environment. Prints seat names and permissions only.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

GRANTS = {("mc", "agent"): ["read", "write"], ("cos", "agent"): ["read", "write"],
          ("outbox-drainer", "platform"): ["deliver"]}


def change(records: list, environment: str, on: bool) -> tuple[list, list]:
    """The records with the permissions as asked, and one line for each seat."""
    records, said = [dict(r) for r in records], []
    if not on:
        for record in records:
            if record.pop("action_log", None) is not None:
                said.append(f"{record['seat']}: removed")
        return records, said or ["no seat held the permission"]
    for (seat, origin), grant in GRANTS.items():
        found = [r for r in records if r.get("seat") == seat and r.get("origin") == origin
                 and r.get("environment") == environment and not r.get("revoked_at")]
        if len(found) != 1:
            raise SystemExit(f"{seat}: {len(found)} live records in {environment}, expected one. Nothing was changed.")
        found[0]["action_log"] = grant
        said.append(f"{seat}: {', '.join(grant)}")
    return records, said


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("on", "off"))
    parser.add_argument("--bindings", type=Path, required=True)
    parser.add_argument("--environment", choices=("prod", "staging", "dev"), required=True)
    args = parser.parse_args(argv)
    before = args.bindings.stat()
    records, said = change(json.loads(args.bindings.read_text("utf-8")), args.environment, args.mode == "on")
    fd, name = tempfile.mkstemp(dir=args.bindings.parent, prefix=".bindings-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(records, out, indent=1)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, before.st_mode & 0o777)
        os.chown(name, before.st_uid, before.st_gid)
        os.replace(name, args.bindings)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    print("\n".join(said))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
