"""One saved session for each agent and work thread, and a process only while a request is served (specs/mm13-path2.md section 6; listener spec v0.3).

The connection manager (connection.py) hands every request that names a work thread to ``ThreadSessions``. What it guarantees:
* **The thread chooses the session.** ``connection/<agent>/threads/<T-ref>/identity.json`` names the provider's session, its workspace and its rights. Work has a
  record of its own (``.../work/identity.json``) in its own git worktree, so a session that may build is never the one that answers an ask.
* **Resumed only as it was made.** Another workspace or other rights: the request waits with a named reason. A thread with no record gets a new session, and that is
  said in status.json and on the request.
* **No process between requests.** It is started for one request and ended when that turn is over; ``stopped`` is said only when it is seen to be gone
  (processes.py), and until then nothing new is started. One at a time for each agent.
* **Cut, never erased.** A session that is too long, that will not resume, or that an operator closes is moved to ``archive/`` with the reason; the next request
  starts a new one.
* **Never twice.** The manager writes its intent first, as for the standing session, so a request whose turn may have begun is not sent again after a restart.
A request with no thread is not taken here while the connection has a standing session. With none (``on_demand``) it gets a session of its own that is not kept:
nothing about it is recorded for a later turn, so a meeting turn never meets a thread's session.
"""
from __future__ import annotations

import os
import re
import subprocess
import time

from core.agent_requests import ledger as L, processes
from core.agent_requests.connection import Delivery, Probe, Provider, StateUnreadable, _safe_dir, read_json, write_json
from core.mc_delegation_runner.launch import LaunchRefused

MAX_TURNS = 20
MAX_BYTES = 2 * 1024 * 1024             # of the saved session on disk: what the tool reads back in when it resumes
TURN_TIMEOUT_S = 1800
WILL_NOT_RESUME = 2                     # this many resumed starts that ended with no turn: the saved session is given up, on the record
CUT = "cut.json"


class OnDemand(Provider):
    """What a connection with no standing session shows the manager: always ready, never running, never able to take a notice. The sign-in and usage questions go
    to a session of the same kind that is never started."""

    def __init__(self, template: Provider):
        self._template, self.name = template, template.name

    def __getattr__(self, name):
        return getattr(self.__dict__["_template"], name)

    def probe(self) -> Probe:
        return Probe("idle")

    def deliver(self, notice: str, correlation: str) -> Delivery:
        return Delivery("refused", reason="no_standing_session")

    def sign_in_check(self):
        return self._template.sign_in_check()

    def recycle_due(self) -> bool:
        return False

    def recycle(self) -> None:
        return None


