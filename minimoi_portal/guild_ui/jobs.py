"""Master Craftsman jobs: work that runs in the background, in the conversation that asked for it (overnight build, step 3).

A chat turn is conversational speed. A JOB is work that may take minutes: it is started once on the relay, shown in the
conversation as a live line with Stop, and posts its result there. Everything that matters is a file, so a page reload or
a portal restart never loses a job and nothing is ever run twice.

The contract this module keeps (amendment B1 and B2):

* **Lifecycle.** queued → dispatching → running → completed | failed | stopped | unknown, plus not_started for a job the
  relay is known never to have run. A job is CLAIMED (state written and fsynced) before the relay is called, so a crash
  between the two leaves ``dispatching``, never a lost job. The relay dedupes on the job id; a start is never retried; an
  ambiguous start is settled by asking the relay for the job's status (found → follow it; never heard of → not_started;
  unreachable too long → unknown). Nothing is replayed.
* **At most once.** A job id comes from its kept note, so one note makes one job. The result is posted as a note under a
  deterministic request id, from a result frozen in the job file first, so a crash and a retry cannot post it twice or
  post two different texts.
* **Honest ends.** completed (the relay said so; "verified" is claimed only for files the relay checked), failed, stopped
  (confirmed by the relay) versus a stop that was only requested, and unknown (this page lost track). A refusal is a
  valid completed answer. A delegated job (Claude Code, Codex) has its own lasting record, so one shown as unknown takes
  the end that record gets, once, for two days; nothing is run again.
* **Bounds.** One running job per conversation, two overall, three waiting, a 30 minute deadline, a 64 KB result.
* **The task is the owner's own words**: the kept note, verbatim (scrubbed like any note sent out). A model's text is only
  ever a *proposal* to run one (``parse_proposal``), decided by the server.
* **Private.** A job starts only from an on-the-record note; a conversation that goes off the record afterwards does not
  stop a running job. Every call is owner-checked by the caller; a job belongs to its principal.
* **The switch.** All of it is behind ``MINIMOI_GUILD_JOBS`` (off by default and in production)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

from . import job_inbox
from .mc.job_relay import RESULT_MAX_CHARS

log = logging.getLogger("guild_ui.jobs")

JOBS_VAR = "MINIMOI_GUILD_JOBS"
FLAG_ON = ("1", "true", "on", "yes")
JOBS_FOLDER = "jobs"
CONV_RE = re.compile(r"^c-[0-9a-f]{12}$")
JOB_RE = re.compile(r"^j-[0-9a-f]{16}$")
STATES = ("queued", "dispatching", "running", "completed", "failed", "stopped", "unknown", "not_started")
TERMINAL = frozenset({"completed", "failed", "stopped", "unknown", "not_started"})
ACTIVE = frozenset({"queued", "dispatching", "running"})
ALLOWED = {"queued": {"dispatching", "stopped", "not_started"},
           "dispatching": {"queued", "running", "completed", "failed", "stopped", "unknown", "not_started"},
           "running": {"completed", "failed", "stopped", "unknown"},
           "unknown": {"completed", "failed", "stopped"}}           # only a delegated job's recorded end (JobManager._settle)
SETTLE_EVERY_S, SETTLE_FOR_S = 30, 48 * 3600
AGENT = "mc-agent"
TITLE_MAX = 80
RESULT_CUT_NOTE = "\n\n[The result was cut at 64 KB; the rest was not kept.]"
NOTE_SHOWN_MAX = 3600           # a conversation note holds at most 4000 characters (the floor database's limit)
BUILD_DEADLINE_S = 60 * 60       # a delegated build (#693; Robert, 27 Nov 2026). Everything else keeps Limits.deadline_s.
BRIEF_MAX_CHARS = 16_000        # the delegation envelope's bound on a brief (core/mc_delegation_runner/envelope.py)
NOTE_SHOWN_CUT = "\n\n[Showing the first part. The full result ({n:,} characters) is kept with this job: use \"Open full result\".]"


def jobs_enabled(environ) -> bool:
    return str(environ.get(JOBS_VAR, "") or "").strip().lower() in FLAG_ON


@dataclass(frozen=True)
class Limits:
    per_conversation: int = 1
    overall: int = 2
    queue: int = 3
    deadline_s: float = 30 * 60
    stop_grace_s: float = 60
    unreachable_grace_s: float = 300
    dispatch_grace_s: float = 120
    busy_attempts: int = 10


MESSAGES = {
    "queued": "Waiting for a free place to run. Nothing has started yet.",
    "dispatching": "Starting. Master Craftsman has been asked to run this job; this page has not heard back yet.",
    "running": "Running in the background. You can keep talking here; say stop to cancel it.",
    "stop_requested": "Stop requested. The relay has not confirmed it yet, so the job may still be working.",
    "completed": "Done. The result is posted in this conversation.",
    "failed": "The job failed. Nothing was run again.",
    "stopped": "Stopped: the relay confirmed it cancelled the run. A shell command it started may still be running.",
    "stopped_before_start": "Stopped before it started. Nothing was run.",
    "unknown": ("Outcome unknown: this page lost track of the job. It may still be running, or it may have finished or failed. "
                "Nothing was cancelled or run again. Check before asking again."),
    "unknown_settling": ("Outcome unknown for now: contact with the job was lost, so it may still be running or may have ended. "
                         "This page keeps checking the record and shows the outcome here once there is one. Nothing was run again."),
    "not_started": "Not started: the relay never ran this job, so nothing was changed. You can ask again.",
    "writes_verified": "The relay checked the files it recognised the run writing: they exist, with the sizes and fingerprints shown. A shell command can also change files in ways it cannot see.",
    "writes_unverified": "The relay did not confirm every file it recognised the run writing. Check them before relying on them.",
    "no_writes": "The relay recognised no file writes in this run's tool calls. A shell command can change files in ways it cannot see.",
    "flagged": "{n} tool call{s} touched an area the job rules forbid. They are marked in the list below; check what they did.",
    "audit_unavailable": "The run record could not be read, so there is no list of tool calls for this job.",
    "audit": ("A list of the tool calls recorded for this run. It is not a complete record of everything on the Mac, and the "
              "limits on what Master Craftsman may read or write are instructions to it, not enforced."),
    "empty_result": "The job finished but returned no text, so there is no answer to keep.",
}
ERROR_WORDS = {"relay_unreachable": "the relay could not be reached", "relay_lost_job": "the relay no longer knows this job",
               "interrupted": "it was interrupted before it finished",
               "stop_unconfirmed": "a requested stop was never confirmed", "deadline": "the job's time limit was reached",
               "brief_missing": "the approved design kept for this job could not be read back unchanged",
               "refused": "the relay refused to start it", "relay_busy": "the relay stayed busy", "note_missing": "the kept note could not be read",
               "empty_result": "no result text came back", "not_connected": "Master Craftsman is not connected"}


# ── the owner's words: commands and proposals, decided by the server ──────────────────────────────

_STOP_WORDS = {"stop", "stop the job", "stop job", "stop it", "cancel the job", "cancel job", "cancel it", "stop the running job"}
# The ones that name the job: in voice only these stop it ("stop" alone may answer the voice model, review B #1).
_NAMED_STOP_WORDS = {"stop the job", "stop job", "cancel the job", "cancel job", "stop the running job"}
_FORCE = re.compile(r"\brun (?:this|it|that) as a job\b")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[.!?\"'`]+", " ", (text or "").lower())).strip()


def names_the_job(text: str) -> bool:
    """A stop request that says "job" ("stop the job"), not a bare "stop" or "stop it"."""
    return _norm(text) in _NAMED_STOP_WORDS


def interpret(text: str) -> str | None:
    """'stop' when the message is only a stop request, 'run_job' when the owner asks for a job, else None. Deterministic:
    no model decides either."""
    n = _norm(text)
    if n in _STOP_WORDS:
        return "stop"
    if _FORCE.search(n):
        return "run_job"
    return None


_PROPOSAL = re.compile(r"^JOB: ([^\x00-\x1f\x7f]{1,%d})$" % TITLE_MAX)


def parse_proposal(text: str | None, *, ended_cleanly: bool) -> dict | None:
    """A conversation-lane reply may PROPOSE a job by starting with the single line ``JOB: <title>``. Only the first
    complete line of a cleanly ended stream counts; a title past 80 characters, control characters, a prefix not at the
    start, or any later ``JOB:`` line are text, not a trigger. At most one proposal per turn. The server still decides:
    the task is always the owner's own message, never anything the model wrote."""
    if not ended_cleanly or not isinstance(text, str) or not text:
        return None
    first, _, rest = text.partition("\n")
    m = _PROPOSAL.match(first.rstrip("\r"))
    if not m or not m.group(1).strip():
        return None
    return {"title": m.group(1).strip(), "rest": rest.lstrip("\n")}


