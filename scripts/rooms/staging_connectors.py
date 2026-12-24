#!/usr/bin/env python3
"""Claude Code and Codex in staging's meetings: the four launch jobs on this Mac (specs/mm13-path2.md section 15).

  staging_connectors.py plan                          what install would do; changes nothing
  staging_connectors.py install [--new-keys] [--apply] write and start the jobs, make the keys if there are none
  staging_connectors.py remove  [--forget-keys] [--apply] stop and remove them; a launch file that was there before comes back
  staging_connectors.py status                        the jobs, the agents' sessions, and what staging's Records answers

Without --apply, install and remove only print. Running install again changes only what differs.

For each agent there are two jobs. ``ai.minimoi.rooms-managed.<agent>.dev`` takes the agent's turns from staging's Records and
brings the answers back; ``ai.minimoi.rooms-connection.<agent>.dev`` runs the agent, one new session for each turn. They have
their own folder, ledger, workspaces and Keychain keys. Nothing here reads, stops or writes a job whose label does not end
in ``.dev``, except that Claude Code's connection job is read for the path and pin of his program.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import plistlib
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from services.rooms_connector import keychain  # noqa: E402
from services.rooms_worker import transport_profile as transport  # noqa: E402

AGENTS = ("claude-code", "codex")
LABELS = {(agent, kind): f"ai.minimoi.rooms-{word}.{agent}.dev"
          for agent in AGENTS for kind, word in (("connection", "connection"), ("connector", "managed"))}
CODE = ("core", "services", "scripts")                      # all that the two programs import
PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
TURN_S = 300                                                # as long as the connector waits for one answer (ManagedRunner)
# Where each agent's program and its pin are read when no option names one: the jobs that run them on this Mac already.
PROGRAMS = {"claude-code": ("ai.minimoi.connection.claude-code", "--claude-bin"),
            "codex": ("ai.minimoi.connection.codex.dev", "--codex-bin")}


class Refused(ValueError):
    """Something is not as it must be. Raised before anything is changed, unless the message says otherwise."""


class Mac:
    """This Mac: home folder, launchctl and the Keychain. Tests give another one."""

    def __init__(self, home=None, run=subprocess.run, sleep=time.sleep):
        self.home, self.run, self.sleep = Path(home or Path.home()), run, sleep

    def plist(self, label: str) -> Path:
        return self.home / "Library/LaunchAgents" / f"{own(label)}.plist"

    def launchctl(self, verb: str, label: str) -> int:
        domain = f"gui/{os.getuid()}"
        target = [domain, str(self.plist(label))] if verb == "bootstrap" else [f"{domain}/{own(label)}"]
        return self.run(["launchctl", verb, *target], capture_output=True, text=True, timeout=60).returncode

    def loaded(self, label: str) -> bool:
        return self.launchctl("print", label) == 0

    def stop(self, label: str) -> None:
        self.launchctl("bootout", label)
        for _ in range(20):                                  # launchd answers before the job is gone, and refuses a start until then
            if not self.loaded(label):
                return
            self.sleep(1)
        raise Refused(f"{label} did not stop")

    def start(self, label: str) -> None:
        for _ in range(5):
            if self.launchctl("bootstrap", label) == 0:
                return
            self.sleep(1)
        raise Refused(f"{label} did not start")


def own(label: str) -> str:
    """The one gate to launchctl and to a launch file: only this script's four staging labels pass."""
    if not label.endswith(".dev") or label not in LABELS.values():
        raise Refused(f"not one of the staging meeting jobs: {label}")
    return label


def program(mac: Mac, agent: str, given: str | None) -> tuple[str, str]:
    """(path, SHA-256) of the agent's program. A program that no longer matches the pin of the job it was read from is
    refused: it was replaced after somebody approved it."""
    label, flag = PROGRAMS[agent]
    pinned = None
    if not given:
        try:
            args = plistlib.loads((mac.home / "Library/LaunchAgents" / f"{label}.plist").read_bytes())["ProgramArguments"]
            given, pinned = args[args.index(flag) + 1], args[args.index(flag + "-sha256") + 1]
        except (OSError, KeyError, ValueError, IndexError, plistlib.InvalidFileException):
            raise Refused(f"cannot read {agent}'s program from {label}; name it with {flag}") from None
    path = Path(given)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
        raise Refused(f"{flag} must be the absolute path of a program, not of a link to one")
    found = hashlib.sha256(path.read_bytes()).hexdigest()
    if pinned and pinned != found:
        raise Refused(f"{agent}'s program is not the one {label} was pinned to")
    return str(path), found


