"""One build check-in: open PRs and their CI, failed releases, agents' stop lines and decisions waiting on Robert.

``check_in`` is deterministic (no model) and sends nothing to an agent session: it returns the items Robert must hear
about, a session's finished CI included. Each item has a stable key so he is told once, not every 15 minutes.

Host runtime S1-G (spec v0.5 §3.3, R4.6-b, R5.6-b), each part only when a release configures it; with none, the
check-in is exactly today's (tests/supervision/test_checkin_unchanged.py compares it byte for byte):
* ``runtime`` (core/supervision/runtime.RuntimeLink): the delegation items come from the runtime's snapshot, one rule
  set with today's keys (core/mc_delegation_dispatcher/snapshot.py; without a link the same rules read
  store.delegations(), as today).
* ``sync_view_bound_s``: the Mac sync's mirror (stop lines, the agents' exchanges) is a view; its age is the worker
  credential's last contact. Unknown or past the bound, no rule fires from it, and one ``view-stale`` item says so.
* ``watch`` ({"timeout_s": s}): production's notify-only watch of staging (R5.6-b): ``staging-silent:<host>:<since>``
  once when a watched host's heartbeat is older than the timeout, ``staging-back:<host>:<since>`` once on its return.
  Armed by the first heartbeat (a row), disarmed only by removing the credential and this configuration.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import json
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from core.mc_delegation_dispatcher.snapshot import legacy_items
from core.supervision.store import name

REPO = "robertvanstedum/personal-ai-agents"
RELEASE_WORKFLOWS = ("deploy.yml", "deploy-mc-agent.yml", "deploy-iotconnect.yml")
STALL_AFTER = timedelta(minutes=20)        # a turn that ended with no stop line, or open work, and nothing since: Robert hears
REVIEW_WAIT = timedelta(minutes=60)
RUNNER_SILENT, RUNNER_SILENT_DAY, RUNNER_RETIRED = timedelta(minutes=15), timedelta(hours=24), timedelta(days=7)
MAC_AWAKE = timedelta(minutes=3)           # the Mac's sync calls every 30 seconds
# 11 Dec: a Wi-Fi that reset connections to the site also silenced the sync, so a blocked Mac looked like a sleeping one.
RUNNER_SILENT_DAYTIME = timedelta(hours=2)     # this much silence inside the owner's day is told, sync or no sync
DAY_FROM, DAY_TO = 8, 22                       # the owner's day, on his clock
RUNNER_REPEAT = timedelta(hours=2)          # an on-and-off network: not a new pair of messages for every gap
RUNNER_NOTICE_CHANNEL = "connection"           # the outbox channel that sends each notice's words as they are
JOB_AGENTS = ("claude-code", "codex", "grok")  # a queued job of theirs is waiting for a runner
GREEN_SETTLE = timedelta(minutes=10)
# A green PR is "ready for your merge" only when GitHub says it merges cleanly and it has changed lately. One that
# conflicts with main says it needs a rebase; one untouched this long says to check it still applies.
STALE_AFTER = timedelta(days=7)
PULL_TTL = timedelta(hours=1)              # a green PR's mergeability is read at most hourly per head commit


class GitHub:
    """Public, read-only GitHub API (no credential): a check-in costs about 2 + one call per open PR."""

    def __init__(self, repo=REPO, *, opener=None):
        self.repo = repo
        self._open = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def get(self, path, **params):
        url = f"https://api.github.com/repos/{self.repo}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "MiniMoi-supervisor/1",
                                                   "X-GitHub-Api-Version": "2022-11-28"})
        with self._open(req, timeout=15) as r:
            return json.loads(r.read(5_000_000))

    def open_prs(self):
        return self.get("/pulls", state="open", per_page=30)

    def checks(self, sha):
        return self.get(f"/commits/{sha}/check-runs", per_page=100).get("check_runs", [])

    def pull(self, number, sha=None, *, now=None):
        """One PR's detail (mergeable, mergeable_state), kept an hour per head commit so a check-in adds few calls."""
        now = now or datetime.now(timezone.utc)
        cache = self.__dict__.setdefault("_pulls", {})
        hit = cache.get((number, sha))
        if hit and now - hit[0] < PULL_TTL:
            return hit[1]
        detail = self.get(f"/pulls/{number}")
        cache[(number, sha)] = (now, detail)
        return detail

    def runs(self):
        return self.get("/actions/runs", per_page=30).get("workflow_runs", [])


