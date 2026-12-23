#!/usr/bin/env python3
"""Reclaim old operator trees after a successful nightly files backup (#967).

Staging and production use the same rules. Nightly S3 already holds
``files/opt-minimoi-staging.tar.gz`` (Dev) or the dated production copy.
This script only deletes local leftover operator directories.

Keep:

* names matching ``--keep-glob`` (default ``*-clean-*``)
* any directory that contains a ``.keep`` file
* directories newer than ``--min-age-days`` (default 2)

Never touches secrets, data, named Docker volumes, or rollback image tags.
``docker image prune -a`` and ``docker volume prune`` are out of scope.

Dry-run is the default. Pass ``--execute`` to delete. Leave a 5 GiB free
reserve report (``--reserve-gib``); reclaim only increases free space.

  python3 scripts/host/reclaim_operator_trees.py --root /opt/minimoi-staging/operators
  python3 scripts/host/reclaim_operator_trees.py --root /opt/minimoi/operators --execute
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

RESERVE_GIB_DEFAULT = 5
MIN_AGE_DAYS_DEFAULT = 2
KEEP_GLOB_DEFAULT = "*-clean-*"


def dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path, followlinks=False):
        for name in files:
            fp = Path(root) / name
            try:
                total += fp.stat().st_size
            except OSError:
                pass
    return total


def free_bytes(mount: Path) -> int | None:
    try:
        st = os.statvfs(mount)
    except OSError:
        return None
    return st.f_bavail * st.f_frsize


def candidates(root: Path, *, keep_glob: str, min_age_days: int, now: float | None = None) -> list[Path]:
    """Operator dirs that may be deleted. Newest and kept trees are omitted."""
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    min_age = min_age_days * 86400
    out = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        if fnmatch.fnmatch(child.name, keep_glob):
            continue
        if (child / ".keep").exists():
            continue
        try:
            age = now - child.stat().st_mtime
        except OSError:
            continue
        if age < min_age:
            continue
        out.append(child)
    return out


def report_lines(root: Path, found: list[Path], *, execute: bool, reserve_gib: int) -> list[str]:
    lines = [f"root {root}", f"execute {str(execute).lower()}", f"count {len(found)}"]
    total = 0
    for p in found:
        size = dir_size(p)
        total += size
        action = "REMOVE" if execute else "WOULD_REMOVE"
        lines.append(f"{action} {p.name} bytes={size}")
    lines.append(f"total_bytes {total}")
    free = free_bytes(root)
    if free is not None:
        lines.append(f"free_before {free}")
        reserve = reserve_gib * (1 << 30)
        lines.append(f"reserve_bytes {reserve}")
        if free < reserve:
            lines.append("below_reserve yes")
        else:
            lines.append("below_reserve no")
    return lines


def reclaim(root: Path, *, keep_glob: str, min_age_days: int, execute: bool, reserve_gib: int,
            docker_dangling: bool = False) -> int:
    found = candidates(root, keep_glob=keep_glob, min_age_days=min_age_days)
    for line in report_lines(root, found, execute=execute, reserve_gib=reserve_gib):
        print(line, flush=True)
    if execute:
        for p in found:
            shutil.rmtree(p)
            print(f"REMOVED {p.name}", flush=True)
    if docker_dangling:
        cmd = ["docker", "image", "prune", "-f"]
        if not execute:
            print("WOULD_RUN docker image prune -f", flush=True)
        else:
            subprocess.run(cmd, check=False)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--root", required=True, help="operator directory on the host")
    p.add_argument("--keep-glob", default=KEEP_GLOB_DEFAULT)
    p.add_argument("--min-age-days", type=int, default=MIN_AGE_DAYS_DEFAULT)
    p.add_argument("--reserve-gib", type=int, default=RESERVE_GIB_DEFAULT)
    p.add_argument("--execute", action="store_true", help="delete; default is dry-run")
    p.add_argument("--docker-dangling", action="store_true",
                   help="also docker image prune -f (never -a, never volume prune)")
    a = p.parse_args(argv)
    root = Path(a.root)
    if not root.is_dir():
        print(f"missing {root}", file=sys.stderr)
        return 2
    return reclaim(root, keep_glob=a.keep_glob, min_age_days=a.min_age_days,
                   execute=a.execute, reserve_gib=a.reserve_gib, docker_dangling=a.docker_dangling)


if __name__ == "__main__":
    sys.exit(main())
