#!/usr/bin/env python3
"""Stop work on this host, and lift it. Standard library only; needs no database and no container.

    stop.py [--file F] show
    stop.py [--file F] create                                     once per host, before MINIMOI_STOP_FILE is set
    stop.py [--file F] set  installation            --by owner    nothing new starts
    stop.py [--file F] set  work T-1a2b3c4d         --by owner    one piece of work
    stop.py [--file F] set  seat codex              --by owner    one agent or runner
    stop.py [--file F] lift installation            --by owner

A stop bars new work. It does not say that running work has ended: the status does.
"""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import stop  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", default=os.environ.get(stop.FILE))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("create")
    for name in ("set", "lift"):
        c = sub.add_parser(name)
        c.add_argument("kind", choices=stop.KINDS)
        c.add_argument("id", nargs="?", default="")
        c.add_argument("--by", required=True)
    a = p.parse_args(argv)
    if not a.file:
        p.error(f"--file or {stop.FILE} is needed")
    try:
        doc = {"show": lambda: stop.read(a.file), "create": lambda: stop.create(a.file),
               "set": lambda: stop.put(a.file, a.kind, a.id, a.by),
               "lift": lambda: stop.lift(a.file, a.kind, a.id, a.by)}[a.cmd]()
    except (stop.StopError, OSError) as exc:
        print(f"stop: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"revision": doc["revision"], "stops": doc["stops"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
