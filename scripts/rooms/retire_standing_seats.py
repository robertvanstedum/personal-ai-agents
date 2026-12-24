#!/usr/bin/env python3
"""Retire, or put back, the standing meeting sessions of Claude Code and Codex on the workstation.

  retire_standing_seats.py --root R retire  [--apply]
  retire_standing_seats.py --root R restore --from R/retired-YYYYMMDD [--apply]

R is the production rooms folder on the workstation (the one that holds config.json, ledger and plists).
Without --apply it prints what it would do and changes nothing.

retire:  stops the five launch jobs (two sessions, two connectors, the monitor), moves their launch files, the
         sessions' saved history and the ledger into R/retired-<date>, and takes the two entries out of the job
         watchdog's list (a copy of the list is kept beside it). Nothing is deleted.
restore: moves everything back, restores the watchdog list and starts the jobs again.

Why (24 December 2026, owner decision, issue 973): one session per agent answered in every meeting since
30 November, so replies carried weeks of context and were out of date. A fresh session per meeting turn replaces it.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "ai.minimoi.production.rooms"
LABELS = [f"{PREFIX}.{a}.{k}" for a in ("claude-code", "codex") for k in ("connection", "connector")] + [f"{PREFIX}.monitor"]
JOB_IDS = ("rooms-production-claude-code", "rooms-production-codex")
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
REGISTRY = "watchdog-config/scheduled_jobs.json"


def history_dirs(root: Path) -> list[Path]:
    """The Claude Code seat keeps its history under the tool's own projects folder, named after the seat's workspace."""
    name = str(root / "workspaces" / "claude-code").replace("/", "-")
    return [Path.home() / ".claude" / "projects" / name]


def moves(root: Path, dest: Path) -> list[tuple[Path, Path]]:
    pairs = [(AGENTS_DIR / f"{label}.plist", dest / "launchagents" / f"{label}.plist") for label in LABELS]
    pairs += [(root / n, dest / n) for n in ("ledger", "state", "claude-session-id")]
    pairs += [(d, dest / "history" / d.name) for d in history_dirs(root)]
    return pairs


def launchctl(*args: str) -> int:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30).returncode


def jobs_of(data):
    return data["jobs"] if isinstance(data, dict) and "jobs" in data else data


def without_seats(data):
    jobs = jobs_of(data)
    if isinstance(jobs, list):
        kept = [j for j in jobs if j.get("id") not in JOB_IDS]
    else:
        kept = {k: v for k, v in jobs.items() if k not in JOB_IDS and v.get("id") not in JOB_IDS}
    if isinstance(data, dict) and "jobs" in data:
        return {**data, "jobs": kept}
    return kept


def retire(root: Path, apply: bool) -> int:
    dest = root / ("retired-" + datetime.now(timezone.utc).strftime("%Y%m%d"))
    if dest.exists():
        print(f"{dest} exists already; stop"); return 2
    registry = root / REGISTRY
    print(f"retire into {dest}")
    for label in LABELS:
        print(f"  stop {label}")
        if apply:
            launchctl("bootout", f"gui/{os.getuid()}/{label}")
    for src, dst in moves(root, dest):
        if not src.exists():
            print(f"  absent, skipped: {src}"); continue
        print(f"  move {src} -> {dst}")
        if apply:
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.move(str(src), str(dst))
    if registry.exists():
        print(f"  watchdog list: drop {', '.join(JOB_IDS)} (copy kept in {dest.name})")
        if apply:
            shutil.copy2(registry, dest / "scheduled_jobs.json")
            registry.write_text(json.dumps(without_seats(json.loads(registry.read_text())), indent=2) + "\n")
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def restore(root: Path, source: Path, apply: bool) -> int:
    if not source.is_dir():
        print(f"{source} is not a folder; stop"); return 2
    print(f"restore from {source}")
    for dst, src in moves(root, source):
        if not src.exists():
            continue
        if dst.exists():
            print(f"  in the way, stop: {dst}"); return 2
        print(f"  move {src} -> {dst}")
        if apply:
            shutil.move(str(src), str(dst))
    saved = source / "scheduled_jobs.json"
    if saved.exists():
        print("  watchdog list: put back")
        if apply:
            shutil.copy2(saved, root / REGISTRY)
    for label in LABELS:
        print(f"  start {label}")
        if apply:
            launchctl("bootstrap", f"gui/{os.getuid()}", str(AGENTS_DIR / f"{label}.plist"))
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", required=True)
    p.add_argument("command", choices=("retire", "restore"))
    p.add_argument("--from", dest="source")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    root = Path(a.root)
    if not (root.is_absolute() and (root / "config.json").exists()):
        print("--root must be the absolute production rooms folder (it holds config.json)"); return 2
    if a.command == "retire":
        return retire(root, a.apply)
    if not a.source:
        p.error("restore needs --from")
    return restore(root, Path(a.source), a.apply)


if __name__ == "__main__":
    sys.exit(main())
