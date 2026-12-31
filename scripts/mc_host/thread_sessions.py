#!/usr/bin/env python3
"""Switch one agent connection on this Mac to one session for each work thread, or back to its one standing session (specs/mm13-path2.md section 6).

  thread_sessions.py on  --label ai.minimoi.connection.claude-code --code DIR [--anchor-page FILE] [--apply]
  thread_sessions.py off --label ai.minimoi.connection.claude-code            [--apply]
  thread_sessions.py work-on  --label L --work-root DIR --work-repo CHECKOUT --work-base origin/main --work-requests FILE [--apply]
  thread_sessions.py work-off --label L                                       [--apply]
  thread_sessions.py keep-program --label L [--program PATH] [--accept-changed] [--apply]

Without --apply it prints what it would do and changes nothing. DIR is the folder of the MiniMoi code the connection runs from then on.

on:  stops the launch agent, puts the standing session's record away (connection/<agent>/retired/), rewrites the launch file to run DIR's connection with
     --thread-sessions and without a standing session, and starts it. The launch file as it was is kept in ~/.minimoi/thread-sessions/. If a step fails, the old
     launch file is put back and started.
off: stops it, puts the standing record and the old launch file back, and starts it. The threads' own sessions stay on disk, unused.

work-on:  sets MINIMOI_THREAD_WORK=1 and the four --work options in the launch file and restarts the connection, so work requests from the one installation whose
          sync writes FILE (its relayed.json) are done, each in its own worktree. Thread sessions must be on. For production this is the owner's to switch on.
work-off: takes them out again and restarts it. Worktrees and branches stay.

keep-program: gives the connection its own copy of the program it starts, in ~/.minimoi/programs/, points the launch file at the copy and restarts it. A
          program inside a desktop application changes with every update of that application; the pin then no longer matches and the connection stops
          (issue 949). The copy changes only when this is run again. It must be the pinned program: when it has changed since, nothing is copied without
          --accept-changed, which is the operator's word that the new one is good. For a newer version later, --program names the program to copy (the one in
          the updated application), with --accept-changed. The launch file as it was is kept beside the copy. After ``off`` the
          old launch file names the old program again: run this once more.

Everything else in the launch file stays: the pinned program, the workspace, the tools or sandbox, the cost cap. ``on`` adds no right.
"""
from __future__ import annotations

import sys

# inspect.py beside this file would hide Python's own inspect module, which newer Pythons import at start-up.
sys.path[:] = [p for p in sys.path if not p.rstrip("/").endswith("scripts/mc_host")]

import argparse
import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

DROPPED = ("--session-id", "--thread-id")
SWITCH = "MINIMOI_THREAD_WORK"          # core/agent_requests/ledger.WORK_SWITCH


class Stop(Exception):
    pass


def launchctl(*args: str) -> int:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60).returncode


def places(label: str) -> tuple[Path, Path]:
    return Path.home() / "Library/LaunchAgents" / f"{label}.plist", Path.home() / ".minimoi/thread-sessions" / f"{label}.plist"


def switched(args: list[str], code: Path, anchor: str | None = None) -> list[str]:
    """The connection's command line on ``code``, with thread sessions and no standing session. ``args`` is [python, script, options…, run, --start]."""
    if len(args) < 4 or not args[1].endswith("/scripts/agent_connection.py") or args[-2:] != ["run", "--start"]:
        raise Stop("this launch file does not run an agent connection")
    if "--thread-sessions" in args:
        raise Stop("thread sessions are on already; switch them off first to move to other code")
    return [args[0], str(code / "scripts/agent_connection.py"), *without(args[2:-2], DROPPED), "--thread-sessions", *(["--anchor-page", anchor] if anchor else []), "run", "--start"]


def connection(args: list[str], command: str) -> None:
    """Run one of the connection's own operator commands with the same options. It refuses while the connection still runs, so a slow stop is waited for."""
    for wait in (1, 2, 4, 8, 0):
        done = subprocess.run([*args[:-2], command], capture_output=True, text=True, timeout=60)
        if done.returncode == 0:
            print(f"  {command}: {done.stdout.strip()}")
            return
        if "is running" not in done.stderr:
            break
        time.sleep(wait)
    raise Stop(f"{command}: {done.stderr.strip()[-300:]}")