def shown_in_note(text: str, limit: int = NOTE_SHOWN_MAX) -> str:
    """The part of a result that goes in the conversation note: all of it when it fits, else the first part cut at a
    paragraph or word, with a line that says the rest is kept with the job."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("\n\n", "\n", " "):
        at = cut.rfind(sep)
        if at > limit // 2:
            cut = cut[:at]
            break
    return cut.rstrip() + NOTE_SHOWN_CUT.format(n=len(text))


BUILD_FOOTER = "--- Delegated build ---"
_FOOTER_LINES = ("Branch: ", "Commit: ", "Changed: ", "Tests: ", "Pull request: ")


def build_footer(text: str):
    """(the runner's footer lines, the text before it) when a build's result ends with the runner's own six-line footer
    (core/mc_delegation_runner appends it after the agent has exited), else (None, text). Only the very end counts, and
    only in exactly that shape: the same words earlier in the text are the agent's, and are left where they are."""
    lines = (text or "").rstrip().split("\n")
    tail = lines[-6:]
    if (len(tail) != 6 or tail[0].strip() != BUILD_FOOTER
            or any(not line.startswith(start) for line, start in zip(tail[1:], _FOOTER_LINES))):
        return None, text
    return [line.rstrip()[:400] for line in tail[1:]], "\n".join(lines[:-6]).rstrip()


AGENT_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}


_COUNT_WORDS = r"failed|passed|errors?|skipped|xfailed|xpassed|deselected|warnings?|rerun"
# pytest's closing line only, the whole line ("==== 1 failed, 6454 passed in 301.22s (0:05:01) ====", or -q's bare form):
# a traceback or source line that merely holds count words never counts (review of 6fce6144, finding 1).
_CLOSING = re.compile(rf"=*\s*((?:\d+ (?:{_COUNT_WORDS})(?:, )?)+|no tests ran) in [\d.]+s(?: \([\d:]+\))?\s*=*")
_PAIR = re.compile(rf"(\d+) ({_COUNT_WORDS})")
_FAILED_LINE = re.compile(r"(?:FAILED|ERROR) (\S+\.py(?:::.*?)?)(?: - .*)?")
_STOPPED_EARLY = re.compile(r"!+ stopping after (\d+) failures? !+")
FAILING_SHOWN = 5


def test_counts(summary):
    """Chain break 13 (9 Dec): what a pytest run's tail says, read rather than pasted. {"counts": "1 failed, 6,454
    passed", "failing": [test ids], "stopped_after": N or None} from pytest's closing line, or None when the tail has no
    such line (another test runner, a killed run, or output cut before it). The runner keeps the raw tail either way."""
    if not isinstance(summary, str) or not summary.strip():
        return None
    lines = summary.replace("\r", "").splitlines()
    for line in reversed(lines):
        m = _CLOSING.fullmatch(line.strip())
        if not m:
            continue
        counts = m.group(1) if m.group(1) == "no tests ran" else ", ".join(
            f"{int(n):,} {word}" for n, word in _PAIR.findall(m.group(1)))
        failing = []
        for other in lines:
            f = _FAILED_LINE.fullmatch(other.rstrip())            # pytest's summary lines start at column 0
            if f and f.group(1) not in failing:
                failing.append(f.group(1)[:200])
        stop = _STOPPED_EARLY.search(summary)
        return {"counts": counts, "failing": failing, "stopped_after": int(stop.group(1)) if stop else None}
    return None


