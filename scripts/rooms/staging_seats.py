#!/usr/bin/env python3
"""The meeting seats of Claude Code and Codex on staging (dev.minimoi.ai), run on the workstation.

  staging_seats.py --root S prepare [--apply]    folders, a copy of the seats' code and of the Codex program, the seats' keys on the host
  staging_seats.py --root S check                is each seat ready? (no model request; prints reasons, never a value)
  staging_seats.py --root S install [--apply]    write and start the door and the ready seats; run it again after a sign-in
  staging_seats.py --root S remove  [--apply]    stop them and set their launch files aside
  staging_seats.py --root S door                 the door itself (its launch job runs this)

S is the staging folder on the workstation (it holds secrets/approved-agents). Without --apply nothing changes. The production
seats (fresh_seats.py) and Grok Build's staging seat are other jobs, and no command here touches them.

How a seat reaches staging's Records: the seat asks http://127.0.0.1:18882 on the workstation (this door). The door knows the
seat by its key, and sends the request, encrypted and without the key, through the cloud provider's command channel to
staging_seats_relay.py on the host, which adds the same seat's key there. Nothing on the internet is opened.

What the owner does himself: sign Codex in once (`check` prints the command), and approve one proof turn for each seat in
Guildhall on staging. Until then an invited seat shows as not reachable.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import plistlib
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from scripts.rooms import staging_seats_relay as relay  # noqa: E402
from scripts.rooms.fresh_seats import CODEX_BUNDLE_BINARY, INSTALLABLE, LAUNCH_DIR, Stop, launchctl, sha256_file  # noqa: E402

AGENTS = relay.SEATS
WORK_TOKEN = {"claude-code": "rooms-connector-mac.token", "codex": "rooms-connector-codex.token"}
PREFIX = "ai.minimoi.staging.rooms"
DOOR_JOB = f"{PREFIX}.seats-door"
PORT = 18882
HOST_HOME = "/opt/minimoi-staging/rooms-seats"
INSTANCE, REGION = "i-01a9760fa8a4008e2", "us-east-1"
CODE = ("services", "core", "scripts", "config")
CODEX_CATALOG = "services/rooms_connector/codex_catalog.json"
IDLE_CLAIM_S = 3.0                            # a claim waits on the host for a turn (relay.HOLD_S); a turn found sooner is seen then
LIST_KEPT_S = 30                              # "who is invited" is asked every 10 s; the door answers from its last reading


def label(agent: str) -> str:
    return f"{PREFIX}.{agent}.seat"


def base(root: Path) -> Path:
    return root / "rooms-seats"


def keys(root: Path, agent: str) -> Path:
    return root / "secrets" / "approved-agents" / agent


def load(root: Path) -> dict:
    path = base(root) / "config.json"
    if not path.exists():
        raise Stop(f"{path} is missing: run prepare first")
    return json.loads(path.read_text())


# ── the command channel to the host ─────────────────────────────────────────────────────────────────────────────────────

def aws(*args: str) -> dict:
    out = subprocess.run(["aws", "ssm", *args, "--region", REGION, "--output", "json"], capture_output=True, text=True, timeout=20)
    if out.returncode:
        raise OSError("aws: " + ("not there yet" if "InvocationDoesNotExist" in out.stderr else "refused or not reached"))
    return json.loads(out.stdout)


class Channel:
    def __init__(self, call=aws, sleep=time.sleep, clock=time.monotonic):
        self.call, self.sleep, self.clock = call, sleep, clock

    def run(self, command: str, timeout: int = 30, first: float = 0.4) -> str:
        """`first`: how long the command surely takes. Each question is a program of its own on the workstation, and it may be on a
        cafe's network, so nothing is asked before there can be an answer."""
        params = json.dumps({"commands": [command], "executionTimeout": [str(timeout)]})
        cid = self.call("send-command", "--instance-ids", INSTANCE, "--document-name", "AWS-RunShellScript", "--comment",
                        "staging meeting seats", "--parameters", params)["Command"]["CommandId"]
        until = self.clock() + timeout + 5
        wait = first
        while self.clock() < until:
            self.sleep(wait)
            wait = 1.0
            try:
                got = self.call("get-command-invocation", "--command-id", cid, "--instance-id", INSTANCE)
            except OSError:                          # asked before the host had it, or one lost question: ask again
                continue
            if got["Status"] not in ("Pending", "InProgress", "Delayed"):
                if got["Status"] != "Success":
                    raise OSError("command " + got["Status"])
                return got["StandardOutputContent"]
        raise OSError("command timeout")

    def ask(self, request: dict, key_file) -> dict:
        tool = f"python3 {HOST_HOME}/relay.py"
        kind, _, rest = self.run(f"{tool} {relay.seal(request, key_file)}", first=IDLE_CLAIM_S if request.get("path") == "/api/v1/turns/claim" else 0.4).strip().partition(" ")
        if kind == "parts":
            name, count = rest.split()
            rest = "".join(self.run(f"{tool} part {name} {n}").strip() for n in range(int(count)))
        elif kind != "whole":
            raise OSError("no answer from the host")
        return relay.unseal(rest, key_file)


