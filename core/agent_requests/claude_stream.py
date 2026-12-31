"""Claude Code stream-json provider for the connection manager (SCAFFOLDING: written from the installed CLI's own help, run only against a test double so far).

It owns ONE ``claude -p --input-format stream-json --output-format stream-json`` process with a FIXED session id (``--session-id`` the first time, ``--resume`` after), an
explicit allowed-tools list, a permission mode and a spend cap. That is a real, full Claude Code session with its own saved history, started and supervised by the operator,
NOT the desktop deep session and NOT a stand-in under its name. ``probe`` never calls the model (it looks at the process and the events already read). ``deliver`` writes one
user message line and says only that the transport took it. The process is started only by ``start()``, which only an operator action calls.

Unverified live (to be proved by the first real round trip): the exact stream-json event shapes for init/result, and whether a message written while a turn runs is queued.
The reader therefore trusts only ``type`` fields it recognises, and ``probe`` calls a live process with no events yet ``idle`` (ready for stdin), never ``busy``."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import uuid
from datetime import datetime, timezone

from core.agent_requests import ledger as L
from core.agent_requests.connection import Delivery, Probe, Provider, _UUID
from core.agent_requests import processes
from core.agent_requests.spent import spent_code
from core.mc_delegation_runner import launch, launch_env

ROUTE = "claude-code.subscription"                              # the plan sign-in; no key can reach the session (R6.7-e)
LaunchRefused = launch.LaunchRefused                            # a start the launch contract refuses, before any spawn (names only)

PERMISSION_MODES = ("default", "acceptEdits", "plan")          # bypassPermissions is not offered
_SIGNED_OUT = re.compile(r"failed to authenticate|authentication_error|oauth|please run /login|not logged in|invalid api key|\b401\b", re.I)
SIGNIN_CHECK_TIMEOUT_S = 20
_TOOL = re.compile(r"^[A-Za-z0-9_:*.\-/ ()]{1,400}$")
BUDGET_MAX_USD = 50.0


def helper_selector(python: str, helper: str, root: str) -> str:
    """The ONE Bash permission a persistent session gets: the ledger helper, with this interpreter and THIS ledger, as a prefix (``--root <root>`` is part of the prefix, so only
    ``helper --root <root> <anything>`` matches). Never a general ``python`` or a bare ``Bash``."""
    return f"Bash({python} {helper} --root {root}:*)"


class ClaudeStreamProvider(Provider):
    name = "claude-stream"
    dedupes_by_correlation = False

    def __init__(self, *, claude_bin: str, session_id: str, cwd: str, allowed_tools: list[str], ledger_root: str, permission_mode: str = "default",
                 max_budget_usd=5.0, resume: bool = False, display_name: str = "", helper_bash: str | None = None, popen=subprocess.Popen, recycle_fraction: float = 0.6,
                 binary_sha256: str | None = None, run=subprocess.run, thread: str | None = None, own_group: bool = False, work: dict | None = None):
        if thread is not None and not L.valid_thread(thread):
            raise ValueError("thread must be a work thread's reference")
        self._pid = None                                   # the newest process this provider started, kept after it ends
        self._stopped = "stopped"                          # what the last stop() found; a failed start keeps it for the caller
        self.thread, self.own_group = thread, own_group    # the one work thread this process serves; its own process group, so that stop() can end and check all of it
        self.helper_bash = helper_bash
        self.work = work                                   # work_trees.claude_launch: the sandbox and the exact commands of a session that may change files; None for every other
        if not os.path.isabs(ledger_root):
            raise ValueError("ledger_root must be an absolute path (there is no default ledger for a managed session)")
        self.ledger_root = ledger_root
        if not os.path.isabs(claude_bin) or not os.access(claude_bin, os.X_OK):
            raise ValueError("claude_bin must be an absolute path to an executable")
        if not _UUID.fullmatch(session_id or ""):
            raise ValueError("session_id must be a UUID")
        if not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise ValueError("cwd must be an existing absolute directory")
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"permission_mode must be one of {PERMISSION_MODES}")
        if not allowed_tools or any(not isinstance(t, str) or not _TOOL.fullmatch(t) for t in allowed_tools):
            raise ValueError("allowed_tools must be a non-empty list of plain tool names")
        for t in allowed_tools:                                         # a Bash permission may only be the exact ledger-helper selector, never general
            if (t == "Bash" or t.startswith("Bash(") or t.startswith("Bash ")) and t not in (helper_bash, *(work["bash"] if work else ())):
                raise ValueError("a Bash permission must be exactly the ledger-helper selector, not a general one")
        # The cap may be a number or a function that reads the limits registry at each process start (#296): a changed cap applies at the next start, never mid-process.
        self._cap_source = max_budget_usd if callable(max_budget_usd) else (lambda: max_budget_usd)
        first = self._cap_now()
        if not (0 < first <= BUDGET_MAX_USD):
            raise ValueError(f"max_budget_usd must be above 0 and at most {BUDGET_MAX_USD}")
        if not (0 < recycle_fraction < 1):
            raise ValueError("recycle_fraction must be between 0 and 1")
        self.recycle_fraction = float(recycle_fraction)
        self.claude_bin, self.session_id, self.cwd = claude_bin, session_id, cwd
        self.binary_sha256 = binary_sha256                 # the pin (--claude-bin-sha256); a start without one is refused binary_unpinned
        self.allowed_tools, self.permission_mode, self.resume = list(allowed_tools), permission_mode, resume
        self.max_budget_usd = first                      # kept for callers that read it; the effective cap of a live process is _proc_cap
        self._proc_cap = None                            # the cap THIS process was started with
        self._total = 0.0                                # what THIS process has added to the session's cost (its allowance is spent against this)
        self._child = ""                                 # an id for THIS process (a label on its records)
        self.session_total_hint = None                   # a function returning the last session total on record (the manager sets it); a resumed process continues from it
        self._origin = 0.0                               # the session total when this process started (None: not known yet)
        self._last_cum = 0.0                             # the last session total seen (Claude's total_cost_usd is for the whole SESSION, so a resumed process reports the old history too)
        self._seq = 0
        self.usage_sink = None                           # called with each cost record (the manager appends it to the day's usage file); a record without a cost says so
        self._unknown = False                            # a result arrived without a readable cost: usage may be undercounted until the process is replaced
        self._turns = 0                                  # every finished turn of every process (never reset): the manager tells turns apart by it
        self._last_turn = None
        self._last_text = ""                             # the newest turn's own closing words: read by the manager for a closing handoff, never logged
        self._run = run                                  # runs the sign-in check (``claude auth status``), never a model
        self._recycles = 0
        self.display_name = re.sub(r"[^\w .\-]", "", display_name)[:60]
        self._popen = popen
        self._proc = None
        self._busy = False
        self._ref = ""
        self._attention = ""
        self._closed = False
        self._lock = threading.Lock()

    def _cap_now(self) -> float:
        try:
            v = float(self._cap_source())
        except (TypeError, ValueError):
            v = 5.0
        return v if v == v else 5.0

    def argv(self, cap: float | None = None, floor: float = 0.0) -> list[str]:
        """The exact command line, an allowlisted array (never a shell string). ``floor`` is the session's cost so far: Claude's budget flag is compared with the SESSION total, so a
        process's allowance (``cap``) is added on top of it."""
        cap = self._cap_now() if cap is None else cap
        out = [self.claude_bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--resume" if self.resume else "--session-id", self.session_id,
               "--permission-mode", self.permission_mode, "--allowedTools", ",".join(self.allowed_tools), "--max-budget-usd", f"{cap + max(0.0, floor):g}"]
        if self.work:
            out += ["--settings", self.work["settings"], "--setting-sources", "user", "--strict-mcp-config", "--disallowedTools", ",".join(self.work["denied"])]
        if self.display_name:
            out += ["--name", self.display_name]
        return out

    def child_env(self) -> dict:
        """The session's environment, from the one launch policy (``launch_env``), never the whole parent environment: a provider key or token in this
        process's environment would make Claude Code bill the API instead of the plan sign-in. Extras by exact name only (``launch_env.EXTRA_ALLOW``): the
        child's own ledger (never the global default), ``DISABLE_AUTOUPDATER`` so the pinned CLI never replaces itself, a UTF-8 ``LANG``, and
        ``MINIMOI_THREAD`` for a process started for one work thread."""
        return launch_env.child_env({"MINIMOI_AGENT_REQUESTS_DIR": self.ledger_root, "DISABLE_AUTOUPDATER": "1", "LANG": "en_US.UTF-8",
                                     **({"MINIMOI_THREAD": self.thread} if self.thread else {})})

    def launch_record(self, env: dict) -> dict:
        """The launch contract around the environment (``launch.connection_start``): the pinned binary, the sign-in and the key-setting checks
        (names only), and the launch record. Raises ``launch.LaunchRefused`` before any spawn."""
        return launch.connection_start(tool="claude-code", route_name=ROUTE, binary=self.claude_bin, pinned=self.binary_sha256, env=env, parent=os.environ,
                                       project=self.cwd, argv=(), at=datetime.now(timezone.utc).isoformat(), session_ref=self.session_id)

    # ── operator action ──
    def start(self) -> None:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None and not self._closed
        if alive:
            return
        self.close()                                                                # a previous process that lives but has a closed transport is ended first
        env = self.child_env()
        self._launched(self.launch_record(env))                                     # refused (or unrecorded) means never started
        with self._lock:
            self._closed = False
            self._ref, self._attention = "", ""
            cap = self._cap_now()
            if not (0 < cap <= BUDGET_MAX_USD):
                cap = min(max(cap, 0.01), BUDGET_MAX_USD)
            self._proc_cap, self._total, self._seq, self._unknown = cap, 0.0, 0, False
            self._child = uuid.uuid4().hex[:12]
            origin = 0.0                                                            # a brand-new session starts at zero; a resumed one continues from the last total on record
            if self.resume:
                try:
                    hint = self.session_total_hint() if self.session_total_hint else None
                except Exception:
                    hint = None
                origin = float(hint) if isinstance(hint, (int, float)) and not isinstance(hint, bool) and hint == hint and hint >= 0 else None
            self._origin = self._last_cum = origin
            self._proc = self._popen(self.argv(cap, origin or 0.0), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=self.cwd, text=True, bufsize=1,
                                     env=env, **({"start_new_session": True} if self.own_group else {}))
            self._pid = getattr(self._proc, "pid", None)
            self._busy = False
            self.resume = True                                  # any later start continues the same saved session
            threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()

    def _read(self, proc) -> None:
        """Reads ONE process's events. Every state change is conditional on this still being the current process, so late events from an old process (after a restart) can never
        change the replacement's busy state or identity. Valid JSON of an unexpected shape is ignored; if the stream ends or the reader fails while the process still lives, the
        transport is marked closed (offline), so the supervisor restarts it."""
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                try:
                    self._handle(proc, ev)
                except Exception:
                    with self._lock:
                        if self._proc is proc and not self._attention:
                            self._attention = "malformed_event"
        except Exception:
            pass
        with self._lock:
            if self._proc is proc:
                self._busy = False
                if proc.poll() is None:
                    self._closed, self._attention = True, "transport_closed"

    def _handle(self, proc, ev: dict) -> None:
        kind = ev.get("type")
        with self._lock:
            if self._proc is not proc:
                return
            if kind == "system" and ev.get("subtype") == "init" and isinstance(ev.get("session_id"), str):
                self._ref = ev["session_id"][:80]                           # the manager compares this with the configured id and fails closed on a mismatch
            elif kind == "result":
                self._busy = False                                          # the turn ended: ready for the next notice
                cost = ev.get("total_cost_usd")                             # cumulative for the SESSION: a resumed process reports the old history too (seen live 11 Oct: 11.89, 12.26, 12.55, ... across restarts)
                self._seq += 1
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost == cost and cost >= 0:
                    cost = float(cost)
                    baseline_unknown = self._last_cum is None
                    if baseline_unknown:                                    # no total on record to measure from: this first result sets the baseline, and the record SAYS its own cost is not separable
                        delta, self._origin = 0.0, cost
                    elif cost >= self._last_cum:
                        delta = cost - self._last_cum
                    else:
                        delta = cost                                        # the total went DOWN: a different (new) session, so everything in it is new
                        self._origin = 0.0
                    rec = {"child": self._child, "seq": self._seq, "cumulative_usd": cost, "delta_usd": round(delta, 6), "unknown": False,
                           "origin_usd": self._origin, **({"baseline_unknown": True} if baseline_unknown else {})}                      # the session total when this process started, so a day's first record is measured from it
                    self._last_cum = cost
                    self._total = max(0.0, cost - (self._origin or 0.0))
                else:
                    rec = {"child": self._child, "seq": self._seq, "cumulative_usd": None, "delta_usd": 0.0, "unknown": True}
                    self._unknown = True                                    # never counted as zero: the manager refuses new work until the process is replaced
                self._turns += 1
                if self.usage_sink is not None:
                    try:
                        self.usage_sink(rec)
                    except Exception:
                        self._unknown = True                                # the record could not be kept: usage is unknown, not zero
                raw = ev.get("permission_denials")
                denied = [d.get("tool_name", "?") for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []
                failed = bool(ev.get("is_error") or (isinstance(ev.get("subtype"), str) and ev["subtype"] != "success"))
                if failed:
                    # A lost sign-in comes back as an error result (seen live 4 Dec 2026: is_error with subtype "success" and the text "Failed to authenticate:
                    # OAuth session expired and could not be refreshed"). It is named as signed_out with a fixed code; the text itself is never copied.
                    words = ev.get("result") if isinstance(ev.get("result"), str) else ""
                    if _SIGNED_OUT.search(words):
                        self._attention = "signed_out:" + ("sign_in_expired" if re.search(r"expired|refresh", words, re.I) else "sign_in_refused")
                    else:
                        self._attention = "turn_failed:" + (spent_code(words) or str(ev.get("subtype") or "error")[:40])
                elif denied:
                    self._attention = "permission_denied:" + ",".join(sorted(set(str(x) for x in denied)))[:100]     # the normal approval policy blocked a tool: shown, never auto-approved
                self._last_text = ev["result"] if isinstance(ev.get("result"), str) else ""
                self._last_turn = {"n": self._turns, "ok": not failed, "reason": self._attention if failed else ""}

    # ── cost and the restart before the cap (#296) ──
    def usage_unknown(self) -> bool:
        with self._lock:
            return self._unknown

    def usage(self) -> dict:
        with self._lock:
            return {"process_spent_usd": round(self._total, 4), "process_cap_usd": self._proc_cap, "turns": self._turns, "recycles": self._recycles, "child": self._child}

    def recycle_due(self) -> bool:
        """True when this idle process has used enough of its cap that one more turn could trip it: it is ended and a fresh one resumes the SAME session with a fresh cap."""
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None and not self._closed
            return bool(alive and not self._busy and self._proc_cap and self._total >= self.recycle_fraction * self._proc_cap)

    def recycle(self) -> None:
        self.close()
        self.start()
        with self._lock:
            self._recycles += 1

    # ── health (#784) ──
    def last_text(self) -> str:
        with self._lock:
            return self._last_text

    def last_turn(self) -> dict | None:
        with self._lock:
            return None if self._last_turn is None else dict(self._last_turn)

    def sign_in_check(self) -> tuple[bool, str] | None:
        """``claude auth status --json`` with the session's own environment (the same sign-in the session uses). No model is called. It sees a sign-in
        that is gone; a stored sign-in the server no longer honours shows up as the next turn's signed_out instead. None when it could not be run."""
        env = self.child_env()
        try:
            self.launch_record(env)                                                     # the same launch contract as a start: a binary off its pin is never run, not even to check
        except launch.LaunchRefused as exc:
            return (False, "not_signed_in") if getattr(exc, "code", "") == "signin_missing" else None
        except Exception:
            return None
        try:
            out = self._run([self.claude_bin, "auth", "status", "--json"], capture_output=True, text=True, timeout=SIGNIN_CHECK_TIMEOUT_S, env=env,
                            cwd=self.cwd, stdin=subprocess.DEVNULL)
            doc = json.loads(out.stdout or "")
        except Exception:
            return None
        if not isinstance(doc, dict) or not isinstance(doc.get("loggedIn"), bool):
            return None
        return (True, "") if doc["loggedIn"] else (False, "not_signed_in")

    # ── Provider ──
    def probe(self) -> Probe:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or self._closed:
                return Probe("offline", self._ref, self._attention if self._closed else "")
            return Probe("busy" if self._busy else "idle", self._ref or self.session_id, self._attention)

    def deliver(self, notice: str, correlation: str) -> Delivery:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or self._closed:
                return Delivery("failed", reason="not_running")          # nothing was written: definitely not taken
            if self._ref and self._ref != self.session_id:
                return Delivery("refused", reason="identity_mismatch")   # this process is a different session than the configured one: nothing was written
            line = json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": notice}]}}) + "\n"
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except (OSError, ValueError):
                return Delivery("unknown", reason="write_error")         # part of it may have gone
            self._busy = True
            self._attention = ""
            return Delivery("accepted", native_ref=self._ref or self.session_id)

    def begin(self, *, create: bool) -> str:
        self.resume = not create
        self.start()
        return self.session_id

    def rights(self) -> dict:
        """The helper's selector names an interpreter and a checkout, which move with each installed version; the right it gives is the same one, so it is named, not copied."""
        known = {self.helper_bash: "ledger-helper", **({self.work["bash"][0]: "test-command"} if self.work else {})}
        return {"allowed_tools": sorted(known.get(t, t) for t in self.allowed_tools), "permission_mode": self.permission_mode,
                **({"denied": self.work["denied"], "settings": self.work["settings"]} if self.work else {})}

    def pid(self) -> int | None:
        return self._pid

    def saved_bytes(self) -> int | None:
        return processes.newest_size(f"~/.claude/projects/*/{self.session_id}.jsonl")

    def stop(self, *, now: bool = False) -> str:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None:
            self._stopped = processes.stop_child(proc, now=now)
        return self._stopped

    def close(self) -> None:
        if self.own_group:
            self.stop(now=True)
            return
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
