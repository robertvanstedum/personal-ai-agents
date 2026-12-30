#!/usr/bin/env python3
"""Install, check and remove the fresh meeting seats of Claude Code and Codex on the workstation.

  fresh_seats.py --root R prepare --release DIR [--apply]   make the seats' folders, keep a copy of the Codex program, write R/fresh/config.json
  fresh_seats.py --root R check                              is each seat ready? (no model request; prints reasons, never a value)
  fresh_seats.py --root R install [--apply]                  write and start the two seat jobs and their monitor, put the watchdog entries back
  fresh_seats.py --root R remove  [--apply]                  stop them, set their launch files aside, take the watchdog entries out
  fresh_seats.py --root R monitor                            write the two job status files (the monitor job runs this every 30 s)

R is the production rooms folder on the workstation (it holds config.json and secrets/). Without --apply a command prints
what it would do and changes nothing. Nothing is deleted by any command.

A fresh seat answers each meeting turn with a new process that keeps no session, has no tools and reads no instruction
files (services/rooms_connector/claude_runner.py, codex_runner.py). It replaces the standing sessions retired on
24 December 2026 (issue 973), whose answers carried weeks of context.

What this script cannot do, and says so:
  * sign Codex in. The Codex seat has its own home (R/fresh/codex-home) that may hold only the sign-in. The owner signs in
    there once; `check` prints the command.
  * prove a seat. Records accepts a seat's answers only after one proof turn that the owner approves in Guildhall. Until
    then `check` and the monitor report `not_proven`, and an invited agent shows as not reachable.

The Codex program is copied into R/fresh/programs, because the one inside the desktop application changes whenever that
application updates itself, and a changed program has to be proven again. The copy changes only when `prepare` is run again.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENTS = ("claude-code", "codex")
PREFIX = "ai.minimoi.production.rooms"
JOB_IDS = {a: f"rooms-production-{a}" for a in AGENTS}
MONITOR = f"{PREFIX}.seats-monitor"
RECORDS_URL = "https://minimoi.ai/internal/records"
REGISTRY = "watchdog-config/scheduled_jobs.json"
LAUNCH_DIR = Path.home() / "Library" / "LaunchAgents"
CODEX_BUNDLE_BINARY = "Contents/MacOS/codex"
# A seat is installed while it is not proven yet (the proof turn needs a running connector). Nothing else is waved through.
INSTALLABLE = (None, "not_proven_with_this_runner", "runner_changed_since_proof")


class Stop(Exception):
    pass


def label(agent: str) -> str:
    return f"{PREFIX}.{agent}.seat"


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)


def fresh(root: Path) -> Path:
    return root / "fresh"


def load(root: Path) -> dict:
    path = fresh(root) / "config.json"
    if not path.exists():
        raise Stop(f"{path} is missing: run prepare first")
    config = json.loads(path.read_text())
    for key in ("release", "python"):
        if not Path(config[key]).is_absolute():
            raise Stop(f"{key} must be an absolute path")
    if set(config["programs"]) != set(AGENTS):
        raise Stop("both programs must be configured")
    return config


def environment(root: Path, config: dict, agent: str) -> dict:
    """What one seat's connector runs with. No managed ledger: that is what makes the seat fresh."""
    env = {"PYTHONPATH": config["release"], "RECORDS_URL": RECORDS_URL,
           "ROOMS_RECORDS_PROFILE": "production", "ROOMS_RECORDS_PRODUCTION": "1", "ROOMS_TEAMMATE": agent,
           "ROOMS_CONNECTOR_SECRETS": str(root / "secrets" / agent),
           "ROOMS_CONNECTOR_STATE": str(fresh(root) / "state" / agent)}
    if agent == "codex":
        env.update(CODEX_CLI=config["programs"]["codex"]["binary"], CODEX_HOME=str(fresh(root) / "codex-home"),
                   ROOMS_TURNS=str(fresh(root) / "turns" / "codex"))
    else:
        env["CLAUDE_CLI"] = config["programs"]["claude-code"]["binary"]
    return env