def folder(mac: Mac, given: str | None) -> Path:
    root = Path(given) if given else mac.home / "minimoi-runtime/rooms-staging"
    if not root.is_absolute() or ".." in root.parts or root.resolve() != root:
        raise Refused("the folder must be an absolute path without links")
    # Production's meeting folder holds config.json; the Mac's own Records set lives in minimoi-staging and has its own workers.
    if "minimoi-staging" in root.parts or (root / "config.json").exists() or len(root.parts) < 4 or root == mac.home:
        raise Refused("the staging meeting jobs need a folder of their own")
    return root


def revision(run=subprocess.run) -> str:
    """The commit this checkout is at. Uncommitted code is refused: the jobs run a copy, and nobody could say of what."""
    def git(*args):
        done = run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise Refused("this is not a git checkout of MiniMoi")
        return done.stdout.strip()
    if git("status", "--porcelain", "--", *CODE):
        raise Refused("this checkout has uncommitted changes in " + ", ".join(CODE))
    return git("rev-parse", "HEAD")


def jobs(root: Path, code: Path, python: str, programs: dict, records: str = transport.STAGING_ENDPOINT) -> dict[str, dict]:
    """{label: launch file}. Every one has passed ``check``."""
    out = {}
    for agent in AGENTS:
        binary, pin = programs[agent]
        flag = PROGRAMS[agent][1]
        workspace, ledger = str(root / "workspaces" / agent), str(root / "ledger")
        rights = (["--allowed-tools", "Read,Grep,Glob", "--permission-mode", "default", "--max-budget-usd", "5"]
                  if agent == "claude-code" else ["--approval-policy", "on-request", "--sandbox", "workspace-write"])
        # The rights are production's (production_connector.manager_args). --thread-sessions with no standing session gives each
        # turn a new session that is not kept: the owner's decision about meeting seats (issue 973).
        connection = [python, str(code / "scripts/agent_connection.py"), "--root", ledger, "--agent", agent,
                      "--provider", "claude-stream" if agent == "claude-code" else "codex-app-server",
                      flag, binary, flag + "-sha256", pin, "--cwd", workspace, *rights, "--interval", "1",
                      "--no-telegram-backstop", "--thread-sessions", "--turn-timeout", str(TURN_S), "run", "--start"]
        environment = {
            "connection": {"MINIMOI_AGENT_REQUESTS_DIR": ledger},
            "connector": {"PYTHONPATH": str(code), "RECORDS_URL": records, "ROOMS_RECORDS_PROFILE": transport.STAGING,
                          "ROOMS_TEAMMATE": agent, "ROOMS_CONNECTOR_KEYCHAIN": transport.STAGING_KEYCHAIN,
                          "ROOMS_CONNECTOR_STATE": str(root / "state" / agent), "ROOMS_MANAGED_LEDGER": ledger}}
        for kind, args in (("connection", connection), ("connector", [python, "-m", "services.rooms_connector.connector"])):
            log = str(root / "logs" / f"{agent}-{kind}.log")
            doc = {"Label": LABELS[agent, kind], "ProgramArguments": args, "WorkingDirectory": workspace,
                   "EnvironmentVariables": {"PATH": PATH, "PYTHONDONTWRITEBYTECODE": "1", **environment[kind]},
                   "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30, "ProcessType": "Background",
                   "StandardOutPath": log, "StandardErrorPath": log}
            check(doc)
            out[doc["Label"]] = doc
    return out


def check(doc: dict) -> None:
    """Refuse a launch file that is not a staging one. The connector refuses the same address again when it starts."""
    label, env = own(doc["Label"]), doc["EnvironmentVariables"]
    if "ROOMS_RECORDS_PRODUCTION" in env or "MINIMOI_THREAD_WORK" in env:
        raise Refused(f"{label} would have a right that staging's meetings do not have")
    if label in {LABELS[agent, "connector"] for agent in AGENTS}:
        try:
            transport.admit_runtime(env, kind="connector")
        except ValueError as error:
            raise Refused(f"{label} does not point at staging's Records: {error}") from None


def account(agent: str, part: str) -> str:
    return f"{agent}.{part}"