def _ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value


def ci_state(check_runs):
    """'none' | 'running' | 'failed' | 'passed' for one commit's check runs."""
    if not check_runs:
        return "none"
    if any(c.get("status") != "completed" for c in check_runs):
        return "running"
    bad = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
    return "failed" if any(c.get("conclusion") in bad for c in check_runs) else "passed"


def _readiness(github, pr, sha, now):
    """'ready' | 'conflict' | 'stale' for a settled green PR. Without a way to read the PR's detail (a test double, or the
    read failing), it stays 'ready', as before: the check-in never invents a conflict."""
    lookup = getattr(github, "pull", None)
    if lookup is None:
        return "ready"
    try:
        detail = lookup(pr["number"], sha, now=now)
    except Exception:
        return "ready"
    if not isinstance(detail, dict):
        return "ready"
    if detail.get("mergeable") is False or detail.get("mergeable_state") == "dirty":
        return "conflict"
    if now - _ts(pr["updated_at"]) >= STALE_AFTER:
        return "stale"
    return "ready"


def _who(stop):
    return name(stop["agent"]) + f" {stop['session'][:8]}" + \
        (f" ({stop['branch']})" if stop.get("branch") else "")


def check_in(store, github, *, now=None, since=None, runtime=None, sync_view_bound_s=None, watch=None):
    """Run one check-in. Returns (summary, items); items are {key, kind, text} for Robert, newest facts only."""
    now = now or datetime.now(timezone.utc)
    since = since or now - timedelta(hours=6)
    items, prs, failed_runs, sessions = [], [], [], []
    errors = []
    view_stale = None if sync_view_bound_s is None else _sync_view_stale(store, sync_view_bound_s)

    pr_ci = {}
    try:
        for pr in github.open_prs():
            sha = pr["head"]["sha"]
            state = "draft" if pr.get("draft") else ci_state(github.checks(sha))
            pr_ci[pr["number"]] = state
            prs.append({"number": pr["number"], "title": pr["title"][:120], "ci": state, "sha": sha[:8],
                        "branch": pr["head"].get("ref", "")})
            if state == "failed":
                items.append({"key": f"pr-failed:{pr['number']}:{sha[:12]}", "kind": "error",
                              "text": f"PR #{pr['number']} CI failed at {sha[:8]}: {pr['title'][:100]}"})
            elif state == "passed" and now - _ts(pr["updated_at"]) >= GREEN_SETTLE:
                readiness = _readiness(github, pr, sha, now)
                if readiness == "conflict":
                    items.append({"key": f"pr-conflict:{pr['number']}:{sha[:12]}", "kind": "blocked",
                                  "text": f"PR #{pr['number']} is open but conflicts with main, so it needs a rebase before "
                                          f"it can merge (its CI was green at {sha[:8]}): {pr['title'][:100]}"})
                elif readiness == "stale":
                    days = (now - _ts(pr["updated_at"])).days
                    items.append({"key": f"pr-stale:{pr['number']}:{sha[:12]}", "kind": "stalled",
                                  "text": f"PR #{pr['number']} has had no change for {days} days (CI green at {sha[:8]}); "
                                          f"check it still applies before merging: {pr['title'][:100]}"})
                else:
                    items.append({"key": f"pr-green:{pr['number']}:{sha[:12]}", "kind": "waiting_on_robert",
                                  "text": f"PR #{pr['number']} is green at {sha[:8]} and waits for your merge: "
                                          f"{pr['title'][:100]}"})
    except Exception as exc:
        errors.append(f"pull requests unreadable ({type(exc).__name__})")

    try:
        for run in github.runs():
            path = (run.get("path") or "").rsplit("/", 1)[-1]
            if path in RELEASE_WORKFLOWS and run.get("status") == "completed" and \
                    run.get("conclusion") in ("failure", "timed_out", "startup_failure") and \
                    _ts(run["updated_at"]) >= since:
                failed_runs.append({"id": run["id"], "workflow": path, "branch": run.get("head_branch")})
                items.append({"key": f"release-failed:{run['id']}", "kind": "error",
                              "text": f"Release {run.get('name') or path} failed on {run.get('head_branch')} "
                                      f"({run.get('html_url', '')})"})
    except Exception as exc:
        errors.append(f"workflow runs unreadable ({type(exc).__name__})")

    pending = store.pending()
    asked = {d["request_key"] for d in pending}
    if view_stale:          # R4.6-b: the mirror is too old to read absence from; nothing fires from it
        items.append(view_stale)
    for stop in store.latest_stops():
        age = now - stop["stopped_at"]
        sessions.append({"agent": stop["agent"], "session": stop["session"][:8], "state": stop["state"],
                         "minutes": int(age.total_seconds() // 60), "pr": stop["pr"], "needs": stop["needs"][:200]})
        who = _who(stop)
        if stop["state"] == "done" or view_stale:
            continue
        if stop["state"] in ("blocked", "error"):
            items.append({"key": f"stop:{stop['id']}", "kind": "error" if stop["state"] == "error" else "blocked",
                          "text": f"{who} {stop['state']}: {stop['needs'] or 'no reason given'}"})
        elif stop["state"] == "awaiting_owner":
            if stop["decision_key"] not in asked:   # a filed decision is sent on its own, word for word
                items.append({"key": f"stop:{stop['id']}", "kind": "waiting_on_robert",
                              "text": f"{who} waits on you: {stop['needs'] or 'no question given'}"})
        elif stop["state"] == "waiting_ci" and stop["pr"] and pr_ci.get(stop["pr"]) in ("passed", "failed"):
            # No "ci_finished" nudge any more (Robert, 28 Oct, N2): Robert hears that the CI this session waits on has
            # finished, once per conclusion; nothing wakes the session.
            conclusion = pr_ci[stop["pr"]]
            items.append({"key": f"ci-finished:{stop['id']}:{conclusion}", "kind": "stalled",
                          "text": f"{who} waits on PR #{stop['pr']}, whose CI has finished ({conclusion}); "
                                  f"nothing wakes the session."})
        elif stop["state"] == "awaiting_review" and age >= REVIEW_WAIT:
            items.append({"key": f"review-wait:{stop['id']}", "kind": "stalled",
                          "text": f"{who} has waited {int(age.total_seconds() // 60)} min for a review: "
                                  f"{stop['needs'] or ''}".strip()})
        elif stop["state"] == "unreported" and age >= STALL_AFTER and stop["escalated_at"] is None:
            # No "continue" nudge any more (Robert, 28 Oct: not a permanent feature): a silent stop is told to Robert
            # and MC as stalled, once; nothing wakes the session.
            store.mark_escalated(stop["id"])
            items.append({"key": f"stalled:{stop['id']}", "kind": "stalled",
                          "text": f"{who} stopped {int(age.total_seconds() // 60)} min ago without saying why."})
    if runtime is not None:
        # The runtime's snapshot is the one rule set (§3.3): its notices, today's delegation keys among them.
        try:
            found, running, runners, failed = runtime.check_in()
        except Exception as exc:                # the link never costs the check-in (SF3)
            found, running, runners, failed = [], [], [], [f"runtime link unreadable ({type(exc).__name__})"]
        items.extend(found)
        errors.extend(failed)
    else:
        try:
            work = store.delegations() if hasattr(store, "delegations") else {"jobs": [], "runners": []}
        except Exception as exc:
            work = {"jobs": [], "runners": []}
            errors.append(f"delegations unreadable ({type(exc).__name__})")
        found, running = legacy_items(work["jobs"])
        items.extend(found)
        runners = [{"id": r["runner_id"], "state": r["state"],
                    "seen_minutes_ago": int((r["now"] - r["seen_at"]).total_seconds() // 60)}
                   for r in work["runners"]]
    try:     # with a runtime too: its snapshot watches its own hosts, not the version 1 runner on the Mac
        if runtime is not None:
            work = store.delegations() if hasattr(store, "delegations") else {"runners": []}
        items.extend(_silent_runners(store, work["runners"], work.get("jobs") or []))
    except Exception as exc:
        errors.append(f"runner contact unreadable ({type(exc).__name__})")
    try:     # an agent asking Robert through the ledger (needs-you) reaches him once, word for word
        for e in (store.recent_exchanges(kinds=["needs_you"], limit=10)
                  if hasattr(store, "recent_exchanges") and not view_stale else []):
            items.append({"key": f"exchange-needs:{e['event_key']}", "kind": "waiting_on_robert",
                          "text": f"{name(e['actor'])} asks you: {e['text'][:300]}"})
    except Exception as exc:
        errors.append(f"agent exchanges unreadable ({type(exc).__name__})")
    if watch is not None:
        try:      # queued in the supervisor's outbox and told by its delivery: listed here, never told twice (P2-3)
            items.extend(dict(i, drained=True) for i in staging_watch(store, timeout_s=watch["timeout_s"]))
        except Exception as exc:
            errors.append(f"staging watch unreadable ({type(exc).__name__})")
    for err in errors:
        items.append({"key": f"watch-error:{err}:{now:%Y%m%d%H}", "kind": "error", "text": f"Check-in: {err}."})
    summary = {"at": now.isoformat(), "prs": prs, "failed_releases": failed_runs, "sessions": sessions,
               "pending_decisions": [d["code"] for d in pending], "errors": errors,
               "running": running, "runners": runners}
    return summary, items


def _daytime(since, now) -> timedelta:
    """How much of the time from ``since`` to ``now`` fell inside the owner's day."""
    zone = ZoneInfo(OWNER_TZ)
    total, day = timedelta(), since.astimezone(zone).date()
    while day <= now.astimezone(zone).date():
        start, end = (datetime.combine(day, time(hour), zone) for hour in (DAY_FROM, DAY_TO))
        total += max(timedelta(), min(end, now) - max(start, since))
        day += timedelta(days=1)
    return total


def _owner_time(at, now) -> str:
    zone = ZoneInfo(OWNER_TZ)
    local = at.astimezone(zone)
    return local.strftime("%H:%M %Z" if local.date() == now.astimezone(zone).date() else "%d %b %H:%M %Z")


def _runner_name(runner_id) -> str:
    return "Your Mac's job runner" if str(runner_id).startswith("mac") else f"The job runner {runner_id}"


def _job_waiting(jobs) -> bool:
    return any(j.get("state") == "queued" and j.get("actor") in JOB_AGENTS
               and (j.get("deadline") is None or j["deadline"] > j["now"]) for j in jobs)


def _actors(runner) -> set:
    capabilities = runner.get("capabilities")
    return set(capabilities.get("cost_enforced_actors") or []) if isinstance(capabilities, dict) else set()


def _covered(runner, reporting) -> bool:
    """Another version 1 runner, heard from just now, does all of this one's work: an old name or a spare is no fault."""
    return any(other is not runner and age < RUNNER_SILENT and isinstance(other.get("capabilities"), dict)
               and other["capabilities"] and _actors(runner) <= _actors(other) for other, age in reporting)


def _last_told(store, prefix):
    """The key of the last silence told for one runner. None where it cannot be read: without the outbox no return is
    said, and the silence itself is still told."""
    try:
        return store.last_notice_key(prefix)
    except Exception:
        return None


def _just_told(store, runner) -> bool:
    """A different silence of this runner began less than RUNNER_REPEAT ago and was told."""
    prefix = f"runner-silent:{runner['runner_id']}:"
    told = _last_told(store, prefix)
    if not told:
        return False
    try:
        before = datetime.fromisoformat(told[len(prefix):])
        return before != runner["seen_at"] and runner["now"] - before < RUNNER_REPEAT
    except (ValueError, TypeError):
        return False


def _silent_runners(store, runners, jobs=()):
    """The runner that does Claude Code's and Codex's jobs on the Mac stopped reporting: told once per silence, and once
    when it is back. A short silence is told when a job is waiting or the Mac's own sync still reports; otherwise only
    after two hours of the owner's day (a Mac asleep overnight is no fault), and always after a whole day. One quiet for
    more than RUNNER_RETIRED is no longer in use. ``runners``' ``seen_at`` is its last contact of any kind."""
    reporting = [(r, r["now"] - r["seen_at"]) for r in runners]
    quiet = [(r, age) for r, age in reporting
             if r.get("should_report") and RUNNER_SILENT <= age < RUNNER_RETIRED and not _covered(r, reporting)]
    out = []
    if quiet:
        sync = (store.contacts() or {}).get("worker")
        awake = sync is not None and sync["now"] - sync["last_at"] <= MAC_AWAKE
        waiting = _job_waiting(jobs)
        for r, age in quiet:
            local = r["now"].astimezone(ZoneInfo(OWNER_TZ))
            long_in_the_day = DAY_FROM <= local.hour < DAY_TO and _daytime(r["seen_at"], r["now"]) >= RUNNER_SILENT_DAYTIME
            if (awake or waiting or long_in_the_day or age >= RUNNER_SILENT_DAY) and (waiting or not _just_told(store, r)):
                out.append({"key": f"runner-silent:{r['runner_id']}:{r['seen_at'].isoformat()}", "kind": "error",
                            "text": f"{_runner_name(r['runner_id'])} has not been heard from since "
                                    f"{_owner_time(r['seen_at'], r['now'])}. New Claude Code and Codex jobs wait, and one "
                                    "left past its time limit is dropped. A job that was running may have been stopped. "
                                    "If the Mac is on, try another Wi-Fi or your phone's hotspot."})
    back = []
    for r, age in reporting:
        if age >= RUNNER_SILENT:
            continue
        prefix = f"runner-silent:{r['runner_id']}:"
        told = _last_told(store, prefix)
        if told:
            back.append({"key": f"runner-back:{r['runner_id']}:{told[len(prefix):]}", "kind": "error",
                         "text": f"{_runner_name(r['runner_id'])} is back ({_owner_time(r['seen_at'], r['now'])}). "
                                 "Jobs still waiting can start."})
    return _queued(store, out, back)


def _queued(store, silent, back) -> list:
    """The notices go to the outbox, which sends their words as they are, once, and again after a failed send. Without
    an outbox a silence is told by the check-in's own message, and no return is said."""
    if not (silent or back):
        return []
    try:
        store.queue_notices(RUNNER_NOTICE_CHANNEL, silent + back)
    except Exception:
        return silent
    return [dict(item, drained=True) for item in silent]


def runner_watch(store) -> list:
    """The runner rule alone, for the supervisor's tick, so a silence is told at 15 minutes and not a check-in later."""
    work = store.delegations()
    return _silent_runners(store, work["runners"], work["jobs"])


def _sync_view_stale(store, bound_s):
    """R4.6-b: the Mac sync's mirror read as a view, its age the worker credential's last contact (pull included).
    None when fresh; else the one item that says no rule fires from it, keyed by that contact."""
    c = (store.contacts() or {}).get("worker")
    if c is not None and (c["now"] - c["last_at"]).total_seconds() <= bound_s:
        return None
    since = None if c is None else c["last_at"].isoformat()
    return {"key": f"view-stale:mac-sync:{since}", "kind": "error",
            "text": "The Mac sync " + ("has never reported" if c is None else f"last reported at {since}")
                    + "; no rule fires from its stop lines or exchanges until it reports again."}


def staging_watch(store, *, timeout_s, hosts=None):
    """R5.6-b over the watch rows (one per watched host, written only by its heartbeat credential): silent once when
    its last heartbeat is older than ``timeout_s`` (90 s in production, N3), back once when it beats again. A host
    with no row has never beaten: the watch is not armed for it. ``hosts`` names the hosts whose credential is still
    configured: a row of any other host is ignored, so removing the credential alone disarms the watch. Staging's own
    account of itself (its view) is quoted with its age, never acted on: production has no say over dev work.

    Each transition and its notice are written together (``store.watch_transition``: the row's silent_since and the
    notice queued in the supervisor's outbox, in one transaction), so neither is ever lost alone; the notice is told by
    the outbox's delivery, marked sent only once a message carrying it went out (Codex part 2 P2-3). -> the notices
    queued now."""
    out = []
    for row in store.watch_rows():
        if hosts is not None and row["host_id"] not in hosts:
            continue
        host, age = row["host_id"], (row["now"] - row["last_at"]).total_seconds()
        view = row["view"] or {}
        if age > timeout_s and row["silent_since"] is None:
            taken = view.get("as_of")
            told = "of unknown age" if type(taken) not in (int, float) else \
                f"{int(row['now'].timestamp() - taken)} s old"                 # a view carries its age (R4.6)
            item = {"key": f"staging-silent:{host}:{row['last_at'].isoformat()}", "kind": "error",
                    "text": f"Staging {host} has been silent for {int(age)} s (last heartbeat "
                            f"{row['last_at']:%H:%M:%S %Z}). Production only watches: nothing in dev is touched. "
                            f"Its last account ({told}): authority answering {view.get('authority_answering')}, "
                            f"sweeper {view.get('sweeper_age_s')} s old, {view.get('lapsed_always_on')} lapsed "
                            f"always-on items."}
            if store.watch_transition(host, "silent", row["last_at"], item):
                out.append(item)
        elif age <= timeout_s and row["silent_since"] is not None:
            since = row["silent_since"]
            item = {"key": f"staging-back:{host}:{since.isoformat()}", "kind": "error",
                    "text": f"Staging {host} is back: heartbeat {int(age)} s ago, after silence since "
                            f"{since:%H:%M:%S %Z}."}
            if store.watch_transition(host, "back", since, item):
                out.append(item)
    return out


WATCH_TITLE = "MC: staging, watched by production"


def outbox_message(channel, rows) -> str:
    """One message for notices the supervisor's outbox holds on one channel (Codex part 2 P2-3), in the words each
    channel used before it had an outbox: the staging watch's grouped notices, or the runtime link's one line."""
    if channel == "runtime_link":
        return (f"MC: the runtime link failed ({', '.join(r['text'] for r in rows)}). Today's approvals and check-ins "
                "go on; the runtime's decisions and notices wait until it works again.")
    if channel == "connection":
        return "\n\n".join(r["text"] for r in rows)        # each already starts "MC:" (connection_telegram)
    return notices_message(rows, WATCH_TITLE)


# ---- #778: an agent connection's failure and recovery, in Master Craftsman's words, from the records only ----------
OWNER_TZ = "America/Chicago"            # the owner's clock (#778 wording, 4 Dec): his notes and Telegrams read local time


def _hm(value) -> str:
    """A record's time in the owner's local time, as HH:MM with its zone (13:22 CST): a datetime, or the managers' ISO
    stamp (2026-12-04T14:02:00Z). A host with no zone database falls back to UTC, named as such."""
    if isinstance(value, str) and len(value) >= 16 and value[10] == "T":
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value[11:16] + " UTC"
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
    if not isinstance(value, datetime):
        return "an unrecorded time"
    try:
        from zoneinfo import ZoneInfo
        local = value.astimezone(ZoneInfo(OWNER_TZ))
    except Exception:  # noqa: BLE001 - no zone database here: UTC, said plainly
        return value.astimezone(timezone.utc).strftime("%H:%M UTC")
    return f"{local:%H:%M} {local.tzname()}"


# What a connection manager's recorded reason means, in plain words (#778 wording, 4 Dec: "LaunchRefused:
# binary_unpinned: reason=no_pin" read as noise). The class before the first ":" is the manager's; a launch refusal's
# code comes from core/mc_delegation_runner/launch.py.
_LAUNCH_WORDS = {
    "no_pin": "the program it launches isn't approved",
    "digest_mismatch": "the program it launches has changed since it was approved (an app update?)",
    "binary_missing": "the program it launches is missing",
    "binary_unreadable": "the program it launches can't be read",
    "signin_missing": "it isn't signed in",
    "key_config_present": "a settings file holds an API key, which isn't allowed",
    "key_config_unreadable": "a settings file can't be read",
}
_CLASS_WORDS = {
    "signed_out": "it is signed out",
    "identity_mismatch": "the session on the Mac isn't the one it expects",
    "transport_closed": "the connection to it closed",
    "recycle_failed": "a fresh session could not be started",
    "turn_failed": "its turns are failing",
}


def plain_reason(reason) -> str:
    """The owner's words for a recorded failure reason. Counts inside the reason are left out: the restart count is
    said once, from the manager's own counter."""
    import re
    text = str(reason or "").strip()
    if not text:
        return "no reason was recorded"
    cls, _, rest = text.partition(":")
    if cls == "restart_failing":
        launch = re.search(r"LaunchRefused:\s*(\w+)(?::\s*reason=(\w+))?", rest)
        if launch:
            code, why = launch.group(1), launch.group(2)
            words = _LAUNCH_WORDS.get(why or "") or _LAUNCH_WORDS.get(code) or "a launch check refused it"
            return f"it wouldn't start: {words}"
        return "it keeps stopping and could not be restarted"
    if cls == "blocked":
        return ("its connection file on the Mac can't be read" if ".json" in rest else
                "a check on the Mac could not finish")
    turns = re.search(r"\((\d+) turns in a row\)", text)
    base = _CLASS_WORDS.get(cls) or _CLASS_WORDS.get(text.split(" ")[0])
    if base:
        return base + (f" ({turns.group(1)} in a row)" if turns and base.startswith("its turns") else "")
    return f"an unrecognised failure (recorded as {cls[:40]})"


def connection_owner_action(agent: str, reason: str) -> str:
    """What only the owner can do about this failure, from its recorded reason; "" when there is nothing only he can
    do (the manager restarts the process and keeps the requests by itself)."""
    who, cls = name(agent), (reason or "").split(":")[0]
    if cls == "signed_out":
        return f"sign in to {who} on the Mac"
    if cls == "identity_mismatch":
        return f"confirm on the Mac which {who} session is the right one (the manager never adopts another by itself)"
    if cls == "blocked" and (".json" in reason):
        return f"repair or archive the {who} connection file the reason names, on the Mac"
    return ""


def _waiting_words(n, *, recovered: bool) -> str:
    if n is None:
        return ("requests kept while it failed now go out, one per turn, none sent twice" if recovered else
                "requests to it are kept and go out when it is back, none sent twice")
    if n == 0:
        return "no request was waiting" if recovered else "no request is waiting for it"
    s = "" if n == 1 else "s"
    return (f"{n} kept request{s} now go{'es' if n == 1 else ''} out, one per turn, none sent twice" if recovered else
            f"{n} request{s} to it {'is' if n == 1 else 'are'} kept and go{'es' if n == 1 else ''} out when it is back, "
            "none sent twice")


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def connection_telegram(row) -> str:
    """Master Craftsman's Telegram for one alert row (agent, status, reason, at, detail): what failed, what was done
    (the note in its chat, the manager's restarts, the kept requests) and what the owner must do, only if only he can.
    Plain words and the owner's local time; the alert id names the record."""
    who, detail = name(row["agent"]), row.get("detail") or {}
    ref = f" (alert {row['alert_id']})" if row.get("alert_id") else ""
    if row["status"] == "recovered":
        return (f"MC: {who} is working again ({_hm(row['at'])}) after failing: {plain_reason(row['reason'])}. "
                f"{_sentence(_waiting_words(detail.get('waiting'), recovered=True))}.{ref}")
    done = ["noted in Master Craftsman's Agent connections chat"]
    if detail.get("restart_attempts"):
        n = detail["restart_attempts"]
        done.append(f"the connection manager has tried {n} restart{'' if n == 1 else 's'}")
    done.append(_waiting_words(detail.get("waiting"), recovered=False))
    action = connection_owner_action(row["agent"], row["reason"])
    return (f"MC: {who} is failing since {_hm(detail.get('since') or row['at'])}: {plain_reason(row['reason'])}. "
            f"Done: {'; '.join(done)}. " + (f"Needed from you: {action}." if action else "Nothing is needed from you now.")
            + ref)


LABEL = {"waiting_on_robert": "Waiting on you", "error": "Error", "blocked": "Blocked", "stalled": "Stalled"}


def notices_message(items, title="MC: the runtime"):
    """The runtime's rule notices (and production's staging watch), told as they are raised, between check-ins (S1-G):
    grouped as the check-in groups them, with no state line."""
    lines = [title]
    for kind in ("waiting_on_robert", "error", "blocked", "stalled"):
        group = [i["text"] for i in items if i["kind"] == kind]
        if group:
            lines.append(f"\n{LABEL[kind]}:")
            lines.extend(f"• {t}" for t in group)
    return "\n".join(lines)


def message(items, summary):
    """The Telegram check-in: what is new, grouped, then one line of state."""
    lines = ["MC check-in"]
    for kind in ("waiting_on_robert", "error", "blocked", "stalled"):
        group = [i["text"] for i in items if i["kind"] == kind]
        if group:
            lines.append(f"\n{LABEL[kind]}:")
            lines.extend(f"• {t}" for t in group)
    if summary.get("running"):
        lines.append("\nRunning:")
        lines.extend(f"• {name(r['agent'])}: {r['brief'][:70]} "
                     + (f"({r['state']}, {r['minutes']} min)" if r["minutes"] is not None else f"({r['state']})")
                     for r in summary["running"])
    tail = [f"{len(summary['prs'])} open PRs", f"{len(summary['pending_decisions'])} decisions waiting"]
    lines.append("\n" + " · ".join(tail))
    return "\n".join(lines)
