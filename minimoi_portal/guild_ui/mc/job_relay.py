"""The portal's client for Master Craftsman JOBS on the relay (relay v2 job protocol; overnight build, step 3).

A job is not a chat turn: it is started once, runs on the relay for minutes, and is read back by polling, so a page
reload or a portal restart never loses it and nothing is ever replayed. Three calls, all with the relay's caller token
(the one the chat path already uses):

  POST {url}/jobs                  start. Body {job_id, agent, task, inbox, deadline_s}.
        200 {"accepted": true,  "state": "running"}                      started
        200 {"accepted": false, "duplicate": true, "state": ...}         this job id is already known: NOT run again
        429 {"error": "busy"}                                            definitely not started
        other 4xx                                                        refused, definitely not started
        5xx, a timeout or a broken connection                            AMBIGUOUS: it may have started
  GET  {url}/jobs/<job_id>         status. 200 {state: running|completed|failed|stopped|unknown, elapsed_s,
        heartbeat_age_s, result: {text}, audit: {tools: [{name, target, ok}], truncated},
        writes: [{path, exists, bytes, sha256, verified}], error_class}; 404 = the relay has never heard of it.
  POST {url}/jobs/<job_id>/stop    200 {"stop": "confirmed" | "requested" | "not_running"}; 404 = unknown job.

Nothing here retries a start. The answer's fields are cleaned by ``clean_status`` before anyone uses them: the relay's
words are data, bounded and stripped of control characters, never trusted to be well formed."""
from __future__ import annotations

import re
from urllib.parse import quote

CONNECT_TIMEOUT_S = 5
START_TIMEOUT_S = 15
STATUS_TIMEOUT_S = 10
STOP_TIMEOUT_S = 10
RESULT_MAX_CHARS = 64 * 1024
AUDIT_TOOLS_MAX = 200
WRITES_MAX = 50
STATES = ("running", "completed", "failed", "stopped", "unknown")
FLAGS = ("touches_restricted_area", "write_outside_allowed_area")        # the only audit flags the relay may raise
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _text(value, limit: int) -> str:
    return _CTRL.sub("", str(value if value is not None else ""))[:limit]


def _num(value, default=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return value if value >= 0 else default


_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_COMMIT = re.compile(r"[0-9a-f]{7,40}")
_PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]{1,9}")
_CODE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}")


TEST_NOTES = ("no_tests_selected", "no_changes", "cancelled", "deadline_reached", "test_command_unavailable", "commit_failed")


_COUNT_WORDS = r"failed|passed|errors?|skipped|xfailed|xpassed|deselected|warnings?|rerun"
# pytest's closing line only, the whole line ("==== 1 failed, 6454 passed in 301.22s (0:05:01) ====", or -q's bare form):
# a traceback or source line that merely holds count words never counts (review of 6fce6144, finding 1).
# pytest-subtests adds "2 subtests passed" to the same line (chain break 79: the CoS suite's "2191 passed, 1 skipped,
# 2 subtests passed in 67.44s" was read as no totals at all).
_COUNT = rf"(?:subtests? )?(?:{_COUNT_WORDS})"
_CLOSING = re.compile(rf"=*\s*((?:\d+ {_COUNT}(?:, )?)+|no tests ran) in [\d.]+s(?: \([\d:]+\))?\s*=*")
_PAIR = re.compile(rf"(\d+) ({_COUNT})")
_FAILED_LINE = re.compile(r"(?:FAILED|ERROR) (\S+\.py(?:::.*?)?)(?: - .*)?")
_STOPPED_EARLY = re.compile(r"!+ stopping after (\d+) failures? !+")
FAILING_SHOWN = 5


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _clean_tail(summary) -> str:
    """A test tail as plain text: colour codes and control characters out (a NUL would stop the note being kept)."""
    return _CTRL.sub("", _ANSI.sub("", summary)) if isinstance(summary, str) else ""


def test_counts(summary):
    """Chain break 13 (9 Dec): what a pytest run's tail says, read rather than pasted. {"counts": "1 failed, 6,454
    passed", "failing": [test ids], "stopped_after": N or None} from pytest's closing line, or None when the tail has no
    such line (another test runner, a killed run, or output cut before it). The runner keeps the raw tail either way."""
    summary = _clean_tail(summary)
    if not summary.strip():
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
            test_id = f.group(1)[:200].replace("`", "'") if f else None    # an id must not close its code span
            if test_id and test_id not in failing:
                failing.append(test_id)
        stop = _STOPPED_EARLY.search(summary)
        return {"counts": counts, "failing": failing, "stopped_after": int(stop.group(1)) if stop else None}
    return None