def stop_job(label: str) -> None:
    launchctl("bootout", f"gui/{os.getuid()}/{label}")          # not loaded is fine: the connection's own lock says whether it still runs


def start_job(plist: Path) -> None:
    for wait in (1, 2, 4, 0):                                    # just after a bootout, launchd can refuse for a moment
        if launchctl("bootstrap", f"gui/{os.getuid()}", str(plist)) == 0:
            return
        time.sleep(wait)
    raise Stop(f"launchd did not start {plist}")


def write(plist: Path, raw: bytes) -> None:
    fresh = plist.with_suffix(".new")
    fresh.write_bytes(raw)
    os.chmod(fresh, 0o600)
    os.replace(fresh, plist)


def on(label: str, code: Path, anchor: str | None, apply: bool) -> None:
    plist, kept = places(label)
    raw = plist.read_bytes()
    doc = plistlib.loads(raw)
    old = doc["ProgramArguments"]
    new = switched(old, code, anchor)
    if anchor and not Path(anchor).is_file():
        raise Stop(f"there is no anchor page at {anchor}")
    if not Path(new[1]).is_file():
        raise Stop(f"there is no connection code in {code}")
    standing = "--session-id" in old or (Path(old[old.index("--root") + 1]) / "connection" / old[old.index("--agent") + 1] / "identity.json").exists()
    print(f"{label}\n  code: {old[1]} -> {new[1]}\n  standing session: {'put away' if standing else 'there is none'}\n  thread sessions: on\n  anchor page: {anchor or 'none configured'}")
    if not apply:
        return
    kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write(kept, raw)
    stop_job(label)
    try:
        if standing:
            connection(new, "retire-standing")
        write(plist, plistlib.dumps({**doc, "ProgramArguments": new}))
        start_job(plist)
    except (Stop, OSError, subprocess.SubprocessError) as exc:
        write(plist, raw)
        try:
            if standing:
                connection(new, "restore-standing")
        except Stop:
            pass                                                # it was never put away
        start_job(plist)
        raise Stop(f"not switched, the old connection was started again: {exc}") from None


def off(label: str, apply: bool) -> None:
    plist, kept = places(label)
    if not kept.is_file():
        raise Stop(f"{kept} is not there; nothing to go back to")
    args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    if "--thread-sessions" not in args:
        raise Stop("thread sessions are not on")
    print(f"{label}\n  code: {args[1]} -> {plistlib.loads(kept.read_bytes())['ProgramArguments'][1]}\n  standing session: put back\n  thread sessions: off")
    if not apply:
        return
    stop_job(label)
    connection(args, "restore-standing")
    write(plist, kept.read_bytes())
    start_job(plist)
    shutil.move(kept, kept.with_name(f"{kept.stem}-{time.strftime('%Y%m%dT%H%M%S')}.plist"))


def without(args: list[str], names) -> list[str]:
    kept, skip = [], False
    for a in args:
        if not skip and a not in names:
            kept.append(a)
        skip = not skip and a in names
    return kept


WORK = ("--work-root", "--work-repo", "--work-base", "--work-requests")


def work(label: str, values: list[str] | None, apply: bool) -> None:
    """Switch work requests on with the four ``values``, or off with None. A connection that does not start again gets its launch file from before."""
    plist, _ = places(label)
    raw = plist.read_bytes()
    doc = plistlib.loads(raw)
    args = doc["ProgramArguments"]
    if "--thread-sessions" not in args:
        raise Stop("thread sessions are not on")
    env = {k: v for k, v in doc.get("EnvironmentVariables", {}).items() if k != SWITCH}
    args = without(args, WORK)
    if values:
        for v in values[:2]:
            if not (os.path.isabs(v) and os.path.isdir(v)):
                raise Stop(f"{v} is not an existing absolute folder")
        if not os.path.isfile(values[3]):
            raise Stop(f"{values[3]} is not there")
        env[SWITCH] = "1"
        args = [*args[:-2], *[x for pair in zip(WORK, values) for x in pair], *args[-2:]]
    print(f"{label}\n  work requests: {'on, for the requests in ' + values[3] if values else 'off'}")
    if not apply:
        return
    stop_job(label)
    write(plist, plistlib.dumps({**doc, "ProgramArguments": args, "EnvironmentVariables": env}))
    try:
        start_job(plist)
    except Stop:
        write(plist, raw)
        start_job(plist)
        raise