def test_result_words(summary) -> str:
    """The end of the build note's test line: the counts and the failing tests, or the run's last line when pytest's
    closing line is not in the tail. Never the whole tail: that is source and traceback noise (break 13)."""
    summary = summary if isinstance(summary, str) else ""
    got = test_counts(summary)
    if got:
        words = ". Result: " + got["counts"]
        if got["stopped_after"] == 1:
            words += "; the run stopped at the first failure, so later tests did not run"
        elif got["stopped_after"]:
            words += f"; the run stopped after {got['stopped_after']} failures, so later tests did not run"
        if got["failing"]:
            shown = got["failing"][:FAILING_SHOWN]
            more = len(got["failing"]) - len(shown)
            words += ". Failing: " + ", ".join(f"`{t}`" for t in shown) + (f" and {more} more" if more > 0 else "")
        return words + "."
    for line in reversed(summary.splitlines()):
        if line.strip():
            return ". No pytest totals in the kept output; its last line: «" + " ".join(line.split())[:200] + "»"
    return ""


def build_summary(detail) -> str:
    """The lead of a build's result note (#693) from the runner's structured record: what the RUNNER recorded, never the
    agent's own account. "" when the runner supplied nothing usable. A fact that was not recorded is said as missing."""
    if not isinstance(detail, dict) or not (detail.get("branch") or detail.get("tests") or detail.get("publish")):
        return ""
    lines = ["Build result, as the runner recorded it:"]
    commit = detail.get("commit")
    lines.append("- Branch: " + (detail.get("branch") or "not recorded") + (f" at commit {commit[:12]}" if commit else ", no commit"))
    if isinstance(detail.get("changed"), bool):
        lines.append("- Changed files: " + ("yes" if detail["changed"] else "none"))
    tests = detail.get("tests")
    if isinstance(tests, dict) and tests.get("command"):
        code = tests.get("exit_code")
        how = "timed out" if tests.get("timed_out") else f"exit code {code}" if code is not None else "no exit code recorded"
        lines.append(f"- Tests (run by the runner): `{tests['command']}`, {how}" + test_result_words(tests.get("summary")))
    else:
        why = (tests or {}).get("note") if isinstance(tests, dict) else None
        lines.append("- Tests: not run by the runner" + (f" ({why.replace('_', ' ')})" if why else "") + ".")
    publish = detail.get("publish") if isinstance(detail.get("publish"), dict) else {}
    if detail.get("pr_url"):
        lines.append(f"- Draft pull request: {detail['pr_url']}")
    else:
        why = publish.get("code") or publish.get("state")
        lines.append("- Pull request: not published" + (f" ({why.replace('_', ' ')})" if why else "") + ".")
    lines.append("Nothing was merged, released or deployed.")
    return "\n".join(lines)


def job_id_for(note_id: str) -> str:
    return "j-" + hashlib.sha256(("job:" + note_id).encode("utf-8")).hexdigest()[:16]


def result_request_id(job_id: str) -> str:
    return "jobres-" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:40]


