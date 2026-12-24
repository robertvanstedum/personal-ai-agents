#!/usr/bin/env python3
"""What runs on this Mac for MiniMoi, and whether each program is up. Reads only; starts and stops nothing.

    python3 scripts/mc_host/workshop_status.py

It lists every MiniMoi LaunchAgent in ~/Library/LaunchAgents. It prints no arguments or environment values, which can
hold secrets. Exit status 1 when a program that should be running is not.
"""
import os
import plistlib
import re
import subprocess
import sys

FOLDER = os.path.expanduser("~/Library/LaunchAgents")
WHAT = {
    "ai.minimoi.supervision-sync.dev": "Carries staging's asks to this Mac and answers back",
    "ai.minimoi.supervision-sync": "The same for production",
    "ai.minimoi.connection.codex.dev": "Codex's connection for staging",
    "ai.minimoi.connection.codex": "Codex's connection",
    "ai.minimoi.connection.claude-code": "Claude Code's connection",
    "ai.minimoi.grok-responder.dev": "Grok's connection for staging",
    "ai.minimoi.rooms-managed.claude-code.dev": "Brings Claude Code into staging's meetings",
    "ai.minimoi.rooms-managed.codex.dev": "Brings Codex into staging's meetings",
    "ai.minimoi.rooms-connection.claude-code.dev": "Claude Code's answers in staging's meetings",
    "ai.minimoi.rooms-connection.codex.dev": "Codex's answers in staging's meetings",
    "ai.minimoi.merge-runner.dev": "Carries out the merges you approve on staging",
    "com.vanstedum.minimoi-jobs-watchdog": "Watches the scheduled jobs",
}


def read(path):
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return None


def launchd(label):
    done = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def judge(plist, printed):
    """(state word, whether it should be looked at)."""
    always = bool(plist.get("KeepAlive"))
    if printed is None:
        return "not loaded", always
    running = re.search(r"^\s+state = running$", printed, re.M)
    if running:
        return "up", False
    exit_code = re.search(r"^\s+last exit code = (-?\d+)", printed, re.M)
    if exit_code and exit_code[1] != "0":
        return f"failed (exit {exit_code[1]})", True
    if always:
        return "DOWN", True
    return "loaded, waits for its time", False


def rhythm(plist):
    if plist.get("KeepAlive"):
        return "always on"
    if plist.get("StartInterval"):
        return f"every {plist['StartInterval']}s"
    if plist.get("StartCalendarInterval"):
        return "at set times"
    return "when started"


def main():
    rows, bad = [], 0
    for name in sorted(os.listdir(FOLDER)):
        if "minimoi" not in name or not name.endswith(".plist"):
            continue
        plist = read(os.path.join(FOLDER, name))
        if not plist or not plist.get("Label"):
            rows.append((name, "", "cannot be read", ""))
            bad += 1
            continue
        label = plist["Label"]
        state, look = judge(plist, launchd(label))
        bad += look
        rows.append((label, rhythm(plist), state, WHAT.get(label, "")))
    width = max((len(r[0]) for r in rows), default=10)
    for label, how, state, what in rows:
        print(f"{label:<{width}}  {state:<26}  {how:<12}  {what}".rstrip())
    print(f"\n{len(rows)} programs, {bad} to look at.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