# ── the door on the workstation ─────────────────────────────────────────────────────────────────────────────────────────

def seat_of(root: Path, authorization: str | None):
    """(seat, 'work' or 'member') of the key a caller shows, or None."""
    shown = hashlib.sha256((authorization or "").removeprefix("Bearer ").encode()).digest()
    for agent in AGENTS:
        for name, whose in ((WORK_TOKEN[agent], "work"), (f"{agent}.token", "member")):
            path = keys(root, agent) / name
            if path.is_file() and secrets.compare_digest(shown, hashlib.sha256(path.read_text().strip().encode()).digest()):
                return agent, whose
    return None


class Door:
    def __init__(self, root: Path, channel, clock=time.monotonic):
        self.root, self.channel, self.clock, self.kept = root, channel, clock, {}

    def answer(self, method: str, path: str, headers, body: bytes):
        """(status, content type, bytes)"""
        def refuse(status, why):
            return status, "application/json", json.dumps({"error": why}).encode()
        if path == "/health":
            return 200, "application/json", b'{"ok":true}'
        who = seat_of(self.root, headers.get("Authorization"))
        if who is None:
            return refuse(401, "unauthorized")
        seat, whose = who
        if relay.whose_key(seat, method, path) != whose:
            return refuse(403, "route_refused")
        listing = method == "GET" and path == "/api/v1/hosted-teammates"
        if listing and seat in self.kept and self.clock() - self.kept[seat][0] < LIST_KEPT_S:
            return self.kept[seat][1]
        try:
            got = self.channel.ask({"seat": seat, "method": method, "path": path, "type": headers.get("Content-Type"),
                                    "key": headers.get("Idempotency-Key"), "body": base64.b64encode(body).decode()},
                                   base(self.root) / "channel.key")
        except Exception as e:                       # the seat takes 599 as "not reached" and asks again
            return refuse(599, type(e).__name__)
        out = got["status"], got["type"], base64.b64decode(got["body"])
        if listing and out[0] == 200:
            self.kept[seat] = self.clock(), out
        return out


def serve(root: Path) -> int:
    door = Door(root, Channel())

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            return

        def handle_any(self):
            size = int(self.headers.get("Content-Length") or 0)
            started = time.monotonic()
            if size > 1_000_000:
                status, kind, data = 413, "application/json", b'{"error":"too_large"}'
            else:
                status, kind, data = door.answer(self.command, self.path, self.headers, self.rfile.read(size) if size else b"")
            if status != 200 or not self.path.endswith(("/claim", "/hosted-teammates", "/reachable")):
                print(datetime.now(timezone.utc).strftime("%FT%TZ"), self.command, self.path.split("?")[0], status,
                      f"{time.monotonic() - started:.1f}s", flush=True)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(datetime.now(timezone.utc).strftime("%FT%TZ"), "door open", flush=True)
    server.serve_forever()
    return 0


# ── the seats ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def catalog(config: dict) -> str:
    """Codex's model list for the seat. Its path is part of what the owner's proof covers, so new code keeps the old path while the
    list itself is unchanged (prepare); otherwise every update would cost the owner another proof."""
    return config.get("catalog") or str(Path(config["release"]) / CODEX_CATALOG)


def kept_catalog(config_file: Path, new: str) -> str:
    before = catalog(json.loads(config_file.read_text())) if config_file.is_file() else new
    return before if os.path.isfile(before) and sha256_file(before) == sha256_file(new) else new


def environment(root: Path, config: dict, agent: str) -> dict:
    here = base(root)
    env = {"PYTHONPATH": config["release"], "RECORDS_URL": f"http://127.0.0.1:{PORT}", "ROOMS_RECORDS_PROFILE": "dev", "ROOMS_KNOWS_WORK": "1",
           "ROOMS_TEAMMATE": agent, "ROOMS_CONNECTOR_SECRETS": str(keys(root, agent)), "ROOMS_CONNECTOR_STATE": str(here / "state" / agent)}
    if agent == "codex":
        env.update(CODEX_CLI=config["codex"], CODEX_HOME=str(here / "codex-home"), ROOMS_TURNS=str(here / "turns"), CODEX_CATALOG=catalog(config))
    else:
        env["CLAUDE_CLI"] = config["claude"]
    return env