def default_title(task: str) -> str:
    line = re.sub(r"\s+", " ", (task or "").strip())
    line = re.sub(r"(?i)\brun (?:this|it|that) as a job\b[.!?]*", "", line, count=1) if line else line
    line = re.sub(r"[^\w .,:;()'/&+\-]", "", line).strip(" .,:;-") or "Job"
    if len(line) <= TITLE_MAX:
        return line
    cut = line[:TITLE_MAX - 1]
    at = cut.rfind(" ")
    return (cut[:at] if at >= TITLE_MAX // 2 else cut).rstrip(" .,:;-") + "…"


# ── the store: one JSON file per job ──────────────────────────────────────────────────────────────

class JobGone(LookupError):
    pass


class BadTransition(RuntimeError):
    pass


class _Skip(Exception):
    """Raised inside a mutation to leave the job as it is."""


class JobStore:
    def __init__(self, folder: str | None):
        self.root = os.path.join(folder, JOBS_FOLDER) if folder else None

    def _dir(self, cid):
        if not self.root or not CONV_RE.fullmatch(str(cid)):
            raise JobGone(cid)
        return os.path.join(self.root, cid)

    def _path(self, cid, jid):
        if not JOB_RE.fullmatch(str(jid)):
            raise JobGone(jid)
        return os.path.join(self._dir(cid), f"{jid}.json")

    @contextmanager
    def _lock(self, cid, jid):
        d = self._dir(cid)
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(d, f"{jid}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _read(self, cid, jid):
        try:
            with open(self._path(cid, jid), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def _write(self, cid, jid, job):
        path = self._path(cid, jid)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(job, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def create(self, job: dict, *, admit=None, brief=None) -> tuple[dict, bool]:
        """(job, created). A job id that already exists is returned as it is."""
        cid, jid = job["conversation_id"], job["id"]
        with self._lock(cid, jid):
            existing = self._read(cid, jid)
            if existing is not None:
                return existing, False
            if admit is not None:
                admit()  # final authority check after the job lock, immediately before local creation
            if brief is not None:
                self.write_brief(cid, jid, brief)
                admit()  # recheck expiry/Stop after brief fsync and before publishing the job
            self._write(cid, jid, job)
            return job, True

    def get(self, cid, jid):
        try:
            return self._read(cid, jid)
        except (json.JSONDecodeError, OSError, JobGone):
            return None

    def mutate(self, cid, jid, fn):
        """Apply ``fn`` to the job under its lock, write it, return it. ``fn`` may raise _Skip to change nothing (the
        job as it stands is returned)."""
        with self._lock(cid, jid):
            job = self._read(cid, jid)
            if job is None:
                raise JobGone(jid)
            try:
                fn(job)
            except _Skip:
                return job
            self._write(cid, jid, job)
            return job

    def _result_path(self, cid, jid):
        if not JOB_RE.fullmatch(str(jid)):
            raise JobGone(jid)
        return os.path.join(self._dir(cid), f"{jid}.result.txt")

    def write_result(self, cid, jid, text: str) -> None:
        path = self._result_path(cid, jid)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _brief_path(self, cid, jid):
        if not JOB_RE.fullmatch(str(jid)):
            raise JobGone(jid)
        return os.path.join(self._dir(cid), f"{jid}.brief.txt")

    def write_brief(self, cid, jid, text: str) -> None:
        """The whole brief of a build (#693), kept beside the job before the job exists, exactly as it was approved."""
        path = self._brief_path(cid, jid)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def read_brief(self, cid, jid) -> str | None:
        try:
            with open(self._brief_path(cid, jid), encoding="utf-8", newline="") as f:
                return f.read(BRIEF_MAX_CHARS * 4 + 1)
        except (FileNotFoundError, JobGone):
            return None

    def read_result(self, cid, jid) -> str | None:
        try:
            with open(self._result_path(cid, jid), encoding="utf-8") as f:
                return f.read(RESULT_MAX_CHARS + len(RESULT_CUT_NOTE) + 16)
        except (FileNotFoundError, JobGone):
            return None

    def list(self, cid) -> list:
        try:
            names = sorted(n for n in os.listdir(self._dir(cid)) if JOB_RE.fullmatch(n[:-5]) and n.endswith(".json"))
        except (FileNotFoundError, JobGone):
            return []
        rows = [j for j in (self.get(cid, n[:-5]) for n in names) if j]
        return sorted(rows, key=lambda j: (j.get("created_at", 0), j["id"]), reverse=True)

    def active(self) -> list:
        return self.in_states(ACTIVE)

    def in_states(self, states) -> list:
        out = []
        if not self.root or not os.path.isdir(self.root):
            return out
        for cid in sorted(os.listdir(self.root)):
            if CONV_RE.fullmatch(cid):
                out.extend(j for j in self.list(cid) if j.get("state") in states)
        return sorted(out, key=lambda j: (j.get("created_at", 0), j["id"]))


def _settling(job: dict, now: float) -> bool:
    """A delegated job whose end this page missed, and whose own record may still say it."""
    return (job.get("state") == "unknown" and job.get("agent") in AGENT_NAMES
            and now - (job.get("t_unknown") or 0) < SETTLE_FOR_S)


def _closed(job: dict, settle: bool) -> bool:
    return job["state"] in TERMINAL and not (settle and job["state"] == "unknown")


def _set_state(job: dict, new: str, now: float):
    old = job["state"]
    if new not in ALLOWED.get(old, ()):
        raise BadTransition(f"{old} -> {new}")
    job["state"] = new
    job["t_" + new] = now
    if new in TERMINAL:
        job["finished_at"] = now


# ── the manager ───────────────────────────────────────────────────────────────────────────────────

class JobManager:
    """Starts, follows and ends jobs. ``tick()`` is the whole engine: one pass that polls what is running, dispatches what
    is waiting, enforces deadlines and clears old inboxes. A background ticker calls it every few seconds; tests call it
    directly with a fake clock. It is safe to call from several workers (each change is under the job's file lock)."""

    def __init__(self, folder: str, relay, *, conversations, floor_for, scrub=lambda t: t, clock=time.time,
                 limits: Limits = Limits(), touch=None):
        self.folder = folder
        self.relay = relay
        self.store = JobStore(folder)
        self.conversations = conversations
        self.floor_for = floor_for
        self.scrub = scrub
        self.clock = clock
        self.limits = limits
        self.touch = touch or (lambda conv, principal: None)
        self._tick_lock = threading.Lock()
        self.wake = threading.Event()
        self._settle_next = 0.0

    # ── starting ──
    def start(self, conv: dict, principal: str, note: dict, note_id: str, doc_ids=None, title: str | None = None,
              agent: str = AGENT, scope: str = "research", brief: str | None = None, design: dict | None = None, start_intent: dict | None = None, start_admit=None, execution_hold: bool = False):
        """(job, refusal). A refusal is (code, plain message) and means nothing was created and nothing was sent.
        ``scope``: research (read-only) by default; build only from Robert's confirmed build proposal. A build's
        ``brief`` is the whole task text (the approved design with his own note, #693) and ``design`` names what it was
        made from ({artifact_id, revision, sha256, title}); both are kept with the job, and the job sends that brief."""
        if scope not in ("research", "build"):
            return None, ("scope_invalid", "That kind of delegated work is not available. Nothing was started.")
        if brief is not None or design is not None:
            if (scope != "build" or not isinstance(brief, str) or not brief.strip() or not isinstance(design, dict)
                    or not all(isinstance(design.get(k), str) and design[k] for k in ("artifact_id", "sha256", "title"))
                    or type(design.get("revision")) is not int):
                return None, ("brief_invalid", "That build could not be prepared. Nothing was started.")
            if len(brief) > BRIEF_MAX_CHARS or len(self.scrub(brief)) > BRIEF_MAX_CHARS:
                return None, ("brief_too_large", "The design and your message are too long for one build brief. Nothing was started.")
        cid = conv.get("id", "")
        if not CONV_RE.fullmatch(str(cid)):
            return None, ("not_a_conversation", "Open a conversation to run a job; the old Shop floor thread does not run jobs.")
        if not self.relay.connected:
            return None, ("not_connected", "Master Craftsman is not connected, so no job was started.")
        if start_intent is not None:
            from uuid import UUID
            try:
                valid = (callable(start_admit) and set(start_intent) == {"operation_id", "identity"}
                         and str(UUID(start_intent["operation_id"])) == start_intent["operation_id"]
                         and re.fullmatch(r"[0-9a-f]{64}", start_intent["identity"]))
            except (ValueError, TypeError, KeyError, AttributeError):
                valid = False
            if not valid:
                return None, ("start_intent_invalid", "The job approval identity is invalid.")
            from core.mc_tools.job_starts import job_id
            jid = job_id(start_intent)
        else:
            jid = job_id_for(note_id)
        def matches(job):
            return (job.get("start_intent") == start_intent and job.get("principal") == principal
                    and job.get("note_id") == note_id and job.get("scope") == scope and job.get("agent") == agent)
        existing = self.store.get(cid, jid)
        if existing is not None:
            if start_intent is not None and not matches(existing):
                return None, ("start_intent_conflict", "That job belongs to a different approval.")
            return existing, None
        if sum(1 for j in self.store.active() if j["state"] == "queued") >= self.limits.queue:
            return None, ("queue_full", "Three jobs are already waiting. Wait for one to finish, then ask again. Nothing was started.")
        files = []
        if doc_ids:
            try:
                manifest = job_inbox.stage(self.conversations, self.folder, cid, principal, jid, list(doc_ids))
            except job_inbox.InboxRefused as exc:
                if exc.code == "exists" and self.store.get(cid, jid) is not None:      # a racing start of the same note
                    return self.store.get(cid, jid), None
                return None, (exc.code, exc.message + " Nothing was started.")
            files = [{"doc_id": f["doc_id"], "name": f["name"], "bytes": f["bytes"], "sha256": f["sha256"], "path": f["path"]}
                     for f in manifest["files"]]
        now = self.clock()
        task_text = brief if brief is not None else (note.get("text") or "")      # what the job sends: its digest covers all of it
        job = {"id": jid, "conversation_id": cid, "principal": principal, "note_id": note_id, "state": "queued", "agent": agent, "scope": scope,
               "title": (title or default_title(note.get("text", ""))), "task_sha256": hashlib.sha256(task_text.encode()).hexdigest(),
               "created_at": now, "t_queued": now, "updated_at": now, "files": files, "inbox": bool(files), "attempts": 0,
               "deadline_s": BUILD_DEADLINE_S if scope == "build" else self.limits.deadline_s, "stop_requested_at": None, "stop_outcome": None, "tools": [], "tools_truncated": False,
               "writes": [], "error_class": None, "result_note_id": None, "result_truncated": False, "result_chars": 0}
        if execution_hold:
            job["execution_hold"] = True
        if start_intent is not None:
            job["start_intent"] = dict(start_intent)
        if brief is not None:
            job.update(design_artifact_id=design["artifact_id"], design_revision=design["revision"],
                       design_sha256=design["sha256"], design_title=design["title"][:160], brief_kept=True)
            if start_intent is None:
                self.store.write_brief(cid, jid, brief)          # legacy admission
        job, created = self.store.create(job, admit=start_admit, brief=brief) if start_intent is not None else self.store.create(job)
        if start_intent is not None and not matches(job):
            return None, ("start_intent_conflict", "That job belongs to a different approval.")
        if not created and files:
            job_inbox.remove_inbox(self.folder, jid)       # a racing duplicate staged nothing of its own
        self.wake.set()
        return job, None

    # ── the engine ──
    def tick(self) -> None:
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            jobs = self.store.active()
            for j in jobs:
                if j["state"] in ("dispatching", "running"):
                    self._guard(self._poll, j)
            if self.clock() >= self._settle_next:
                self._settle_next = self.clock() + SETTLE_EVERY_S
                for j in self.store.in_states(("unknown",)):
                    if _settling(j, self.clock()):
                        self._guard(self._settle, j)
            jobs = self.store.active()
            running = [j for j in jobs if j["state"] in ("dispatching", "running")]
            for j in [j for j in jobs if j["state"] == "queued" and not j.get("execution_hold")]:           # oldest first (active() is sorted)
                per_conv = sum(1 for r in running if r["conversation_id"] == j["conversation_id"])
                if len(running) >= self.limits.overall or per_conv >= self.limits.per_conversation:
                    continue
                started = self._guard(self._dispatch, j)
                if started:
                    running.append(started)
            keep = {j["id"] for j in self.store.active()}
            try:
                job_inbox.sweep(self.folder, keep=keep, now=self.clock())
            except OSError:
                pass
        finally:
            self._tick_lock.release()

    def _guard(self, fn, job):
        try:
            return fn(job)
        except JobGone:
            return None
        except Exception:
            log.exception("job %s: %s failed; it is retried on the next pass", job.get("id"), getattr(fn, "__name__", "step"))
            return None

    def _dispatch(self, job):
        cid, jid, now = job["conversation_id"], job["id"], self.clock()

        def claim(j):
            if j["state"] != "queued":
                raise _Skip
            j["attempts"] = j.get("attempts", 0) + 1
            _set_state(j, "dispatching", now)
        claimed = self.store.mutate(cid, jid, claim)                # written and fsynced BEFORE the relay hears of it
        if claimed["state"] != "dispatching" or claimed.get("t_dispatching") != now:
            return None
        try:
            note = self._note(claimed)
        except Exception:                                   # the note store is down: nothing was sent, so try again later
            def later(j):
                if j["state"] != "dispatching":
                    raise _Skip
                if j.get("attempts", 0) >= self.limits.busy_attempts:
                    self._end(j, "not_started", "note_missing")
                else:
                    _set_state(j, "queued", self.clock())
            self.store.mutate(cid, jid, later)
            return None
        if note is None:                                    # the note really is gone, or is not the owner's: this job cannot run
            self.store.mutate(cid, jid, lambda j: self._end(j, "not_started", "note_missing"))
            return None
        task = note["text"]
        if claimed.get("brief_kept"):
            # A build sends the brief kept at Robert's yes, only if it is still byte for byte what was approved.
            task = self.store.read_brief(cid, jid)
            if task is None or hashlib.sha256(task.encode()).hexdigest() != claimed["task_sha256"]:
                self.store.mutate(cid, jid, lambda j: self._end(j, "not_started", "brief_missing"))
                return None
        spec = {"job_id": jid, "agent": claimed.get("agent", AGENT), "scope": claimed.get("scope", "research"),
                "task": self.scrub(task), "deadline_s": claimed["deadline_s"],
                **{k: claimed[k] for k in ("design_artifact_id", "design_revision", "design_sha256") if claimed.get(k)},
                "inbox": ({"job_id": jid, "files": [{"name": f["path"], "sha256": f["sha256"]} for f in claimed["files"]]} if claimed["files"] else None)}
        outcome, detail = self.relay.start(spec)
        t = self.clock()
        if outcome in ("accepted", "duplicate"):
            return self.store.mutate(cid, jid, lambda j: self._running(j, t))
        if outcome == "busy":
            def back(j):
                if j["state"] != "dispatching":
                    raise _Skip
                if j.get("attempts", 0) >= self.limits.busy_attempts:
                    self._end(j, "not_started", "relay_busy")
                else:
                    _set_state(j, "queued", t)
            self.store.mutate(cid, jid, back)
            return None
        if outcome == "refused":
            self.store.mutate(cid, jid, lambda j: self._end(j, "not_started", "refused" if detail.get("reason") != "not_connected" else "not_connected"))
            return None
        # ambiguous: it may have started. Left in dispatching; the next pass asks the relay for its status.
        self.store.mutate(cid, jid, lambda j: j.__setitem__("ambiguous_since", j.get("ambiguous_since") or t))
        return self.store.get(cid, jid)

    def _running(self, j, t):
        if j["state"] != "dispatching":
            raise _Skip
        _set_state(j, "running", t)
        j["unreachable_since"] = None

    def _end(self, j, state, error_class=None):
        if j["state"] in TERMINAL:
            raise _Skip
        _set_state(j, state, self.clock())
        if error_class:
            j["error_class"] = error_class

    def _note(self, job):
        note = self._floor(job).get_note(job["note_id"])
        if not note or note.get("who") != job["principal"] or note.get("author_kind") != "owner":
            return None
        return note

    def _floor(self, job):
        conv = self.conversations.get(job["conversation_id"], job["principal"])
        return self.floor_for(conv)

    def _poll(self, job):
        cid, jid, now = job["conversation_id"], job["id"], self.clock()
        kind, st = self.relay.status(jid)
        lim = self.limits
        if kind == "ok":
            return self._apply(job, st, now)
        if kind == "not_found":
            if job["state"] == "dispatching":
                self.store.mutate(cid, jid, lambda j: self._end(j, "not_started") if j["state"] == "dispatching" else None)
            else:
                self.store.mutate(cid, jid, lambda j: self._end(j, "unknown", "relay_lost_job"))
            return
        # unreachable
        def lost(j):
            if j["state"] not in ("dispatching", "running"):
                raise _Skip
            since = j.get("unreachable_since") or (j.get("ambiguous_since") if j["state"] == "dispatching" else None) or now
            j["unreachable_since"] = since
            grace = lim.dispatch_grace_s if j["state"] == "dispatching" else lim.unreachable_grace_s
            if now - since > grace:
                self._end(j, "unknown", "relay_unreachable")
        self.store.mutate(cid, jid, lost)
        self._enforce_time(self.store.get(cid, jid), now)

    def _settle(self, job):
        """Read the record of a job shown as unknown. Only a recorded end changes it; it is never started or stopped."""
        kind, st = self.relay.status(job["id"])
        if kind == "ok" and st["state"] in ("completed", "failed", "stopped"):
            self._apply(job, st, self.clock(), settle=True)

    def _enforce_time(self, job, now):
        if not job or job["state"] != "running":
            return
        if job.get("stop_requested_at") and now - job["stop_requested_at"] > self.limits.stop_grace_s:
            self.store.mutate(job["conversation_id"], job["id"], lambda j: self._end(j, "unknown", "stop_unconfirmed") if j["state"] == "running" else None)
        elif not job.get("stop_requested_at") and now - (job.get("t_running") or now) > job["deadline_s"]:
            self._request_stop(job, reason="deadline")

    def _apply(self, job, st, now, settle=False):
        cid, jid = job["conversation_id"], job["id"]

        def ended(j):                       # a late end: the time it took is the record's, not the time until we heard
            began = j.get("t_running") or j.get("t_dispatching")
            if settle and began and st["elapsed_s"] is not None:
                j["finished_at"] = min(now, began + st["elapsed_s"])

        def snapshot(j):
            j["tools"], j["tools_truncated"], j["writes"] = st["tools"], st["tools_truncated"], st["writes"]
            j["audit_available"] = st.get("audit_available", True)
            j["last_status_at"], j["elapsed_s"], j["heartbeat_age_s"] = now, st["elapsed_s"], st["heartbeat_age_s"]
            j["unreachable_since"] = None
            if st.get("detail"):
                j["result_detail"] = st["detail"]             # what a delegated build's runner recorded (#693)
        state = st["state"]
        if state == "running":
            def running(j):
                if j["state"] in TERMINAL:
                    raise _Skip
                if j["state"] == "dispatching":
                    _set_state(j, "running", now)
                snapshot(j)
            job = self.store.mutate(cid, jid, running)
            self._enforce_time(job, now)
            return job
        if state == "completed":
            return self._finalize_completed(job, st, now, snapshot, settle, ended)
        if state in ("failed", "stopped", "unknown"):
            def end(j):
                if _closed(j, settle):
                    raise _Skip
                snapshot(j)
                if state == "stopped":
                    j["stop_outcome"] = "confirmed"
                _set_state(j, state, now)
                ended(j)
                if settle or st["error_class"]:
                    j["error_class"] = st["error_class"] if state != "stopped" else None
            return self.store.mutate(cid, jid, end)

    def _finalize_completed(self, job, st, now, snapshot, settle=False, ended=lambda j: None):
        cid, jid = job["conversation_id"], job["id"]
        text = st["result_text"] if isinstance(st["result_text"], str) else ""
        if not text.strip():
            def empty(j):
                if _closed(j, settle):
                    raise _Skip
                snapshot(j)
                _set_state(j, "failed", now)
                ended(j)
                j["error_class"] = "empty_result"
            return self.store.mutate(cid, jid, empty)
        truncated = len(text) > RESULT_MAX_CHARS
        frozen = (text[:RESULT_MAX_CHARS] + RESULT_CUT_NOTE) if truncated else text

        def freeze(j):                                              # 1: the text is decided and saved first
            if _closed(j, settle):
                raise _Skip
            snapshot(j)
            if "result_pending" not in j:
                self.store.write_result(cid, jid, frozen)           # the whole result, kept with the job
                lead, body = "", frozen
                if j.get("scope") == "build":
                    # A build's note says the runner's own facts first: from its structured record when the relay
                    # hands that over, else from the footer the runner itself puts at the end of the text.
                    footer, rest = build_footer(frozen)
                    lead = build_summary(j.get("result_detail"))
                    if footer:
                        j["result_summary_lines"] = footer
                        body = rest or frozen
                        lead = lead or "\n".join(["Build result, as the runner recorded it:", *("- " + line for line in footer),
                                                  "Nothing was merged, released or deployed."])
                if lead and body.strip():
                    # The runner's record and the agent's account must not read as one voice (first live run, 27 Nov).
                    lead += "\n\n" + AGENT_NAMES.get(j.get("agent"), "The agent") + "'s own account, not verified by the runner:"
                j["result_pending"] = (lead + "\n\n" + shown_in_note(body, NOTE_SHOWN_MAX - len(lead) - 2)) if lead else shown_in_note(frozen)
                j["result_truncated"], j["result_chars"], j["result_in_note_cut"] = truncated, len(frozen), not j["result_pending"].endswith(body)
        job = self.store.mutate(cid, jid, freeze)
        if _closed(job, settle):
            return job
        from .stores import MASTER_CRAFTSMAN
        note = self._note(job)
        ctx = (note or {}).get("context") or {}
        floor = self._floor(job)
        # A job started from a voice consult: its result is that voice session's record, tagged before it is written,
        # so it is withheld while the session is live and revealed with it (mc_voice_reveal.tag_for_turn).
        try:
            from .mc_voice_reveal import tag_for_turn
            tag_for_turn(floor, job.get("note_id"), result_request_id(jid))
        except Exception:
            log.exception("job %s: voice session tag not kept; the result is still posted", jid)
        kept = floor.add_note(result_request_id(jid), job["result_pending"], MASTER_CRAFTSMAN, area=ctx.get("area"),   # 2: posted once
                              item_ref=ctx.get("item_ref"), page=ctx.get("page"))
        if getattr(kept, "outcome", None) != "kept" or not getattr(kept, "value", None):
            log.warning("job %s: the result could not be kept (%s); it is retried on the next pass", jid, getattr(kept, "outcome", None))
            return job
        note_id = kept.value.get("request_id") or kept.value.get("id")

        def done(j):                                                # 3: only now is it completed
            if _closed(j, settle):
                raise _Skip
            _set_state(j, "completed", now)
            ended(j)
            j["result_note_id"], j["error_class"] = note_id, None
            j.pop("result_pending", None)
        job = self.store.mutate(cid, jid, done)
        try:
            self.touch(self.conversations.get(cid, job["principal"]), job["principal"])
        except Exception:
            pass
        return job

    # ── stopping ──
    def stop(self, cid, principal, jid):
        """(job, outcome). outcome: 'stopped_before_start' | 'confirmed' | 'requested' | 'already_finished' | 'not_found'."""
        job = self.store.get(cid, jid) if JOB_RE.fullmatch(str(jid)) and CONV_RE.fullmatch(str(cid)) else None
        if job is None or job["principal"] != principal:
            return None, "not_found"
        if job["state"] in TERMINAL:
            return job, "already_finished"
        now = self.clock()
        if job["state"] == "queued":
            def never(j):
                if j["state"] != "queued":
                    raise _Skip
                j["stop_outcome"] = "never_started"
                j["stop_requested_at"] = now
                _set_state(j, "stopped", now)
            job = self.store.mutate(cid, jid, never)
            if job["state"] == "stopped":
                if job.get("inbox"):
                    job_inbox.remove_inbox(self.folder, jid)
                return job, "stopped_before_start"
            if job["state"] in TERMINAL:
                return job, "already_finished"
        return self._request_stop(job, reason="owner")

    def _request_stop(self, job, *, reason):
        cid, jid, now = job["conversation_id"], job["id"], self.clock()

        def mark(j):
            if j["state"] in TERMINAL:
                raise _Skip
            j["stop_requested_at"] = j.get("stop_requested_at") or now
            j["stop_reason"] = j.get("stop_reason") or reason
        job = self.store.mutate(cid, jid, mark)
        if job["state"] in TERMINAL:
            return job, "already_finished"
        answer = self.relay.stop(jid)
        if answer == "confirmed":
            self._guard(self._poll, self.store.get(cid, jid))        # one last read of the audit, if the relay still has it

            def confirm(j):
                if j["state"] in TERMINAL:
                    raise _Skip
                j["stop_outcome"] = "confirmed"
                _set_state(j, "stopped", self.clock())
            return self.store.mutate(cid, jid, confirm), "confirmed"
        if answer == "not_running":
            self._guard(self._poll, self.store.get(cid, jid))        # it already ended: take its real end
            return self.store.get(cid, jid), "already_finished" if self.store.get(cid, jid)["state"] in TERMINAL else "requested"
        if answer == "not_found" and job["state"] == "dispatching":
            self.store.mutate(cid, jid, lambda j: self._end(j, "not_started") if j["state"] == "dispatching" else None)
            return self.store.get(cid, jid), "already_finished"
        return self.store.get(cid, jid), "requested"                  # requested, unreachable, or not_found while running: never claimed as confirmed

    # ── what Master Craftsman may read back (minimoi_delegate_result, #693) ──
    def report(self, cid, principal, jid=None) -> dict | None:
        """One DELEGATED job of this conversation and this owner, as recorded: the named one, or the latest. None when
        there is none (another conversation's job, another owner's, or one of MC's own jobs is never returned)."""
        if not CONV_RE.fullmatch(str(cid)) or (jid is not None and not JOB_RE.fullmatch(str(jid))):
            return None
        rows = [j for j in self.store.list(cid) if j.get("principal") == principal and j.get("conversation_id") == cid
                and j.get("agent") in ("claude-code", "codex")]
        job = next((j for j in rows if jid is None or j["id"] == jid), None)
        if job is None:
            return None
        state = job["state"]
        design = ({"artifact_id": job["design_artifact_id"], "revision": job.get("design_revision"),
                   "sha256": job.get("design_sha256"), "title": job.get("design_title")}
                  if job.get("design_artifact_id") else None)
        return {"job_id": job["id"], "state": state, "active": state in ACTIVE, "scope": job.get("scope", "research"),
                "agent": job.get("agent"), "title": job.get("title") or "Job", "created_at": job.get("created_at"),
                "started_at": job.get("t_running"), "finished_at": job.get("finished_at"),
                "deadline_s": job.get("deadline_s"), "stop_requested": bool(job.get("stop_requested_at")),
                "error_class": job.get("error_class"), "status_words": self.view(job)["message"],
                "design": design, "detail": job.get("result_detail") if job.get("scope") == "build" else None,
                "summary_lines": job.get("result_summary_lines") if job.get("scope") == "build" else None,
                "text": self.store.read_result(cid, job["id"]) if state == "completed" else None}

    # ── what the browser sees ──
    def view(self, job: dict) -> dict:
        now = self.clock()
        state = job["state"]
        stop_req = bool(job.get("stop_requested_at"))
        started = job.get("t_running") or job.get("t_dispatching")
        end = job.get("finished_at")
        elapsed = int((end or now) - started) if started else 0
        writes = job.get("writes") or []
        verified = (all(w.get("verified") and w.get("exists") for w in writes) if writes else None) if state == "completed" else None
        if state == "stopped" and job.get("stop_outcome") == "never_started":
            message = MESSAGES["stopped_before_start"]
        elif state in ("running", "dispatching") and stop_req:
            message = MESSAGES["stop_requested"]
        elif _settling(job, now):
            message = MESSAGES["unknown_settling"]
        else:
            message = MESSAGES.get(state, "")
        if state in ("failed", "unknown", "not_started") and job.get("error_class"):
            why = ERROR_WORDS.get(job["error_class"], job["error_class"])
            if state == "failed":
                message = f"The job failed: {why}. Nothing was run again."
            elif state == "not_started":
                message = f"Not started: {why}. Nothing was changed. You can ask again."
            else:
                message = message + f" ({why}.)"
        flagged = sum(1 for t in job.get("tools") or [] if t.get("flag"))
        if state == "completed":
            message += " " + (MESSAGES["no_writes"] if verified is None else MESSAGES["writes_verified"] if verified else MESSAGES["writes_unverified"])
        if flagged and state in TERMINAL:
            message += " " + MESSAGES["flagged"].format(n=flagged, s="" if flagged == 1 else "s")
        if state in TERMINAL and job.get("audit_available") is False:
            message += " " + MESSAGES["audit_unavailable"]
        return {"id": job["id"], "conversation_id": job["conversation_id"], "title": job.get("title") or "Job", "state": state,
                "message": message, "created_at": job.get("created_at"), "elapsed_s": max(0, elapsed), "active": state in ACTIVE,
                "settling": _settling(job, now),
                "can_stop": state in ACTIVE, "stop_requested": stop_req, "stop_outcome": job.get("stop_outcome"),
                "files": [{"name": f["name"], "bytes": f["bytes"]} for f in job.get("files") or []],
                "tools": job.get("tools") or [], "tools_truncated": bool(job.get("tools_truncated")), "flagged": flagged,
                "audit_available": job.get("audit_available") is not False,
                "writes": [{k: w.get(k) for k in ("path", "exists", "bytes", "sha256", "verified")} for w in writes],
                "writes_verified": verified, "audit_note": MESSAGES["audit"], "enforced": False,
                "result_note_id": job.get("result_note_id"), "result_truncated": bool(job.get("result_truncated")),
                "result_full": bool(job.get("result_in_note_cut")), "result_chars": job.get("result_chars") or 0,
                "error_class": job.get("error_class"), "ended_ago_s": (max(0, int(now - end)) if end else None)}

    def views(self, cid, principal, limit=20) -> list:
        return [self.view(j) for j in self.store.list(cid) if j.get("principal") == principal][:limit]


class Ticker(threading.Thread):
    """Calls ``manager.tick()`` every few seconds, and at once when a job is started. Never raises."""

    def __init__(self, manager: JobManager, interval_s: float = 3.0):
        super().__init__(name="guild-jobs-ticker", daemon=True)
        self.manager, self.interval_s = manager, interval_s
        self._stop_flag = threading.Event()

    def run(self):
        while not self._stop_flag.is_set():
            try:
                self.manager.tick()
            except Exception:
                log.exception("job ticker pass failed")
            self.manager.wake.wait(self.interval_s)
            self.manager.wake.clear()

    def stop(self):
        self._stop_flag.set()
        self.manager.wake.set()


__all__ = ["JOBS_VAR", "jobs_enabled", "Limits", "JobManager", "JobStore", "Ticker", "interpret", "parse_proposal",
           "job_id_for", "result_request_id", "MESSAGES", "TERMINAL", "ACTIVE", "STATES", "CONV_RE", "JOB_RE", "AGENT"]
