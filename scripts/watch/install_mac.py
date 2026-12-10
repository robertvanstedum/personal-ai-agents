#!/usr/bin/env python3
"""Install the outside watcher on this Mac (INIT-2026-0029 block 4). Dry run unless ``--execute``.

    venv/bin/python3 scripts/watch/install_mac.py              # say what would be done
    venv/bin/python3 scripts/watch/install_mac.py --execute    # copy, write the LaunchAgent, load it
    venv/bin/python3 scripts/watch/install_mac.py --drill --execute   # one failure on purpose, sent through launchd
    venv/bin/python3 scripts/watch/install_mac.py --uninstall --execute

The watcher is copied to ``~/minimoi-runtime/watcher/<commit>/`` so it keeps running when this checkout changes
or a worktree is removed. Run it again after a change to the watcher or to config/watch.json. It runs with the
Python that runs this installer, which must be one that can read the owner's Telegram entry in the Keychain.

The Mac jobs watchdog reads the job list pinned in the Vault runtime, so it only notices a stopped watcher once that
runtime has been activated again from a checkout whose config/scheduled_jobs.json has ``outside-watch``.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.jobs import alert  # noqa: E402

LABEL = "com.vanstedum.minimoi-watcher"
DRILL_LABEL = "com.vanstedum.minimoi-watcher-drill"
EVERY_S = 900
FILES = ("core/__init__.py", "core/jobs/__init__.py", "core/jobs/alert.py", "core/jobs/status.py",
         "scripts/watch/watch.py", "config/watch.json", "config/watch_drill.json")


def commit() -> str:
    """The commit being installed; "-dirty" when one of the installed files is not as committed."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    dirty = git("status", "--porcelain", "--", *FILES)
    return git("rev-parse", "--short=12", "HEAD") + ("-dirty" if dirty else "")


def copy_release(release: Path) -> None:
    for name in FILES:
        target = release / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)


def agent(release: Path, home: Path, python: str) -> dict:
    log = str(home / "minimoi-staging" / "logs" / f"{LABEL}.log")
    return {
        "Label": LABEL,
        "ProgramArguments": [python, str(release / "scripts" / "watch" / "watch.py"), "run", "--send", "--status"],
        "WorkingDirectory": str(release),
        "EnvironmentVariables": {"MINIMOI_JOBS_ROOT": str(home / "minimoi-staging" / "data" / "jobs"),
                                 "PYTHONDONTWRITEBYTECODE": "1",
                                 # launchd's own PATH has no aws CLI, which reads the s3 records
                                 "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StartInterval": EVERY_S,
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def can_send() -> bool:
    """Whether this Python can read both Telegram entries. The values are not kept or shown."""
    return bool(alert._keychain("bot_token")) and bool(alert._keychain("chat_id"))


def drill_agent(release: Path, home: Path, python: str) -> dict:
    """One run of the drill config in launchd's own context. Its plist stays out of LaunchAgents: no run at login."""
    job = agent(release, home, python)
    del job["StartInterval"]
    job["Label"] = DRILL_LABEL
    job["ProgramArguments"] = [python, str(release / "scripts" / "watch" / "watch.py"), "run", "--send", "--drill",
                               "--config", str(release / "config" / "watch_drill.json"),
                               "--state", str(drill_state(home))]
    return job


def drill_state(home: Path) -> Path:
    return home / "minimoi-staging" / "data" / "watch" / "drill-state.json"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--drill", action="store_true", help="send one failure made on purpose, through launchd")
    args = parser.parse_args(argv)
    home = Path.home()
    plist = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    target = f"gui/{os.getuid()}"

    if args.uninstall:
        print(f"unload {LABEL} and remove {plist}")
        if args.execute:
            subprocess.run(["launchctl", "bootout", f"{target}/{LABEL}"], capture_output=True)
            plist.unlink(missing_ok=True)
        return 0

    release = home / "minimoi-runtime" / "watcher" / commit()
    if args.drill:
        print(f"copy {len(FILES)} files to {release} and run one drill through launchd (sends one message)")
        if not args.execute:
            print("dry run: nothing changed. Add --execute to do it.")
            return 0
        if not can_send():
            print("this Python cannot read the Telegram entries in the Keychain; nothing done")
            return 1
        copy_release(release)
        (home / "minimoi-staging" / "logs").mkdir(parents=True, exist_ok=True)
        drill_state(home).unlink(missing_ok=True)                           # so a repeated drill speaks again
        job = release / "drill.plist"
        with job.open("wb") as handle:
            plistlib.dump(drill_agent(release, home, sys.executable), handle)
        subprocess.run(["launchctl", "bootout", f"{target}/{DRILL_LABEL}"], capture_output=True)
        subprocess.run(["launchctl", "bootstrap", target, str(job)], check=True)
        print(f"started; the outcome is the last line of ~/minimoi-staging/logs/{LABEL}.log")
        return 0
    print(f"copy {len(FILES)} files to {release}")
    print(f"write {plist} (every {EVERY_S // 60} minutes, sends to the owner's Telegram)")
    print(f"load {LABEL}")
    if not args.execute:
        print("dry run: nothing changed. Add --execute to do it.")
        return 0
    if not can_send():
        print("this Python cannot read the Telegram entries in the Keychain; nothing done")
        return 1
    copy_release(release)
    for folder in (plist.parent, home / "minimoi-staging" / "logs"):
        folder.mkdir(parents=True, exist_ok=True)
    with plist.open("wb") as handle:
        plistlib.dump(agent(release, home, sys.executable), handle)
    subprocess.run(["launchctl", "bootout", f"{target}/{LABEL}"], capture_output=True)      # replace a loaded copy
    subprocess.run(["launchctl", "bootstrap", target, str(plist)], check=True)
    print("installed")
    print("next: activate the Vault runtime again after this is on main, so the jobs watchdog watches this job")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