def seat_reason(root: Path, config: dict, agent: str):
    """None when the seat may answer; otherwise the runner's own reason."""
    if not all((keys(root, agent) / n).is_file() for n in (f"{agent}.token", WORK_TOKEN[agent])):
        return "records_credential_missing"
    env = environment(root, config, agent)
    if agent == "codex":
        from services.rooms_connector.codex_runner import CodexRunner
        runner = CodexRunner(cli=env["CODEX_CLI"], home=env["CODEX_HOME"], state_dir=env["ROOMS_CONNECTOR_STATE"], turns_root=env["ROOMS_TURNS"],
                             catalog=env["CODEX_CATALOG"])
    else:
        from services.rooms_connector.claude_runner import ClaudeRunner
        runner = ClaudeRunner(cli=env["CLAUDE_CLI"], state_dir=env["ROOMS_CONNECTOR_STATE"])
    ok, reason = runner.check()
    return None if ok else reason


def door_reaches(root: Path, agent: str) -> str:
    import requests
    try:
        with requests.Session() as s:
            s.trust_env = False
            r = s.get(f"http://127.0.0.1:{PORT}/api/v1/hosted-teammates", timeout=20,
                      headers={"Authorization": "Bearer " + (keys(root, agent) / WORK_TOKEN[agent]).read_text().strip()})
        return "ok" if r.status_code == 200 and r.json().get("teammates") == [agent] else f"refused ({r.status_code})"
    except (requests.RequestException, ValueError):
        return "not reached"


def check(root: Path) -> int:
    config, worst = load(root), 0
    for agent in AGENTS:
        reason = seat_reason(root, config, agent)
        running = "state = running" in launchctl("print", f"gui/{os.getuid()}/{label(agent)}").stdout
        print(f"{agent}: {'ready' if reason is None else reason}; {'running' if running else 'not running'}; staging's Records: {door_reaches(root, agent)}")
        if reason == "signed_out" and agent == "codex":
            home = base(root) / "codex-home"
            print(f"  the owner signs in once, then install --apply:  HOME='{home}' CODEX_HOME='{home}' '{config['codex']}' login")
        if reason in INSTALLABLE[1:]:
            print("  the owner approves one proof turn for this seat in Guildhall on staging, once it is running")
        worst = max(worst, int(reason is not None))
    return worst


def host_keys(root: Path, channel: Channel) -> None:
    """The seats' keys and the channel key to the host. The host makes a key pair for this one hand-over, so that nothing
    readable stands in the command history."""
    here = base(root)
    public = channel.run(f"set -e; umask 077; mkdir -p {HOST_HOME}; cd {HOST_HOME}; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 "
                         "-out once.pem 2>/dev/null; openssl pkey -in once.pem -pubout")
    bundle = {f"{a}/{whose}.token": (keys(root, a) / name).read_text().strip()
              for a in AGENTS for name, whose in ((WORK_TOKEN[a], "work"), (f"{a}.token", "member"))}
    with tempfile.TemporaryDirectory(dir=here) as tmp:
        pem = Path(tmp) / "host.pem"
        pem.write_text(public)
        locked = subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", str(pem), "-pkeyopt", "rsa_padding_mode:oaep"],
                                input=(here / "channel.key").read_bytes(), capture_output=True, check=True).stdout
    code = base64.b64encode((REPO / "scripts/rooms/staging_seats_relay.py").read_bytes()).decode()
    done = channel.run(f"""set -e; umask 077; cd {HOST_HOME}
echo {code} | base64 -d > relay.py
echo {base64.b64encode(locked).decode()} | base64 -d | openssl pkeyutl -decrypt -inkey once.pem -pkeyopt rsa_padding_mode:oaep > channel.key
rm -f once.pem
python3 - {relay.seal(bundle, here / 'channel.key')} <<'PY'
import sys; from pathlib import Path; sys.path.insert(0, '{HOST_HOME}'); sys.dont_write_bytecode = True
import relay
for name, value in relay.unseal(sys.argv[1], relay.HOME / 'channel.key').items():
    path = relay.HOME / name; path.parent.mkdir(mode=0o700, exist_ok=True); path.write_text(value); path.chmod(0o600)
print('keys in place', len(list(relay.HOME.glob('*/*.token'))))
PY""")
    print("  host:", done.strip())