def keys(mac: Mac) -> dict[str, dict[str, str] | None]:
    """{agent: {part: SHA-256}}, or None for an agent without both keys. Values are not returned."""
    out = {}
    for agent in AGENTS:
        have = {part: keychain.lookup(transport.STAGING_KEYCHAIN, account(agent, part), run=mac.run)
                for part in (keychain.MEMBER, keychain.WORKER)}
        out[agent] = {part: keychain.digest(value) for part, value in have.items()} if all(have.values()) else None
    return out


def make_keys(mac: Mac, agent: str) -> None:
    for part in (keychain.MEMBER, keychain.WORKER):
        value = "k" + secrets.token_urlsafe(36)               # never starts with "-", which a command would read as an option
        keychain.store(transport.STAGING_KEYCHAIN, account(agent, part), value, run=mac.run)


def host_command(agent: str, digests: dict[str, str]) -> str:
    return ("python3 -B scripts/staging/meeting_connectors_host.py keys --agent " + agent
            + f" --member-sha256 {digests[keychain.MEMBER]} --worker-sha256 {digests[keychain.WORKER]} --apply")


def private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def write(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise Refused(f"{path.name} is a link")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)
    os.replace(temporary, path)


def copy_code(code: Path, commit: str) -> None:
    """The jobs run this copy, so a checkout that moves on or goes away changes nothing for them."""
    if code.exists():
        return
    done = subprocess.run(["git", "-C", str(REPO), "archive", commit, *CODE], capture_output=True, timeout=120)
    if done.returncode:
        raise Refused("the code could not be copied")
    part = code.with_name(code.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    private(part)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        tar.extractall(part, filter="data")
    os.replace(part, code)


def written(root: Path) -> list[str]:
    """The labels whose launch file this script wrote."""
    try:
        return json.loads((root / "installed.json").read_text())["labels"]
    except (OSError, ValueError, KeyError):
        return []


def install(mac: Mac, root: Path, docs: dict[str, dict], code: Path, commit: str, *, new_keys: bool, apply: bool, say=print) -> None:
    say(f"folder {root}; code {commit[:12]}; Records {transport.STAGING_ENDPOINT}")
    todo = {}
    for label, doc in docs.items():
        data, path = plistlib.dumps(doc), mac.plist(label)
        if path.is_symlink():
            raise Refused(f"{path.name} is a link")
        have = path.read_bytes() if path.exists() else None
        same = have == data
        state = "unchanged" if same and mac.loaded(label) else "start" if same else "replace and start" if have else "add and start"
        say(f"  {label}: {state}")
        if state != "unchanged":
            todo[label] = (data, have)
    before = keys(mac)
    make = [agent for agent in AGENTS if new_keys or not before[agent]]
    for agent in make:
        say(f"  {agent}: make two keys in the Keychain (service {transport.STAGING_KEYCHAIN})")
    if not apply:
        say("nothing changed (no --apply)")
        return
    for path in (root, *(root / name for name in ("backups", "ledger", "logs", "state", "workspaces")),
                 *(root / name / agent for name in ("state", "workspaces") for agent in AGENTS)):
        private(path)
    copy_code(code, commit)
    for agent in make:
        make_keys(mac, agent)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for label, (data, have) in todo.items():
        if have is not None and have != data:
            name = "before-first" if label not in written(root) else stamp
            write(root / "backups" / name / f"{label}.plist", have)
        was_loaded = mac.loaded(label)
        if was_loaded:
            mac.stop(label)
        # Listed before it is written: if this stops half way, remove still knows the file is ours.
        write(root / "installed.json", json.dumps({"commit": commit, "labels": sorted({*written(root), label})}).encode())
        write(mac.plist(label), data)
        try:
            mac.start(label)
        except Refused:
            if have is None:
                mac.plist(label).unlink()
            else:
                write(mac.plist(label), have)
                if was_loaded:
                    mac.start(label)
            raise Refused(f"{label} did not start; its launch file is as it was before") from None
    if make and not todo:                                     # a running connector reads a changed key within a minute by itself
        say("the running connectors use the new keys within a minute")
    say("done. Staging's Records takes the keys when an operator runs this on the staging host, from the promoted checkout:")
    for agent, digests in keys(mac).items():
        say("  " + host_command(agent, digests) if digests else f"  {agent}: no keys")


def remove(mac: Mac, root: Path, *, forget_keys: bool, apply: bool, say=print) -> None:
    ours = written(root)
    for label in reversed(list(LABELS.values())):
        path, first = mac.plist(label), root / "backups/before-first" / f"{label}.plist"
        if label not in ours:
            say(f"  {label}: " + ("not written by this script, left alone" if path.exists() else "not there"))
            continue
        say(f"  {label}: stop and " + ("put back the launch file that was there before" if first.exists() else "remove"))
        if apply:
            if mac.loaded(label):
                mac.stop(label)
            if first.exists():
                write(path, first.read_bytes())
                mac.start(label)
                first.unlink()
            else:
                path.unlink(missing_ok=True)
            ours = [name for name in ours if name != label]
            write(root / "installed.json", json.dumps({"labels": ours}).encode())
    if forget_keys:
        say("  delete the four keys from the Keychain; staging's Records is not told")
        if apply:
            for agent in AGENTS:
                for part in (keychain.MEMBER, keychain.WORKER):
                    keychain.forget(transport.STAGING_KEYCHAIN, account(agent, part), run=mac.run)
    say(f"done; {root} is kept" if apply else "nothing changed (no --apply)")


ANSWERS = {401: "refuses the keys: run the keys command on the staging host", 403: "refuses this route",
           404: "has no door for the Mac: it is not deployed or not switched on",
           502: "the door is open and Records behind it does not answer"}


def reach(mac: Mac, agent: str, records=None) -> str:
    """What staging's Records says to this connector's own key."""
    from services.rooms_worker.clients import Records, Unavailable
    token = keychain.reader(transport.STAGING_KEYCHAIN, account(agent, keychain.WORKER), run=mac.run)
    try:
        code, data = (records or Records)(transport.STAGING_ENDPOINT, token, profile=transport.STAGING).call("GET", "/hosted-teammates")
    except Unavailable as error:
        return f"not reached ({error})"
    if code == 200:
        return "ok" if data.get("teammates") == [agent] else "answers for another agent"
    return f"{code}: {ANSWERS.get(code, 'unexpected answer')}"


def status(mac: Mac, root: Path, *, say=print, records=None) -> bool:
    good, have = True, keys(mac)
    for agent in AGENTS:
        states = {kind: "loaded" if mac.loaded(LABELS[agent, kind]) else "not loaded" for kind in ("connector", "connection")}
        try:
            seen = json.loads((root / "ledger/connection" / agent / "status.json").read_text())
            age = datetime.now(timezone.utc) - datetime.fromisoformat(seen["updated_at"].replace("Z", "+00:00"))
            session = f"{seen.get('state')}" + (f", {seen['attention']}" if seen.get("attention") else "")
            session += f", {int(age.total_seconds())} s ago"
            fresh = age.total_seconds() < 30 and seen.get("state") in ("idle", "busy") and not seen.get("attention")
        except (OSError, ValueError, KeyError, TypeError):
            session, fresh = "no status", False
        answer = reach(mac, agent, records) if have[agent] else "no keys in the Keychain"
        good = good and fresh and answer == "ok" and set(states.values()) == {"loaded"}
        say(f"{agent}: connector {states['connector']}, connection {states['connection']} ({session}), staging's Records {answer}")
        if answer.startswith("401"):
            say("  " + host_command(agent, have[agent]))
    return good


def main(argv=None, mac: Mac | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("plan", "install", "remove", "status"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--root", help="the jobs' own folder (default ~/minimoi-runtime/rooms-staging)")
    p.add_argument("--python", default=sys.executable, help="the Python the jobs run; it needs the requests package")
    p.add_argument("--claude-bin")
    p.add_argument("--codex-bin")
    p.add_argument("--records", default=transport.STAGING_ENDPOINT, help="only staging's own address is accepted")
    p.add_argument("--new-keys", action="store_true", help="replace the keys; the keys command must then be run on the host again")
    p.add_argument("--forget-keys", action="store_true")
    a = p.parse_args(argv)
    mac = mac or Mac()
    try:
        root = folder(mac, a.root)
        if a.command == "status":
            return 0 if status(mac, root) else 1
        if a.command == "remove":
            remove(mac, root, forget_keys=a.forget_keys, apply=a.apply)
            return 0
        python = Path(a.python)
        if not python.is_absolute() or subprocess.run([str(python), "-c", "import requests"], capture_output=True).returncode:
            raise Refused("--python must be an absolute path to a Python that has the requests package")
        commit = revision()
        code = root / f"release-{commit[:12]}"
        programs = {"claude-code": program(mac, "claude-code", a.claude_bin), "codex": program(mac, "codex", a.codex_bin)}
        install(mac, root, jobs(root, code, str(python), programs, a.records), code, commit, new_keys=a.new_keys,
                apply=a.apply and a.command == "install")
        return 0
    except (Refused, RuntimeError, OSError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