def launch_files(root: Path, config: dict) -> dict:
    logs = fresh(root) / "logs"
    docs = {}
    for agent in AGENTS:
        docs[label(agent)] = {
            "Label": label(agent), "ProgramArguments": [config["python"], "-m", "services.rooms_connector.connector"],
            "WorkingDirectory": str(fresh(root) / "state" / agent), "EnvironmentVariables": environment(root, config, agent),
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
            "StandardOutPath": str(logs / f"{agent}-seat.log"), "StandardErrorPath": str(logs / f"{agent}-seat.log")}
    docs[MONITOR] = {
        "Label": MONITOR,
        "ProgramArguments": [config["python"], str(Path(config["release"]) / "scripts/rooms/fresh_seats.py"), "--root", str(root), "monitor"],
        "StartInterval": 30, "RunAtLoad": True,
        "StandardOutPath": str(logs / "seats-monitor.log"), "StandardErrorPath": str(logs / "seats-monitor.log")}
    return docs


def runner(root: Path, config: dict, agent: str):
    sys.path.insert(0, config["release"])
    env = environment(root, config, agent)
    if agent == "codex":
        from services.rooms_connector.codex_runner import CodexRunner
        return CodexRunner(cli=env["CODEX_CLI"], home=env["CODEX_HOME"], state_dir=env["ROOMS_CONNECTOR_STATE"], turns_root=env["ROOMS_TURNS"])
    from services.rooms_connector.claude_runner import ClaudeRunner
    return ClaudeRunner(cli=env["CLAUDE_CLI"], state_dir=env["ROOMS_CONNECTOR_STATE"])


def seat_reason(root: Path, config: dict, agent: str):
    """None when the seat may answer; otherwise the runner's own reason, or a pin or credential reason found here."""
    spec = config["programs"][agent]
    if not os.path.isfile(spec["binary"]):
        return "program_missing"
    if sha256_file(os.path.realpath(spec["binary"])) != spec["sha256"]:
        return "program_changed_since_prepare"
    work = "rooms-connector-codex.token" if agent == "codex" else "rooms-connector-mac.token"
    for name in (f"{agent}.token", work):
        if not (root / "secrets" / agent / name).is_file():
            return "records_credential_missing"
    ok, reason = runner(root, config, agent).check()
    return None if ok else reason


def check(root: Path) -> int:
    config = load(root)
    worst = 0
    for agent in AGENTS:
        reason = seat_reason(root, config, agent)
        print(f"{agent}: {'ready' if reason is None else reason}")
        if reason == "signed_out" and agent == "codex":
            home = fresh(root) / "codex-home"
            print(f"  the owner signs in once:  HOME='{home}' CODEX_HOME='{home}' '{config['programs']['codex']['binary']}' login")
        if reason in ("not_proven_with_this_runner", "runner_changed_since_proof"):
            print("  the owner approves one proof turn for this teammate in Guildhall, after install")
        worst = max(worst, 0 if reason is None else 1)
    return worst