PINNED = (("--codex-bin", "--codex-bin-sha256"), ("--claude-bin", "--claude-bin-sha256"))


def digest_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def keep_program(label: str, accept_changed: bool, apply: bool, program: str | None = None) -> None:
    """Point the connection at its own copy of its program. A connection that does not start on it gets its launch file from before."""
    plist, _ = places(label)
    raw = plist.read_bytes()
    doc = plistlib.loads(raw)
    args = list(doc["ProgramArguments"])
    flag, pin = next(((f, d) for f, d in PINNED if f in args and d in args), (None, None))
    if flag is None:
        raise Stop("this launch file names no pinned program")
    binary, pinned = Path(os.path.realpath(program or args[args.index(flag) + 1])), args[args.index(pin) + 1]
    programs = Path(os.path.realpath(Path.home())) / ".minimoi/programs"
    if binary.is_relative_to(programs):
        raise Stop(f"the connection runs its own copy already: {binary}; for a newer version name the program with --program")
    if not binary.is_file():
        raise Stop(f"there is no program at {binary}")
    digest = digest_of(binary)
    if digest != pinned and not accept_changed:
        raise Stop(f"{binary} is not the pinned program any more: check the new one, then give --accept-changed")
    bundle = next((d for d in binary.parents if d.suffix == ".app"), binary)      # the nearest bundle: a program needs the files beside it
    kept = programs / f"{bundle.stem}-{digest[:12]}{bundle.suffix}"
    own = kept / binary.relative_to(bundle) if bundle != binary else kept
    print(f"{label}\n  program: {binary}\n  its own copy: {own}\n  pin: {'the same' if digest == pinned else 'the changed program, accepted'}")
    if not apply:
        return
    programs.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not kept.exists():
        fresh = programs / f".{kept.name}.new-{os.getpid()}"       # half a copy never gets the name a launch file can use
        try:
            if bundle == binary:
                shutil.copy2(binary, fresh)
            else:
                shutil.copytree(bundle, fresh, symlinks=True)
            os.replace(fresh, kept)
        finally:
            if fresh.is_dir():
                shutil.rmtree(fresh)
            else:
                fresh.unlink(missing_ok=True)
    if digest_of(own) != digest:
        raise Stop(f"the copy in {kept} is not the program it was made from; the connection was not changed")
    args[args.index(flag) + 1], args[args.index(pin) + 1] = str(own), digest
    write(programs / f"{label}-{time.strftime('%Y%m%dT%H%M%S')}.plist", raw)
    stop_job(label)
    write(plist, plistlib.dumps({**doc, "ProgramArguments": args}))
    try:
        start_job(plist)
    except Stop:
        write(plist, raw)
        start_job(plist)
        raise


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("on", "off", "work-on", "work-off", "keep-program"))
    p.add_argument("--label", required=True)
    p.add_argument("--code", help="folder of the MiniMoi code to run (for on)")
    for name in WORK:
        p.add_argument(name, help="for work-on")
    p.add_argument("--anchor-page", help="absolute path of the page a new session reads first (for on)")
    p.add_argument("--program", help="for keep-program: the program to copy, when it is not the one the connection starts now")
    p.add_argument("--accept-changed", action="store_true", help="for keep-program: the program differs from the pinned one, and that is known")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args(argv)
    try:
        if a.command == "on":
            if not a.code or not os.path.isabs(a.code):
                p.error("on needs --code with an absolute folder")
            on(a.label, Path(a.code), a.anchor_page and os.path.abspath(a.anchor_page), a.apply)
        elif a.command == "off":
            off(a.label, a.apply)
        elif a.command == "keep-program":
            keep_program(a.label, a.accept_changed, a.apply, a.program)
        else:
            values = [a.work_root, a.work_repo, a.work_base, a.work_requests] if a.command == "work-on" else None
            if values and not all(values):
                p.error("work-on needs the four --work options")
            work(a.label, values, a.apply)
    except (Stop, OSError, KeyError, ValueError) as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 2
    print("done" if a.apply else "nothing changed (no --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
