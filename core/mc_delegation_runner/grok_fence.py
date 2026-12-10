"""The fence around a Grok CLI build (docs/specs/three_builders_2026-12-09.md, sandbox rules in
docs/specs/builder_tests_sandbox_2026-12-09.md).

Grok's own sandbox cannot block network for its commands on macOS, so MiniMoi fences the whole Grok run:

    runner ─▶ grok_fence.py ─┬─ gate: a local HTTPS CONNECT proxy, only GATE_HOSTS:443 get through
                             └─ sandbox-exec ─▶ grok ─▶ its commands and the tests (all inherit the profile)

The profile lets the Grok process tree write only in the checkout, the job's temporary folder and Grok's own state,
reach the network only through the gate on 127.0.0.1, and read none of the credential folders. Everything Grok starts,
tests included, inherits it. The gate runs here, outside the sandbox. Standard library only; run with -I.

    python3 -I grok_fence.py --checkout DIR --tmp DIR -- /path/to/grok -p ...
"""

from __future__ import annotations

import argparse
import os
import select
import socket
import subprocess
import sys
import threading
from pathlib import Path

# Grok's model routes: the plan login goes through cli-chat-proxy.grok.com, an API key through api.x.ai (probe, 10 Dec).
GATE_HOSTS = ("cli-chat-proxy.grok.com", "api.x.ai")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SECRET_READS = (".ssh", ".aws", ".config/gh", ".netrc", ".gnupg", ".docker/config.json", "minimoi-runtime/credentials",
                ".claude", ".claude.json", ".codex")
# Grok's home (~/.grok) is writable only here: its sign-in (a token refresh rewrites auth.json), its run records and
# caches. Everything else there (settings, hooks, skills, plugins, bundled agents, the updater's downloads, shell
# completions the owner's shell loads) stays read-only, so a build cannot change what Grok or the shell runs later.
GROK_STATE_FOLDERS = ("sessions", "logs", "process-records", "long-running-background-tasks", "memtrace")
GROK_STATE_FILES = ("auth.json", "active_sessions", "models_cache.json", "campaigns_state.json", "announcements.json",
                    "slash-mru.json", "tip_cursor.json", "worktrees.db", "agent_id")      # each also with its .lock etc.
# macOS services a build must not reach: starting jobs or apps outside the sandbox (launchd, LaunchServices, Apple
# Events) and the Keychain (cross review, 10 Dec).
MACH_DENIED_PREFIXES = ("com.apple.coreservices.launchservicesd", "com.apple.lsd.", "com.apple.SecurityServer",
                        "com.apple.securityd", "com.apple.secd", "com.apple.trustd.agent", "com.apple.security.",
                        "com.apple.ctkd", "com.apple.coreservices.quarantine-resolver", "com.apple.pasteboard.",
                        "com.apple.tccd", "com.apple.windowserver", "com.apple.dock.", "com.apple.ScreenCapture",
                        "com.apple.screencapture", "com.apple.backgroundtaskmanagement", "com.apple.xpc.smd")
# Grok's Claude Code and Cursor compatibility scans, memory, workflows and telemetry: all off for a build.
CHILD_ENV = {f"GROK_{v}_{k}_ENABLED": "0" for v in ("CLAUDE", "CURSOR")
             for k in ("MCPS", "SKILLS", "HOOKS", "AGENTS", "RULES")}
CHILD_ENV.update({"GROK_MEMORY": "0", "GROK_WORKFLOWS": "0", "GROK_SUBAGENTS": "0", "GROK_TELEMETRY_ENABLED": "0",
                  "GROK_FEEDBACK_ENABLED": "0"})
