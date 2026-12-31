"""Grok Build handoff session: a ledger connection for identity grok-build.

This is not the meeting runner and not the work-thread Grok responder. The
meeting seat is services/rooms_connector/grok_build_runner.py. Work threads
keep party grok and scripts/mc_host/grok_responder.py.

A standing TUI process does not take a ledger notice as a turn. Each request
starts one headless Grok Build process with ``-p``, the same way the meeting
runner starts one process per turn. Handoff is work, so this session may run
the ledger helper. The meeting runner stays talk only.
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
TURN_TIMEOUT_S = 300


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
        self._listening = False
        self._busy = False
        self._lock = threading.Lock()
        self._last = {"n": 0, "ok": True, "reason": ""}
        self._text = ""
        self._turn = None

    def argv(self, notice=None):
        """Headless one-shot. A bare session with stream-json stdin never starts a turn."""
        cmd = [self.cli, "-p", "--cwd", self.cwd, "--no-memory", "--no-subagents",
               "--output-format", "json", "--permission-mode", "auto", "--always-approve"]
        if notice is not None:
            cmd.append(notice)
        return cmd

    def start(self):
        with self._lock:
            self._listening = True

    def probe(self) -> Probe:
        if runtime_refusal(self.cli):
            return Probe("offline", attention="runner_unavailable")
        if not os.path.isfile(self.cli) or not os.access(self.cli, os.X_OK):
            return Probe("offline", attention="runner_unavailable")
        with self._lock:
            if self._busy:
                return Probe("busy", session_ref=self.session_id)
            if self._listening:
                return Probe("idle", session_ref=self.session_id)
        return Probe("offline")

    def deliver(self, notice: str, correlation: str) -> Delivery:
        with self._lock:
            if not self._listening:
                return Delivery("failed", "session_offline")
            if self._busy:
                return Delivery("failed", "session_busy")
            self._busy = True
        try:
            proc = self.popen(self.argv(notice), cwd=self.cwd, env=self.child_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            with self._lock:
                self._busy = False
            return Delivery("failed", "spawn_failed")
        with self._lock:
            self._proc = proc
        worker = threading.Thread(target=self._finish_turn, args=(proc,), daemon=True)
        self._turn = worker
        worker.start()
        with self._lock:
            self._last = {"n": self._last["n"] + 1, "ok": True, "reason": ""}
        return Delivery("accepted", native_ref=self.session_id)

    def _finish_turn(self, proc):
        try:
            try:
                raw = proc.stdout.read() if proc.stdout is not None else b""
            except OSError:
                raw = b""
            try:
                proc.wait(timeout=TURN_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self._kill(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            with self._lock:
                self._text = text[:8000]
                self._last = {"n": self._last["n"], "ok": proc.returncode == 0, "reason": "" if proc.returncode == 0 else f"exit_{proc.returncode}"}
        finally:
            with self._lock:
                self._busy = False

    def close(self) -> None:
        self.stop(now=True)

    def begin(self, *, create: bool) -> str:
        self.start()
        return self.session_id

    def stop(self, *, now: bool = False) -> str:
        with self._lock:
            proc = self._proc
            self._listening = False
        if proc is None:
            return "stopped"
        if proc.poll() is None:
            self._kill(proc)
            deadline = time.time() + (1 if now else 5)
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            if proc.poll() is None:
                self._kill(proc, hard=True)
        return "stopped" if proc.poll() is not None else "unverified"

    def _kill(self, proc, hard=False):
        try:
            os.killpg(proc.pid, 9 if hard else 15)
        except OSError:
            pass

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
        return {
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": os.path.expanduser("~"),
            "LANG": "en_US.UTF-8",
            "MINIMOI_AGENT_REQUESTS_DIR": self.ledger_root,
        }

    def launch_record(self, env):
        if not self.binary_sha256:
            err = ValueError("binary_unpinned")
            err.code = "binary_unpinned"
            raise err
        return {"binary": self.cli, "sha256": self.binary_sha256, "provider": self.name}