class WorkTrees:
    """The folder a ``work`` session may change: one git worktree for each agent and thread, under a root the operator names, from a base he names. The
    repository's own checkout is refused as a place for them."""

    def __init__(self, root: str, repo: str, base: str):
        if not all(isinstance(p, str) and os.path.isabs(p) and os.path.isdir(p) for p in (root, repo)) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}", base or ""):
            raise ValueError("work needs an existing absolute root folder, an existing absolute repository and a plain base revision")
        self.root, self.repo, self.base = os.path.realpath(root), os.path.realpath(repo), base
        main = os.path.realpath(self._git(self.repo, "worktree", "list", "--porcelain").splitlines()[0].removeprefix("worktree "))
        if self.root == main or self.root.startswith(main + os.sep) or main.startswith(self.root + os.sep):
            raise ValueError("the work root must be outside the repository's own checkout")

    @staticmethod
    def _git(where: str, *args: str) -> str:
        done = subprocess.run(["git", "-C", where, *args], capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise ValueError(f"git {args[0]} was refused")
        return done.stdout

    def path(self, agent: str, thread: str) -> str:
        return os.path.join(self.root, agent, thread)

    def ensure(self, agent: str, thread: str) -> str:
        """That worktree, made if it is not there. Raises ValueError when what is there is not this repository's worktree."""
        path, branch = self.path(agent, thread), f"work/{agent}/{thread}"
        if not os.path.lexists(path):
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            known = subprocess.run(["git", "-C", self.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], capture_output=True, timeout=30).returncode == 0
            self._git(self.repo, "worktree", "add", *(["--", path, branch] if known else ["-b", branch, "--", path, self.base]))
        top, common = self._git(path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir").split("\n")[:2]
        ours = self._git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        if os.path.realpath(top) != path or os.path.realpath(common) != os.path.realpath(ours):
            raise ValueError("the folder is not this repository's worktree")
        return path


class _Job:
    """The one request being served, and the process serving it."""

    def __init__(self, request, provider, lane, record, created, deadline):
        self.request, self.provider, self.lane, self.record, self.created, self.deadline = request, provider, lane, record, created, deadline
        self.rid, self.thread = request["request_id"], L.thread_of(request)
        self.session, self.said, self.turn_n = "", False, None


class ThreadSessions:
    """``make(session_id=, cwd=, thread=)`` builds a provider for one session, not started (``session_id`` None: a new one)."""

    def __init__(self, make, *, workspace: str, work: WorkTrees | None = None, on_demand: bool = False, max_turns: int = MAX_TURNS, max_bytes: int = MAX_BYTES,
                 turn_timeout_s: float = TURN_TIMEOUT_S):
        if not (1 <= max_turns <= 1000 and max_bytes >= 1 and turn_timeout_s > 0):
            raise ValueError("a session's limits must be above zero")
        self.make, self.workspace, self.work, self.on_demand = make, workspace, work, on_demand
        self.max_turns, self.max_bytes, self.turn_timeout_s = max_turns, max_bytes, turn_timeout_s
        self.template = make(session_id=None, cwd=workspace, thread=None)
        self.rights = self.template.rights()
        self.m, self.job, self.left, self.last = None, None, None, None

    def attach(self, manager) -> None:
        """Bind to the manager that holds the lease. A session process an earlier manager left behind is ended before anything else can start."""
        self.m = manager
        _safe_dir(os.path.join(manager.dir, "threads"))
        self.left = manager._read_json("active.json")
        self._end_leftover()

    # ── the record of one thread's session ──
    def _lane(self, thread: str, kind: str) -> str:
        folder = os.path.join(self.m.dir, "threads", thread)
        return os.path.join(folder, "work") if kind == "work" else folder

    def _record(self, lane: str) -> dict | None:
        return read_json(os.path.join(lane, "identity.json"))

    def _save(self, lane: str, record: dict) -> None:
        for folder in ((os.path.dirname(lane), lane) if os.path.basename(lane) == "work" else (lane,)):
            _safe_dir(folder)
        write_json(os.path.join(lane, "identity.json"), record)

    def _workspace(self, request: dict) -> str:
        return self.work.path(self.m.agent, L.thread_of(request)) if L.kind_of(request) == "work" else self.workspace

    def _mismatch(self, record: dict, workspace: str) -> str:
        if record.get("workspace") != workspace:
            return "thread_session_workspace_changed"
        return "thread_session_rights_changed" if record.get("rights") != self.rights else ""

    # ── what the manager asks ──
    def takes(self, request: dict) -> bool:
        return L.thread_of(request) is not None or self.on_demand

    def refusal(self, request: dict) -> str:
        """Why this request cannot be started now, as a fixed code, or "". Nothing is started and nothing is counted as a try."""
        kind, thread = L.kind_of(request), L.thread_of(request)
        if kind is None:
            return "request_kind_not_valid"
        if kind == "work" and (self.work is None or thread is None):
            return "work_sessions_not_enabled"
        record = self._record(self._lane(thread, kind)) if thread else None
        return self._mismatch(record, self._workspace(request)) if record else ""

    def cut_requested(self, hold: str = "") -> bool:
        """Carry out one cut an operator asked for (``request_cut``), if there is one. True when this pass did."""
        base = os.path.join(self.m.dir, "threads")
        for thread in sorted(os.listdir(base)):
            for lane in (os.path.join(base, thread), os.path.join(base, thread, "work")):
                asked = read_json(os.path.join(lane, CUT)) if L.valid_thread(thread) else None
                if asked is None:
                    continue
                record = self._record(lane)
                if record is None:
                    os.unlink(os.path.join(lane, CUT))
                    continue
                self._cut(lane, record, f"{asked.get('reason')} by {asked.get('by')}", hold)
                return True
        return False

    def cut_first(self, request: dict) -> bool:
        """Close this request's saved session when it must not be resumed. True when it did (or is doing so) on this pass."""
        thread = L.thread_of(request)
        lane = self._lane(thread, L.kind_of(request)) if thread else None
        record = self._record(lane) if lane else None
        why = self._worn(record) if record else ""
        if why:
            self._cut(lane, record, why, "")
        return bool(why)

    def _worn(self, record: dict) -> str:
        if not record.get("turns"):
            return "first_turn_never_finished"                  # it may or may not exist at the provider: neither creating it again nor resuming it is safe
        if record.get("failed_resumes", 0) >= WILL_NOT_RESUME:
            return "will_not_resume"
        if record["turns"] >= self.max_turns:
            return "too_many_turns"
        return "too_large" if (record.get("saved_bytes") or 0) >= self.max_bytes else ""

    def _cut(self, lane: str, record: dict, reason: str, hold: str) -> None:
        self._archive(lane, record, reason)

    def _archive(self, lane: str, record: dict, reason: str) -> None:
        folder = os.path.join(lane, "archive")
        _safe_dir(folder)
        n = 1 + len([x for x in os.listdir(folder) if x.endswith(".json")])
        write_json(os.path.join(folder, f"{n:04d}.json"), {**record, "cut_at": self.m._now(), "cut_reason": reason[:200]})
        for name in ("identity.json", CUT):
            try:
                os.unlink(os.path.join(lane, name))
            except FileNotFoundError:
                pass
        self.last = {"thread": record["thread"], "session_id": record["session_id"], "request_id": record.get("last_request"), "state": "cut", "reason": reason[:200], "at": self.m._now()}

    def _why_new(self, lane: str) -> str:
        """Said on the request when a session is new: the thread had none, or why the one before it was closed."""
        folder = os.path.join(lane, "archive")
        names = sorted(x for x in os.listdir(folder) if x.endswith(".json")) if os.path.isdir(folder) else []
        return f"the one before it was closed: {read_json(os.path.join(folder, names[-1])).get('cut_reason')}" if names else "this thread had none"

    # ── one request ──
    def serve(self, request: dict) -> Delivery:
        """Start the right session for ``request`` and hand it the notice. The caller has written its intent and has asked ``refusal`` and ``cut_first``."""
        m, thread, kind = self.m, L.thread_of(request), L.kind_of(request)
        lane = self._lane(thread, kind) if thread else None
        record = self._record(lane) if lane else None
        created = record is None
        why = self._why_new(lane) if lane and created else ""
        try:
            workspace = self.work.ensure(m.agent, thread) if kind == "work" else self.workspace
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return Delivery("failed", reason=f"worktree_refused:{exc}"[:160])
        got = self._start(request, lane, record, workspace)
        if isinstance(got, Delivery):
            return got
        job = got
        if lane:
            if created:
                job.record = {"v": 1, "agent": m.agent, "thread": thread, "session_id": job.session, "workspace": workspace, "rights": self.rights,
                              "created_at": m._now(), "why_new": why, "turns": 0, "saved_bytes": None, "total_usd": 0.0}
            job.record.update(last_used_at=m._now(), last_request=job.rid)
            self._save(lane, job.record)
        return self._hand(job, m.notice_for(request, job.session))

    def _start(self, request: dict, lane: str | None, record: dict | None, workspace: str):
        """The job, with its process running, or the Delivery that says why it did not start: nothing was handed over, so it may be tried again."""
        m, thread = self.m, L.thread_of(request)
        launched = {}
        p = self.make(session_id=record["session_id"] if record else None, cwd=workspace, thread=thread)
        job = _Job(request, p, lane, record, record is None, m.clock() + self.turn_timeout_s)

        def launch(rec):
            launched.update(rec)
            m._append_launch({**rec, "request_id": job.rid, **({"thread": thread} if thread else {})})

        def usage(rec):
            m._record_usage({**rec, "session": p.session_id})
            if job.record is not None:
                job.record["total_usd"] = rec.get("cumulative_usd")
        p.attach_launch_sink(launch)
        if hasattr(p, "usage_sink"):
            p.usage_sink = usage
            p.session_total_hint = lambda: record.get("total_usd") if record else None
        try:
            job.session = p.begin(create=record is None)
        except Exception as exc:
            code = exc.code if isinstance(exc, LaunchRefused) and getattr(exc, "code", None) else type(exc).__name__
            if record is not None:
                self._did_not_resume(lane, record, certain=code == "session_unavailable")
            self._stopped(job, p.stop(now=True))
            m.note_turn({"ok": False, "reason": f"restart_failing:{code}"})
            return Delivery("failed", reason=f"session_not_started:{code}"[:160])
        self.job = job
        m._write_json("active.json", {"pid": p.pid(), "identity": processes.identity(p.pid()), "session_id": job.session, "request_id": job.rid, "thread": thread})
        m.act_as({"session_id": job.session, "request_id": job.rid})
        m.census_thread_session(job.session, launched)
        return job

    def _hand(self, job: _Job, text: str) -> Delivery:
        try:
            got = job.provider.deliver(text, job.rid)
        except Exception as exc:
            got = Delivery("unknown", reason=f"provider_error:{type(exc).__name__}")
        if got.status not in ("accepted", "unknown"):           # certainly not taken
            self._end(job)
        return got

    def _did_not_resume(self, lane: str, record: dict, certain: bool) -> None:
        record["failed_resumes"] = WILL_NOT_RESUME if certain else record.get("failed_resumes", 0) + 1
        self._save(lane, record)

    # ── each pass while one runs ──
    def tend(self) -> Probe | None:
        """What the agent is doing for a thread, as the manager's probe, or None when no thread session is running."""
        if self.left is not None and not self._end_leftover():
            return Probe("busy", attention="stop_unverified")
        job = self.job
        if job is None:
            return None
        p, doc = job.provider, L.load(self.m.root, job.rid)
        self._announce(job, doc)
        probe = p.probe()
        if probe.session_ref and probe.session_ref != job.session:
            self._over(job, f"identity_mismatch:{probe.session_ref[:60]}")
        elif doc is not None and doc["closed"] == "cancelled":
            self._over(job, "", cancelled=True)
        elif probe.state == "offline":
            turn = p.last_turn()
            if turn is not None and turn["n"] != job.turn_n:
                self._turn_done(job, probe, turn)
            else:
                if job.record is not None and not job.created:
                    self._did_not_resume(job.lane, job.record, certain=False)
                self._over(job, probe.attention or "session_offline_before_result")
        elif probe.state == "idle":
            self._turn_done(job, probe, p.last_turn())
        elif self.m.clock() >= job.deadline:
            self._over(job, "turn_time_limit")
        if self.left is not None:
            return Probe("busy", attention="stop_unverified")
        return Probe("busy") if self.job is not None else None

    def _turn_done(self, job: _Job, probe: Probe, turn: dict | None) -> None:
        self.m.note_turn(turn or {"ok": False, "reason": probe.attention or "turn_failed"})
        if job.record is not None:
            job.record.update(turns=job.record.get("turns", 0) + 1, saved_bytes=job.provider.saved_bytes(), failed_resumes=0, last_used_at=self.m._now())
            self._save(job.lane, job.record)
        self._over(job, probe.attention)

    def _over(self, job: _Job, attention: str, *, cancelled: bool = False) -> None:
        """This request's turn is over: end the process, then say what is left to say. ``stopped`` is written only after the check."""
        how = self._end(job, now=cancelled or bool(attention))
        recs = self.m._attempts().get(job.rid, [])
        doc = L.load(self.m.root, job.rid)
        if cancelled:
            self.m.flag_once(job.rid, recs, "cancelled_and_stopped" if how == "stopped" else "cancelled_stop_unverified")
        elif attention and doc is not None and doc["closed"] is None and doc["needs_you"] is None:
            self.m.flag_once(job.rid, recs, attention)

    def _end(self, job: _Job, *, now: bool = False) -> str:
        how = job.provider.stop(now=now)
        self.m.act_as(None)
        self.m.census_thread_session(job.session, None)
        self.job = None
        self.last = {"thread": job.thread, "session_id": job.session, "request_id": job.rid, "state": how, "at": self.m._now()}
        self._stopped(job, how)
        return how

    def _stopped(self, job: _Job, how: str) -> None:
        if how == "stopped":
            try:
                os.unlink(os.path.join(self.m.dir, "active.json"))
            except FileNotFoundError:
                pass
        else:
            self.left = self.m._read_json("active.json") or {"pid": job.provider.pid(), "identity": None, "session_id": job.session, "request_id": job.rid, "thread": job.thread}

    def _end_leftover(self) -> bool:
        """End what ``active.json`` still names, or keep refusing to start anything new: two processes on one saved session would write over each other."""
        if self.left is not None:
            pid = self.left.get("pid")
            if type(pid) is int and processes.stop_leftover(pid, self.left.get("identity")) != "stopped":
                return False
            self.left = None
            try:
                os.unlink(os.path.join(self.m.dir, "active.json"))
            except FileNotFoundError:
                pass
        return True

    def _announce(self, job: _Job, doc: dict | None) -> None:
        """Say on the request that its session is new, and why. Only after the session's own receipt: a progress line would otherwise count as one."""
        if job.said or not job.created or job.record is None or doc is None or doc["closed"] == "cancelled":
            return
        if any(e["kind"] == "receipt" and e.get("actor") == self.m.agent for e in doc["events"]):
            job.said = True
            try:
                L.progress(self.m.root, job.rid, self.m.agent, f"[connection manager] A new session was started for work thread {job.thread}: {job.record['why_new']}.", session_ref=job.session)
            except L.Refused:
                pass

    def status(self) -> dict:
        """For status.json: which thread's session is running, or the last one and how it ended."""
        job = self.job
        if self.left is not None:
            return {**{k: self.left.get(k) for k in ("thread", "session_id", "request_id")}, "state": "stop_unverified"}
        if job is None:
            return self.last or {"state": "none"}
        return {"thread": job.thread, "session_id": job.session, "request_id": job.rid, "state": "running", "new": job.created,
                **({"why_new": job.record["why_new"], "turns": job.record.get("turns", 0)} if job.record else {})}

    def close(self) -> None:
        if self.job is not None:
            self._end(self.job, now=True)


# ── for the operator (scripts/agent_connection.py) ──
def request_cut(root: str, agent: str, thread: str, *, reason: str, by: str, work: bool = False) -> bool:
    """Ask for this thread's session to be closed; the running manager does it when the agent is free, or the next one does. False when it has none."""
    if not L.valid_thread(thread) or not re.fullmatch(r"[\w .,:;()/\-]{1,160}", reason or "") or by not in ("operator", "owner", "mc"):
        raise ValueError("a cut names a work thread, a short plain reason, and who asks")
    lane = os.path.join(root, "connection", agent, "threads", thread, *(["work"] if work else []))
    if read_json(os.path.join(lane, "identity.json")) is None:
        return False
    write_json(os.path.join(lane, CUT), {"reason": reason, "by": by, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return True


def _standing(root: str, agent: str) -> tuple[str, str]:
    if agent not in L.CONNECTED:
        raise ValueError("a connection is for claude-code or codex")
    if L.connection_owner(root, agent) is not None:
        raise ValueError("the connection is running; stop its launch agent first")
    folder = os.path.join(root, "connection", agent)
    return os.path.join(folder, "identity.json"), os.path.join(folder, "retired")


def retired_sessions(root: str, agent: str) -> list[str]:
    folder = os.path.join(root, "connection", agent, "retired")
    names = sorted(x for x in os.listdir(folder) if x.startswith("identity-")) if os.path.isdir(folder) else []
    return [os.path.join(folder, x) for x in names]


def retire_standing(root: str, agent: str) -> str:
    """Put the standing session's record in ``retired/`` and record that the connection has none. The provider's own saved history is not touched. Answers the
    archived path. Refused while a manager runs, and when there is no standing session."""
    path, folder = _standing(root, agent)
    have = read_json(path)
    if have is None or have.get("session_id") == L.ON_DEMAND:
        raise ValueError("no standing session is recorded")
    _safe_dir(folder)
    kept = os.path.join(folder, f"identity-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json")
    write_json(kept, have)
    write_json(path, {"agent": agent, "session_id": L.ON_DEMAND, "history": []})
    return kept


def restore_standing(root: str, agent: str) -> str:
    """Undo the newest ``retire_standing``. Thread sessions stay where they are and are not used by a connection that has no thread sessions."""
    path, _ = _standing(root, agent)
    have, kept = read_json(path), retired_sessions(root, agent)
    if not kept or (have is not None and have.get("session_id") != L.ON_DEMAND):
        raise ValueError("no retired standing session to put back, or another one is recorded")
    write_json(path, read_json(kept[-1]))
    os.rename(kept[-1], kept[-1].replace("identity-", "restored-"))
    return path