def prepare(root: Path, python: str, claude: str, codex_app: Path, apply: bool) -> int:
    here = base(root)
    commit = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "--short=9", "HEAD"], text=True).strip()
    release, source = here / f"code-{commit}", codex_app / CODEX_BUNDLE_BINARY
    for agent in AGENTS:
        if seat := [n for n in (f"{agent}.token", WORK_TOKEN[agent]) if not (keys(root, agent) / n).is_file()]:
            raise Stop(f"{agent} has no {seat[0]}: approve it in Guildhall on staging first")
    if not source.is_file():
        raise Stop(f"no Codex program at {source}")
    program = here / "programs" / f"{sha256_file(source)[:12]}.app"
    print(f"prepare {here}\n  code of {commit}\n  Codex program: a copy of {codex_app}\n  the seats' keys on the staging host, in {HOST_HOME}")
    if apply:
        for folder in (here, *(here / f for f in ("state", "turns", "logs", "programs", "codex-home", "launch-files")), *(here / "state" / a for a in AGENTS)):
            folder.mkdir(mode=0o700, exist_ok=True)
        if not release.exists():
            release.mkdir()
            tar = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD", *CODE], capture_output=True, check=True).stdout
            subprocess.run(["tar", "-x", "-C", str(release)], input=tar, check=True)
        if not program.exists():
            if subprocess.run(["cp", "-Rc", str(codex_app), str(program)], capture_output=True).returncode:
                shutil.rmtree(program, ignore_errors=True)
                shutil.copytree(codex_app, program, symlinks=True)
        if not (here / "channel.key").exists():
            fd = os.open(here / "channel.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
        host_keys(root, Channel())
        (here / "config.json").write_text(json.dumps({"release": str(release), "python": python, "claude": claude,
                                                      "codex": str(program / CODEX_BUNDLE_BINARY), "catalog": kept_catalog(here / "config.json", str(release / CODEX_CATALOG))}, indent=2) + "\n")
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def launch_files(root: Path, config: dict) -> dict:
    def job(name, args, env, log):
        out = str(base(root) / "logs" / f"{log}.log")
        return {"Label": name, "ProgramArguments": args, "EnvironmentVariables": env, "WorkingDirectory": str(base(root)), "RunAtLoad": True,
                "KeepAlive": True, "ThrottleInterval": 30, "StandardOutPath": out, "StandardErrorPath": out}
    door = [config["python"], "-u", str(Path(config["release"]) / "scripts/rooms/staging_seats.py"), "--root", str(root), "door"]
    return {DOOR_JOB: job(DOOR_JOB, door, {"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}, "door"),
            **{label(a): job(label(a), [config["python"], "-u", "-m", "services.rooms_connector.connector"], environment(root, config, a), a)
               for a in AGENTS}}


def install(root: Path, apply: bool) -> int:
    config = load(root)
    for name, doc in launch_files(root, config).items():
        agent = next((a for a in AGENTS if label(a) == name), None)
        reason = seat_reason(root, config, agent) if agent else None
        target = LAUNCH_DIR / f"{name}.plist"
        if reason not in INSTALLABLE:
            print(f"  {name}: left out ({reason})")
            continue
        if target.exists():
            print(f"  {name}: installed already")
            continue
        print(f"  start {name}")
        if apply:
            data = plistlib.dumps(doc)
            (base(root) / "launch-files" / target.name).write_bytes(data)
            target.write_bytes(data)
            target.chmod(0o600)
            if launchctl("bootstrap", f"gui/{os.getuid()}", str(target)).returncode:
                raise Stop(f"{name} did not start; remove --apply takes back what was installed")
    print("done" if apply else "nothing changed (no --apply)")
    return 0


def remove(root: Path, apply: bool) -> int:
    aside = base(root) / ("removed-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    for name in (*(label(a) for a in AGENTS), DOOR_JOB):
        target = LAUNCH_DIR / f"{name}.plist"
        print(f"  stop {name}" + ("" if target.exists() else " (not installed)"))
        if apply and target.exists():
            launchctl("bootout", f"gui/{os.getuid()}/{name}")
            aside.mkdir(mode=0o700, exist_ok=True)
            shutil.move(str(target), str(aside / target.name))
    print(f"the seats' keys stay on the host in {HOST_HOME}" if apply else "nothing changed (no --apply)")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", required=True)
    p.add_argument("command", choices=("prepare", "check", "install", "remove", "door"))
    p.add_argument("--python", default=sys.executable, help="prepare: the Python the door and the seats run with")
    p.add_argument("--claude", default="/opt/homebrew/bin/claude", help="prepare: the Claude Code program")
    p.add_argument("--codex-app", default="/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app",
                   help="prepare: the Codex program bundle to keep a copy of")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    root = Path(a.root)
    if not (root.is_absolute() and (root / "secrets" / "approved-agents").is_dir()):
        print("--root must be the absolute staging folder (it holds secrets/approved-agents)")
        return 2
    try:
        return {"prepare": lambda: prepare(root, a.python, a.claude, Path(a.codex_app), a.apply), "check": lambda: check(root),
                "install": lambda: install(root, a.apply), "remove": lambda: remove(root, a.apply), "door": lambda: serve(root)}[a.command]()
    except Stop as e:
        print(f"stopped: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