def test_result_words(summary) -> str:
    """The end of the build note's test line: the counts and the failing tests, or the run's last line when pytest's
    closing line is not in the tail. Never the whole tail: that is source and traceback noise (break 13)."""
    summary = _clean_tail(summary)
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


def clean_detail(detail) -> dict | None:
    """What a delegated build's runner recorded beside its text (#693; core/mc_delegation_runner writes it as the
    delegation's result_detail), reduced to the fields the portal shows: branch, commit, whether anything changed, the
    runner's own test run, and whether a draft pull request was published. Each field is kept only when it has the
    shape it should have; anything else is dropped, never repaired. None when nothing usable came (research, or a build
    whose agent run did not complete, records only an exit code and the base commit)."""
    if not isinstance(detail, dict):
        return None
    out = {}
    if isinstance(detail.get("branch"), str) and _BRANCH.fullmatch(detail["branch"]):
        out["branch"] = detail["branch"]
    if isinstance(detail.get("commit"), str) and _COMMIT.fullmatch(detail["commit"]):
        out["commit"] = detail["commit"]
    if isinstance(detail.get("changed"), bool):
        out["changed"] = detail["changed"]
    tests = detail.get("tests")
    if isinstance(tests, dict):
        command, code = tests.get("command"), tests.get("exit_code")
        if isinstance(command, list):
            command = " ".join(str(part) for part in command[:40] if isinstance(part, str))
        # The totals are read here, from the runner's whole tail: the kept summary below is its first 300 characters on
        # one line, which is traceback, never pytest's closing line (break 13 on staging, 9 Dec).
        result = test_result_words(tests.get("summary")).removeprefix(". ")
        out["tests"] = {"result": result,
                        "command": _text(command, 300).replace("\n", " ").strip() if isinstance(command, str) else None,
                        "exit_code": code if isinstance(code, int) and not isinstance(code, bool) else None,
                        "summary": _text(tests.get("summary"), 300).replace("\n", " ").strip(),
                        "duration_s": _num(tests.get("duration_s")), "timed_out": tests.get("timed_out") is True}
        if tests.get("note") in TEST_NOTES:
            out["tests"]["note"] = tests["note"]
    publish = detail.get("publish")
    if isinstance(publish, dict) and isinstance(publish.get("state"), str) and _CODE.fullmatch(publish["state"]):
        out["publish"] = {"state": publish["state"]}
        if isinstance(publish.get("code"), str) and _CODE.fullmatch(publish["code"]):
            out["publish"]["code"] = publish["code"]
        # A link counts only for a build the runner says it published.
        url = detail.get("pr_url") if isinstance(detail.get("pr_url"), str) else publish.get("pr_url")
        if publish["state"] == "published" and isinstance(url, str) and _PR_URL.fullmatch(url):
            out["pr_url"] = url
    base = detail.get("base_ref")
    if out and isinstance(base, str) and (_COMMIT.fullmatch(base) or _BRANCH.fullmatch(base)):
        out["base_ref"] = base          # what a build started from (break 68b: main, not the open pull request's branch)
    return out or None