def prepare(root: Path, release: Path, python: str | None, claude: str, codex_app: Path, apply: bool) -> int:
    base = fresh(root)
    if (base / "config.json").exists():
        raise Stop(f"{base / 'config.json'} exists: the seats are prepared. Remove the seats and set that folder aside to prepare again")
    if not (release / "services/rooms_connector/connector.py").is_file():
        raise Stop("--release must be a folder of the MiniMoi code")
    source = codex_app / CODEX_BUNDLE_BINARY
    if not source.is_file():
        raise Stop(f"no Codex program at {source}")
    digest = sha256_file(source)
    kept = base / "programs" / f"CodexCLI-{digest[:12]}.app"
    python = python or json.loads((root / "config.json").read_text())["python"]
    config = {"release": str(release), "python": python,
              "programs": {"claude-code": {"binary": claude, "sha256": sha256_file(os.path.realpath(claude))},
                           "codex": {"binary": str(kept / CODEX_BUNDLE_BINARY), "sha256": digest}}}
    print(f"prepare {base}")
    print(f"  code: {release}")
    print(f"  Claude Code program: {claude}")
    print(f"  Codex program: a copy of {codex_app} kept as {kept}")
    if apply:
        base.mkdir(mode=0o700, exist_ok=True)
        for folder in ("state", "turns", "logs", "programs", "codex-home", "launch-files"):
            (base / folder).mkdir(mode=0o700, exist_ok=True)
        for agent in AGENTS:
            (base / "state" / agent).mkdir(mode=0o700, exist_ok=True)
            (base / "turns" / agent).mkdir(mode=0o700, exist_ok=True)
        if not kept.exists():
            shutil.copytree(codex_app, kept, symlinks=True)
        if sha256_file(kept / CODEX_BUNDLE_BINARY) != digest:
            raise Stop("the kept Codex program does not match the one it was copied from")
        fd = os.open(base / "config.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps(config, indent=2) + "\n")
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def seat_entries() -> list:
    """The two watchdog entries, as the repository's job list has them."""
    data = json.loads((REPO / "config/scheduled_jobs.json").read_text())
    jobs = data["jobs"] if isinstance(data, dict) else data
    found = [j for j in jobs if j.get("id") in JOB_IDS.values()]
    if len(found) != len(AGENTS):
        raise Stop("the repository's job list does not have both seat entries")
    return found


def registry_with(data, entries, present: bool):
    jobs = data["jobs"] if isinstance(data, dict) and "jobs" in data else data
    if not isinstance(jobs, list):
        raise Stop("the watchdog list is not a list of jobs")
    kept = [j for j in jobs if j.get("id") not in JOB_IDS.values()] + (list(entries) if present else [])
    return {**data, "jobs": kept} if isinstance(data, dict) and "jobs" in data else kept


def write_registry(root: Path, present: bool, apply: bool) -> None:
    registry = root / REGISTRY
    if not registry.exists():
        print("  watchdog list: absent, skipped"); return
    print(f"  watchdog list: {'add' if present else 'drop'} {', '.join(JOB_IDS.values())}")
    if apply:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shutil.copy2(registry, registry.with_name(f"scheduled_jobs.json.before-seats-{stamp}"))
        registry.write_text(json.dumps(registry_with(json.loads(registry.read_text()), seat_entries(), present), indent=2) + "\n")


def install(root: Path, apply: bool) -> int:
    config = load(root)
    for agent in AGENTS:
        reason = seat_reason(root, config, agent)
        print(f"{agent}: {'ready' if reason is None else reason}")
        if reason not in INSTALLABLE:
            raise Stop(f"{agent} is not installable ({reason}); nothing changed")
    for name, doc in launch_files(root, config).items():
        target = LAUNCH_DIR / f"{name}.plist"
        if target.exists():
            raise Stop(f"{target} exists already; remove the seats first")
        print(f"  start {name}")
        if apply:
            data = plistlib.dumps(doc)
            (fresh(root) / "launch-files" / f"{name}.plist").write_bytes(data)
            target.write_bytes(data)
            os.chmod(target, 0o600)
            done = launchctl("bootstrap", f"gui/{os.getuid()}", str(target))
            if done.returncode != 0:
                raise Stop(f"{name} did not start; run remove --apply to take back what was installed")
    write_registry(root, True, apply)
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def remove(root: Path, apply: bool) -> int:
    aside = fresh(root) / ("removed-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    for name in [label(a) for a in AGENTS] + [MONITOR]:
        target = LAUNCH_DIR / f"{name}.plist"
        print(f"  stop {name}" + ("" if target.exists() else " (no launch file)"))
        if apply:
            launchctl("bootout", f"gui/{os.getuid()}/{name}")
            if target.exists():
                aside.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.move(str(target), str(aside / target.name))
    write_registry(root, False, apply)
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def monitor(root: Path) -> int:
    """Light on purpose: it runs every 30 s, so it reads the proof file and never starts the agent's program."""
    config = load(root)
    sys.path.insert(0, config["release"])
    from core.jobs.status import build, parse_time, read_status, write_status
    jobs_root = json.loads((root / "config.json").read_text())["jobs_root"]
    for agent in AGENTS:
        shown = launchctl("print", f"gui/{os.getuid()}/{label(agent)}")
        checks = {"seat": "ok" if shown.returncode == 0 and "state = running" in shown.stdout else "stopped"}
        spec = config["programs"][agent]
        checks["program"] = "ok" if os.path.isfile(spec["binary"]) else "missing"
        try:
            proof = json.loads((fresh(root) / "state" / agent / f"proof-{agent}.json").read_text())
            checks["proof"] = "ok" if proof.get("binary_sha256") == spec["sha256"] else "program_changed_since_proof"
        except (OSError, ValueError):
            checks["proof"] = "not_proven"
        checks["records"] = records_check(root, config, agent)
        now = datetime.now(timezone.utc)
        ok = all(v == "ok" for v in checks.values())
        job = JOB_IDS[agent]
        previous = read_status(jobs_root, job + ".json") or {}
        write_status(jobs_root, job + ".json", build(
            job_id=job, host="mac", run_id=str(uuid.uuid4()), state="ok" if ok else "failed", started_at=now, finished_at=now,
            exit_code=0 if ok else 1, summary="fresh meeting seat check", results=checks,
            last_success_at=now if ok else parse_time(previous.get("last_success_at"))))
    return 0


def probe(root: Path, agent: str) -> int:
    config = load(root)
    sys.path.insert(0, config["release"])
    from services.rooms_worker.clients import Records, read_secret
    token = "rooms-connector-codex.token" if agent == "codex" else "rooms-connector-mac.token"
    try:
        client = Records(RECORDS_URL, lambda: read_secret(root / "secrets" / agent / token), profile="production")
        status, raw = client.get_bytes("/hosted-teammates", limit=65536)
        data = json.loads(raw) if status == 200 and raw is not None else {}
        return 0 if isinstance(data, dict) and data.get("teammates") == [agent] else 1
    except Exception:
        return 2


def records_check(root: Path, config: dict, agent: str) -> str:
    """In a process of its own, so a slow answer is bounded by a deadline and not only by socket timeouts."""
    argv = [config["python"], str(Path(config["release"]) / "scripts/rooms/fresh_seats.py"), "--root", str(root), "probe", "--agent", agent]
    try:
        code = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8).returncode
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return {0: "ok", 1: "refused"}.get(code, "unavailable")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", required=True)
    p.add_argument("command", choices=("prepare", "check", "install", "remove", "monitor", "probe"))
    p.add_argument("--release", help="prepare: the folder of MiniMoi code the seats run from (a copy that stays where it is)")
    p.add_argument("--python", help="prepare: the Python the seats run with (default: the one in R/config.json)")
    p.add_argument("--claude", default="/opt/homebrew/bin/claude", help="prepare: the Claude Code program")
    p.add_argument("--codex-app", default="/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app",
                   help="prepare: the Codex program bundle to keep a copy of")
    p.add_argument("--agent", choices=AGENTS)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    root = Path(a.root)
    if not (root.is_absolute() and (root / "config.json").exists() and (root / "secrets").is_dir()):
        print("--root must be the absolute production rooms folder (it holds config.json and secrets/)"); return 2
    try:
        if a.command == "prepare":
            if not a.release:
                p.error("prepare needs --release")
            return prepare(root, Path(a.release).resolve(), a.python, a.claude, Path(a.codex_app), a.apply)
        if a.command == "check":
            return check(root)
        if a.command == "install":
            return install(root, a.apply)
        if a.command == "remove":
            return remove(root, a.apply)
        if a.command == "probe":
            if not a.agent:
                p.error("probe needs --agent")
            return probe(root, a.agent)
        return monitor(root)
    except Stop as stop:
        print(f"stop: {stop}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
