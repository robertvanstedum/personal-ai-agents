"""Grok Build handoff session: a ledger connection for identity grok-build.

This is not the meeting runner and not the work-thread Grok responder. The
meeting seat is services/rooms_connector/grok_build_runner.py. Work threads
keep party grok and scripts/mc_host/grok_responder.py.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time

from core.agent_requests.connection import Delivery, Probe, Provider

EDITOR_LAUNCHER = "/usr/local/bin/grok-build"
WORK_THREAD_CLI = os.path.expanduser("~/.grok/bin/grok")
RESPONDER = "grok_responder.py"


def runtime_refusal(cli) -> str | None:
    if not cli or not isinstance(cli, str):
        return "runner_unavailable"
    try:
        real = os.path.realpath(cli)
    except OSError:
        return "runner_unavailable"
    if real == os.path.realpath(EDITOR_LAUNCHER) or cli == EDITOR_LAUNCHER:
        return "editor_launcher"
    if real == os.path.realpath(WORK_THREAD_CLI) or cli == WORK_THREAD_CLI:
        return "work_thread_cli"
    if os.path.basename(cli) == RESPONDER or os.path.basename(real) == RESPONDER:
        return "work_thread_responder"
    return None


class GrokBuildSessionProvider(Provider):
    name = "grok-build-session"

    def __init__(self, grok_build_bin, cwd, ledger_root, session_id, binary_sha256=None, popen=subprocess.Popen):
        refused = runtime_refusal(grok_build_bin)
        if refused:
            raise ValueError("grok-build session refused runtime: " + refused)
        if not grok_build_bin or not os.path.isabs(grok_build_bin):
            raise ValueError("grok-build needs an absolute --grok-build-bin chosen for this seat")
        self.cli, self.cwd, self.ledger_root, self.session_id = grok_build_bin, cwd, ledger_root, session_id
        self.binary_sha256, self.popen = binary_sha256, popen
        self._proc = None
        self._lock = threading.Lock()
        self._last = {"n": 0, "ok": True, "reason": ""}
        self._text = ""

    def argv(self):
        return [self.cli, "--session-id", self.session_id, "--cwd", self.cwd, "--no-memory", "--no-subagents",
                "--output-format", "stream-json"]

    def start(self):
        with self._lock:
            if self._proc and self._proc.poll() is None:
                return
            self._proc = self.popen(self.argv(), cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True)

    def probe(self) -> Probe:
        if runtime_refusal(self.cli):
            return Probe("offline", attention="runner_unavailable")
        if not os.path.isfile(self.cli) or not os.access(self.cli, os.X_OK):
            return Probe("offline", attention="runner_unavailable")
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
        return Probe("idle" if alive else "offline", session_ref=self.session_id if alive else "")

    def deliver(self, notice: str, correlation: str) -> Delivery:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return Delivery("failed", "session_offline")
        try:
            proc.stdin.write((notice + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            return Delivery("failed", "transport_closed")
        self._last = {"n": self._last["n"] + 1, "ok": True, "reason": ""}
        return Delivery("accepted")

    def close(self) -> None:
        self.stop(now=True)

    def begin(self, *, create: bool) -> str:
        self.start()
        return self.session_id

    def stop(self, *, now: bool = False) -> str:
        with self._lock:
            proc = self._proc
        if proc is None:
            return "stopped"
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, 15)
            except OSError:
                pass
            deadline = time.time() + (1 if now else 5)
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, 9)
                except OSError:
                    pass
        return "stopped" if proc.poll() is not None else "unverified"

    def rights(self) -> dict:
        return {"provider": self.name, "session_id": self.session_id, "cwd": self.cwd}

    def pid(self):
        return None if self._proc is None else self._proc.pid

    def last_text(self) -> str:
        return self._text

    def last_turn(self):
        return dict(self._last)

    def sign_in_check(self):
        path = os.path.expanduser("~/.grok/auth.json")
        return (os.path.isfile(path) and not os.path.islink(path), "" if os.path.isfile(path) else "signed_out")

    def child_env(self):
        return {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}

    def launch_record(self, env):
        if not self.binary_sha256:
            err = ValueError("binary_unpinned")
            err.code = "binary_unpinned"
            raise err
        return {"binary": self.cli, "sha256": self.binary_sha256, "provider": self.name}