def clean_status(data) -> dict | None:
    """The relay's status answer reduced to what the portal may keep, or None when it is not a status at all."""
    if not isinstance(data, dict) or data.get("state") not in STATES:
        return None
    result = data.get("result")
    text = result.get("text") if isinstance(result, dict) else None
    audit = data.get("audit") if isinstance(data.get("audit"), dict) else {}
    tools = []
    for t in (audit.get("tools") or [])[:AUDIT_TOOLS_MAX] if isinstance(audit.get("tools"), list) else []:
        if isinstance(t, dict):
            tool = {"name": _text(t.get("name"), 60), "target": _text(t.get("target"), 300), "ok": bool(t.get("ok", True))}
            if t.get("flag") in FLAGS:
                tool["flag"] = t["flag"]
            tools.append(tool)
    writes = []
    for w in (data.get("writes") or [])[:WRITES_MAX] if isinstance(data.get("writes"), list) else []:
        if isinstance(w, dict):
            writes.append({"path": _text(w.get("path"), 300), "exists": bool(w.get("exists")), "bytes": _num(w.get("bytes")),
                           "sha256": _text(w.get("sha256"), 64) if re.fullmatch(r"[0-9a-f]{64}", str(w.get("sha256") or "")) else "",
                           "verified": bool(w.get("verified"))})
    waiting = data.get("waiting")
    return {"waiting": ({"runner_away": bool(waiting.get("runner_away")),
                         "runner_silent_since": _num(waiting.get("runner_silent_since"))}
                        if isinstance(waiting, dict) else None),
            "state": data["state"], "elapsed_s": _num(data.get("elapsed_s"), 0), "heartbeat_age_s": _num(data.get("heartbeat_age_s")),
            "result_text": _text(text, RESULT_MAX_CHARS + 1) if isinstance(text, str) else None,
            "tools": tools, "tools_truncated": bool(audit.get("truncated")) or (isinstance(audit.get("tools"), list) and len(audit["tools"]) > AUDIT_TOOLS_MAX),
            "audit_available": audit.get("available") is not False,
            "writes": writes, "error_class": _text(data.get("error_class"), 40) or None,
            "detail": clean_detail(data.get("detail"))}


class JobRelay:
    def __init__(self, url, token, *, http_get=None, http_post=None):
        self.url = (url or "").rstrip("/")
        self._token = token or ""
        if http_get is None or http_post is None:
            import requests
            http_get = http_get or requests.get
            http_post = http_post or requests.post
        self._get, self._post = http_get, http_post

    @classmethod
    def from_env(cls, environ, *, http_get=None, http_post=None):
        return cls(environ.get("MC_RUNTIME_URL"), environ.get("MC_RUNTIME_TOKEN"), http_get=http_get, http_post=http_post)

    @property
    def connected(self) -> bool:
        return bool(self.url and self._token)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    @staticmethod
    def _json(resp):
        try:
            return resp.json()
        except Exception:
            return None

    def start(self, spec: dict) -> tuple[str, dict]:
        """('accepted' | 'duplicate' | 'busy' | 'refused' | 'ambiguous', detail). One attempt, never retried."""
        import json
        if not self.connected:
            return "refused", {"reason": "not_connected"}
        try:
            resp = self._post(f"{self.url}/jobs", data=json.dumps(spec), headers=self._headers(), timeout=(CONNECT_TIMEOUT_S, START_TIMEOUT_S))
        except Exception as exc:
            return "ambiguous", {"reason": type(exc).__name__}
        status = getattr(resp, "status_code", 0)
        body = self._json(resp) or {}
        if status == 200 and isinstance(body, dict):
            if body.get("accepted") is True:
                return "accepted", {}
            if body.get("duplicate") is True:
                return "duplicate", {"state": body.get("state")}
        if status == 429:
            return "busy", {}
        if 400 <= status < 500:
            return "refused", {"reason": f"http_{status}", "error": _text(body.get("error") if isinstance(body, dict) else "", 60)}
        return "ambiguous", {"reason": f"http_{status}"}

    def status(self, job_id: str) -> tuple[str, dict | None]:
        """('ok', cleaned status) | ('not_found', None) | ('unreachable', None)."""
        try:
            resp = self._get(f"{self.url}/jobs/{quote(job_id, safe='')}", headers=self._headers(), timeout=(CONNECT_TIMEOUT_S, STATUS_TIMEOUT_S))
        except Exception:
            return "unreachable", None
        code = getattr(resp, "status_code", 0)
        if code == 404:
            return "not_found", None
        if code != 200:
            return "unreachable", None
        cleaned = clean_status(self._json(resp))
        return ("ok", cleaned) if cleaned is not None else ("unreachable", None)

    def stop(self, job_id: str) -> str:
        """'confirmed' | 'requested' | 'not_running' | 'not_found' | 'unreachable'."""
        try:
            resp = self._post(f"{self.url}/jobs/{quote(job_id, safe='')}/stop", data="{}", headers=self._headers(), timeout=(CONNECT_TIMEOUT_S, STOP_TIMEOUT_S))
        except Exception:
            return "unreachable"
        code = getattr(resp, "status_code", 0)
        if code == 404:
            return "not_found"
        body = self._json(resp)
        if code == 200 and isinstance(body, dict) and body.get("stop") in ("confirmed", "requested", "not_running"):
            return body["stop"]
        return "unreachable"