DROP_ENV = ("XAI_API_KEY", "GROK_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "GH_TOKEN",
            "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "NO_PROXY", "no_proxy")


class Gate:
    """HTTPS CONNECT proxy on 127.0.0.1: tunnels only to ``hosts`` on port 443, refuses everything else."""

    def __init__(self, hosts=GATE_HOSTS, log=None):
        self.hosts, self.log = frozenset(h.lower() for h in hosts), log
        self.asked: list[tuple[str, bool]] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def allowed(self, target: str) -> bool:
        host, _, port = target.rpartition(":")
        return port == "443" and host.lower() in self.hosts

    def _one(self, conn):
        try:
            conn.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1").split()
            target = line[1] if len(line) >= 2 and line[0].upper() == "CONNECT" else ""
            ok = bool(target) and self.allowed(target)
            self.asked.append((target or " ".join(line[:2]), ok))
            if self.log:
                print(f"grok_fence: gate {'allowed' if ok else 'refused'} {target or ' '.join(line[:2])}",
                      file=self.log, flush=True)
            if not ok:
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            host, _, port = target.rpartition(":")
            upstream = socket.create_connection((host, int(port)), timeout=30)
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            conn.settimeout(None)
            upstream.settimeout(None)
            pair = {conn: upstream, upstream: conn}
            while True:
                ready, _, _ = select.select(list(pair), [], [], 600)
                if not ready:
                    return
                for s in ready:
                    data = s.recv(65536)
                    if not data:
                        return
                    pair[s].sendall(data)
        except OSError:
            return
        finally:
            for s in (conn, locals().get("upstream")):
                try:
                    s and s.close()
                except OSError:
                    pass

    def close(self):
        self.sock.close()


def _q(path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rx(text: str) -> str:
    return "".join("\\" + c if c in ".^$*+?()[]{}|\\/" else c for c in text)


def profile(checkout: Path, tmp: Path, grok_home: Path, gate_port: int, home: Path) -> str:
    """The sandbox-exec profile for the whole Grok process tree. Later rules win over earlier ones."""
    real = lambda p: Path(os.path.realpath(p))
    gh, co = real(grok_home), real(checkout)
    # Grok's own cross-process lock slots live in /tmp/grok-file-lock-<uid> (debug log, 10 Dec).
    writable = [co, real(tmp), Path(f"/private/tmp/grok-file-lock-{os.getuid()}")] + [gh / f for f in GROK_STATE_FOLDERS]
    state_files = " ".join(f'(regex #"^{_rx(str(gh / f))}($|\\.)")' for f in GROK_STATE_FILES)
    rules = [
        "(version 1)",
        "(allow default)",
        # Network: nothing but the gate on 127.0.0.1 (no DNS, no Unix sockets, no other port).
        "(deny network*)",
        f'(allow network-outbound (remote ip "localhost:{gate_port}"))',
        # No way out through macOS itself: no launchd jobs, no apps or URLs opened, no Apple Events, no Keychain.
        "(deny job-creation)",
        "(deny lsopen)",
        "(deny appleevent-send)",
        "(deny mach-lookup " + " ".join(f'(global-name-prefix "{n}")' for n in MACH_DENIED_PREFIXES) + ")",
        # Writes: the checkout, the job's temporary folder and Grok's run state only.
        "(deny file-write*)",
        "(allow file-write* " + " ".join(f"(subpath {_q(p)})" for p in writable) + " " + state_files
        + ' (literal "/dev/null") (literal "/dev/stdout") (literal "/dev/stderr") (literal "/dev/dtracehelper")'
        + ' (regex #"^/dev/tty") (regex #"^/dev/fd/"))',
        # Not .git itself (no swapping in another .git), nor its hooks or config.
        f"(deny file-write* (literal {_q(co / '.git')}) (subpath {_q(co / '.git' / 'hooks')})"
        f" (literal {_q(co / '.git' / 'config')}))",
        # Reads: everything the runner can read today, except the credential folders and any .env file in the home.
        "(deny file-read* " + " ".join(f"(subpath {_q(home / p)})" for p in SECRET_READS)
        + f' (regex #"^{_rx(str(real(home)))}/.*/\\.env($|\\.)"))',
    ]
    return "\n".join(rules) + "\n"


def child_env(env: dict, tmp: Path, gate_port: int) -> dict:
    out = {k: v for k, v in env.items() if k not in DROP_ENV}
    proxy = f"http://127.0.0.1:{gate_port}"
    out.update(CHILD_ENV)
    out.update({"HTTPS_PROXY": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy, "http_proxy": proxy,
                "ALL_PROXY": proxy, "all_proxy": proxy, "TMPDIR": str(tmp),
                "MINIMOI_GROK_FENCE": "1"})                 # builder_pytest.py's marker; its EPERM probe must agree
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="grok_fence")
    ap.add_argument("--checkout", required=True, type=Path)
    ap.add_argument("--tmp", required=True, type=Path)
    ap.add_argument("--grok-home", type=Path, default=Path.home() / ".grok")
    ap.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not command:
        ap.error("no command after --")
    if not os.path.exists(SANDBOX_EXEC):                        # rule 5: no sandbox, no build
        print("grok_fence: refused: macOS sandbox-exec is missing, so Grok would run unfenced", file=sys.stderr)
        return 70
    a.tmp.mkdir(parents=True, exist_ok=True)
    gate = Gate(log=sys.stderr)
    try:
        prof = profile(a.checkout, a.tmp, a.grok_home, gate.port, Path.home())
        proc = subprocess.run([SANDBOX_EXEC, "-p", prof, *command], cwd=a.checkout,
                              env=child_env(dict(os.environ), a.tmp, gate.port))
        return proc.returncode
    finally:
        gate.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
