#!/usr/bin/env python3
"""The copy, outside the database, of every withdrawn access (core/cube/restore.py). Needs DATABASE_URL.

    access_witness.py --file F create      once per host, while the database is known to be right; before MINIMOI_GRANT_WITNESS_FILE is set
    access_witness.py --file F check       is every withdrawal in this database? Exit 1 when that is not known
    access_witness.py --file F refresh     copy new withdrawals (the portal does this about once a minute)
    access_witness.py --file F replay      after a restore: make the lost withdrawals again, or change nothing

Never delete or recreate the file to open a restored database: that is the one thing it is there to prevent.
"""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import occurrences  # noqa: E402
from core.cube import restore  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", default=os.environ.get(restore.FILE))
    p.add_argument("cmd", choices=("create", "check", "refresh", "replay"))
    a = p.parse_args(argv)
    if not a.file:
        p.error(f"--file or {restore.FILE} is needed")
    record, env = occurrences.record(), {restore.FILE: a.file}
    try:
        if a.cmd == "create":
            print(f"witness created with {restore.create(record, a.file)['no']} changes")
        elif a.cmd == "refresh":
            added = restore.refresh(record, env)
            print("not renewed: this database is not trusted" if added is None else f"{added} added")
            return int(added is None)
        elif a.cmd == "replay":
            print(f"{restore.replay(record, a.file)} made again")
        code = record._run(lambda cur: restore.why(cur, env))
        print(f"closed: {code}" if code else "open: every withdrawal in the witness is in this database")
        return int(bool(code))
    except (restore.WitnessError, OSError) as exc:
        print(f"access_witness: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
