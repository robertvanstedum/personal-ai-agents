#!/usr/bin/env python3
"""Set one route's per-item cap in a host's delegation authority file (authority.*.json).

The authority file is host configuration, not in the image: staging reads /opt/minimoi-staging/runtime/authority.dev.json
(mounted at /run/minimoi/runtime), production whatever MINIMOI_MC_DELEGATION_AUTHORITY_FILE / MINIMOI_RUNTIME_AUTHORITY_FILE
name. A per-item cap is the owner's value: change it only on the owner's word.

    python3 set_route_item_cap.py FILE ROUTE AMOUNT

Only the route's "per_item" number changes; everything else stays byte for byte. It refuses a cap above the route's
per_day, writes a timestamped backup next to the file, replaces the file atomically with its mode and owner, and prints
the before and after. The services read the authority when they start: restart the portal, supervisor and partnership
worker afterwards.

Example (Robert, 10 Dec 2026: a Claude Code build may cost up to $10):
    python3 set_route_item_cap.py /opt/minimoi-staging/runtime/authority.dev.json claude-code.subscription 10
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time

_PER_ITEM = re.compile(r'("per_item"\s*:\s*)(-?[0-9]+(?:\.[0-9]+)?)')


def _object_span(text: str, route: str):
    """(start, end) of the route's own object in ``routes``, by bracket matching outside strings; None if not found."""
    routes_at = text.find('"routes"')
    key = text.find(json.dumps(route) + ":", routes_at if routes_at >= 0 else 0)
    start = text.find("{", key) if key >= 0 else -1
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            esc, in_str = (False, in_str) if esc else (c == "\\", c != '"')
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return start, i + 1
    return None


def set_cap(path: str, route: str, amount: float) -> tuple[float | None, float]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    routes = json.loads(text).get("routes")
    if not isinstance(routes, dict) or not isinstance(routes.get(route), dict):
        raise SystemExit(f"route {route!r} is not in {path}")
    r = routes[route]
    if not (math.isfinite(amount) and 0 < amount <= 10 ** 6) or round(amount, 4) != amount:
        raise SystemExit("the cap must be above zero, at most 1000000, with at most four decimals")
    if r.get("per_day") is not None and amount > r["per_day"]:
        raise SystemExit(f"{amount} is above the route's per_day {r['per_day']}: the authority would refuse it")
    if not isinstance(r.get("per_item"), (int, float)) or isinstance(r.get("per_item"), bool):
        raise SystemExit(f"route {route!r} has no numeric per_item to change")
    span = _object_span(text, route)
    m = _PER_ITEM.search(text, *span) if span else None
    if m is None:
        raise SystemExit(f"route {route!r} has no per_item to change")
    new_text = text[:m.start(2)] + repr(float(amount)) + text[m.end(2):]
    after = json.loads(new_text)["routes"]
    if after[route] != {**r, "per_item": float(amount)} or {k: v for k, v in after.items() if k != route} \
            != {k: v for k, v in routes.items() if k != route} or json.loads(new_text).keys() != json.loads(text).keys():
        raise SystemExit("the edit would change more than this route's per_item; nothing written")
    st = os.stat(path)
    if (st.st_uid, st.st_gid) != (os.getuid(), os.getgid()) and os.geteuid() != 0:
        raise SystemExit("cannot keep the file's owner: run as its owner or with sudo; nothing written")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    shutil.copy2(path, "%s.before-%s-%d" % (path, stamp, os.getpid()))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".authority-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.chmod(tmp, st.st_mode & 0o7777)
        if (st.st_uid, st.st_gid) != (os.getuid(), os.getgid()):
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return r.get("per_item"), float(amount)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Set one route's per-item cap in a delegation authority file.")
    ap.add_argument("file")
    ap.add_argument("route")
    ap.add_argument("amount", type=float)
    a = ap.parse_args(argv)
    before, after = set_cap(a.file, a.route, a.amount)
    print(json.dumps({"event": "route_item_cap_set", "file": a.file, "route": a.route, "before": before, "after": after}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
