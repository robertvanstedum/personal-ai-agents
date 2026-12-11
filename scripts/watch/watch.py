#!/usr/bin/env python3
"""The outside watcher (INIT-2026-0029 block 4). Plain code: no model, no partner, no sign-in.

    watch.py run     [--config F] [--state F] [--send] [--drill]   check, and tell the owner what changed
    watch.py check   [--config F]                                  the same checks, printed as JSON; sends nothing
    watch.py check --report F --source NAME                        site cases only, written to F for the daily brief

It runs on the owner's Mac (launchd, every 15 minutes), outside the production host and its tunnel, and fetches
mini-moi's pages as a signed-out visitor. Each site case is one of

    public    answers 200 and holds the expected words
    private   signed out, never answers with a page: 401, 403, 404, 410 or a redirect to /login
    gone      404 or 410

each record case is a dated JSON file (a local path, or ``s3://``) that must be there by its due time, each release
case fails when the latest release run on a branch failed and nothing newer has deployed, and each disk
case is a volume of this machine that fails below ``fail_below_gb`` free and recovers only above ``recover_above_gb``.

An alert carries case ids, fixed codes and free-space figures only: no address, no page text. One goes out when a case starts failing,
again every 24 hours while it still fails, and once when it recovers. Without ``--send`` the message is printed and
not sent, and the state file is left alone, so a later real run still reports it. A send that fails is retried by
the next run. When the Mac itself has no network, nothing is judged and nothing is changed. On a volume with no
space at all the state cannot be written, so an alert that went out is said again by every run until there is room.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.jobs import alert, status  # noqa: E402

DEFAULT_CONFIG = ROOT / "config" / "watch.json"
DEFAULT_STATE = Path("~/minimoi-staging/data/watch/state.json")
JOB_ID = "outside-watch"
EVERY_S = 900
REMIND_S = 86400
RETRY_S = 20
TIMEOUT_S = 20
READ_BYTES = 2_000_000
REACH = "site-reach"        # this machine gets no answer from the site, while the internet works
BLIND_S = 6 * 3600          # how long GitHub may go unread before that is itself a failure
NOT_DEPLOYED = ("failure", "cancelled", "timed_out", "startup_failure")
TZ = ZoneInfo("America/Chicago")
GONE = (404, 410)
CLOSED = (401, 403, 404, 410)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url: str) -> tuple[int | None, str, bytes]:
    """(status, redirect target, body). Status None: no answer at all. No cookies, no redirects followed."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "minimoi-outside-watch/1",
                                                   "Cache-Control": "no-cache"})
    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:      # noqa: S310 - fixed https hosts from config
            return response.status, "", response.read(READ_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Location", ""), b""
    except Exception:                                                  # noqa: BLE001 - DNS, TLS, timeout, reset
        return None, "", b""


def _to_sign_in(base: str, location: str) -> bool:
    """A redirect to the site's own sign-in page, and nowhere else."""
    target, home = urlsplit(location), urlsplit(base)
    return target.netloc in ("", home.netloc) and target.path == "/login"


def judge_site(case: dict, base: str, status_code: int | None, location: str, body: bytes) -> str:
    """"ok" or a fixed failure code."""
    if status_code is None:
        return "no_answer"
    expect = case["expect"]
    if expect == "public":
        if status_code != 200:
            return f"status_{status_code}"
        return "ok" if case["contains"].encode("utf-8") in body else "wrong_content"
    if expect == "private":
        if status_code in CLOSED or (status_code in (301, 302, 303, 307, 308) and _to_sign_in(base, location)):
            return "ok"
        return "open_signed_out" if 200 <= status_code < 300 else f"status_{status_code}"
    if expect == "gone":
        if status_code in GONE:
            return "ok"
        return "still_served" if 200 <= status_code < 300 else f"status_{status_code}"
    return "bad_case"


def check_site(site: dict, *, get=fetch, sleep=time.sleep) -> dict | None:
    """{case id: "ok" | code}, or None when this machine has no network (nothing can be judged)."""
    base = site["base"].rstrip("/")

    def one(case):
        return judge_site(case, base, *get(base + case["path"]))

    results = {case["id"]: one(case) for case in site.get("cases", [])}
    failing = [case for case in site.get("cases", []) if results[case["id"]] != "ok"]
    if not failing:
        return results
    if all(code == "no_answer" for code in results.values()) and get(site["offline_reference"])[0] is None:
        return None
    sleep(RETRY_S)                                  # one slow answer or a restart in progress is not an alert
    for case in failing:
        results[case["id"]] = one(case)
    return results


def read_record(location: str) -> tuple[str | None, str]:
    """(text, "") or (None, "missing" | "unreadable"). ``location`` is a local path or an ``s3://`` object."""
    if location.startswith("s3://"):
        try:
            done = subprocess.run(["aws", "s3", "cp", location, "-", "--only-show-errors", "--region", "us-east-1"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None, "unreadable"
        if done.returncode == 0:
            return done.stdout, ""
        # Without the right to list the bucket, an object that is not there answers 403 rather than 404.
        return None, "missing" if "(404)" in done.stderr or "(403)" in done.stderr else "unreadable"
    try:
        return Path(os.path.expanduser(location)).read_text("utf-8"), ""
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unreadable"


def check_record(record: dict, now: datetime, *, read=read_record) -> str:
    """"ok", "not_due" or a failure code for the latest record that is due.

    The day owed is today once ``due`` has passed, and yesterday before that, so a record missed while this machine
    slept is still reported in the small hours. ``path`` may hold ``{date}`` (YYYY-MM-DD in the record's zone). The
    document says which day it is for (``date``) and when it was written (``gathered_at`` or ``created_at``). Today's
    record also covers yesterday's: one object overwritten each day holds only the newest.
    """
    zone = ZoneInfo(record.get("tz", "America/Chicago"))
    local = now.astimezone(zone)
    hour, minute = (int(part) for part in record["due"].split(":"))
    owed = local.date() - timedelta(days=0 if (local.hour, local.minute) >= (hour, minute) else 1)
    if "active_from" in record and owed < date.fromisoformat(record["active_from"]):
        return "not_due"
    day = owed.isoformat()
    text, problem = read(record["path"].replace("{date}", day))
    if text is None:
        return problem
    try:
        document = json.loads(text)
    except ValueError:
        return "unreadable"
    if not isinstance(document, dict):
        return "unreadable"
    written = status.parse_time(document.get("gathered_at") or document.get("created_at"))
    stated = document.get("date")
    if stated not in (day, local.date().isoformat()) or written is None \
            or written.astimezone(zone).date().isoformat() != stated:
        return "stale"
    return "ok"


def check_release(release: dict, now: datetime, *, get=fetch) -> str:
    """"ok", "not_due" (a run is unfinished), "unreadable", or the latest run, which failed to deploy.

    Read from GitHub without signing in. The release workflow compares each push with the last one that deployed, so a
    later successful run carries the changes of every run before it, and a run cancelled because a newer one replaced
    it is normal. A cancelled run with nothing newer was not replaced (a job over its time limit ends that way) and
    counts as failed. A run that failed after its deploy job succeeded (the notice, say) is deployed. While a run is
    unfinished nothing is called recovered; one younger than ``wait_minutes`` is also waited for before a failure.
    """
    api = f"https://api.github.com/repos/{release['repo']}/actions"

    def read(url):
        code, _, body = get(url)
        if code != 200:
            raise ValueError(code)
        return json.loads(body)

    unfinished = waiting = False
    try:
        listed = read(f"{api}/workflows/{release['workflow']}/runs?branch={release['branch']}&per_page=20")
        runs = [r for r in listed["workflow_runs"] if r["event"] in ("push", "workflow_dispatch")]   # newest first
        for position, item in enumerate(runs):
            if item["status"] != "completed":
                started = status.parse_time(item.get("run_started_at") or item["created_at"])   # a re-run starts anew
                unfinished = True
                waiting = waiting or now - started <= timedelta(minutes=release["wait_minutes"])
                continue
            result = item["conclusion"]
            if result != "success":
                if result not in NOT_DEPLOYED or (result == "cancelled" and position):
                    continue
                jobs = read(f"{api}/runs/{item['id']}/jobs?per_page=50")["jobs"]
                if not any(j["name"] in ("deploy", "deploy-docs") and j["conclusion"] == "success" for j in jobs):
                    return "not_due" if waiting else f"{item['head_sha'][:8]} {result}, not deployed"
            break
    except (ValueError, KeyError, TypeError):
        return "unreadable"
    return "not_due" if unfinished else "ok"


def check_disk(disk: dict, *, failing: bool, usage=shutil.disk_usage) -> tuple[str, str]:
    """("ok" or what is wrong, the free-space figure). GB as ``df -h`` counts them (1024 cubed), cut to one decimal.

    ``failing`` is whether the last run left this case failing: it then needs more than ``recover_above_gb``, so a
    volume hovering at the limit is not told over and over.
    """
    try:
        free = usage(disk["path"]).free / 1024 ** 3
    except OSError:
        return "unreadable", ""
    figure = f"{int(free * 10) / 10:.1f} GB free"
    if failing:
        return ("ok" if free > disk["recover_above_gb"] else f"{figure}, needs over {disk['recover_above_gb']}"), figure
    return ("ok" if free >= disk["fail_below_gb"] else f"{figure}, below {disk['fail_below_gb']}"), figure


def run_checks(config: dict, now: datetime, *, failing=frozenset(), notes: dict | None = None, get=fetch,
               sleep=time.sleep, usage=shutil.disk_usage) -> tuple[dict, bool]:
    """({case id: "ok" | "not_due" | code}, offline). ``notes`` is filled with the figure each disk case measured."""
    results: dict[str, str] = {}
    for disk in config.get("disks", []):        # first, so a long message never cuts it off
        results[disk["id"]], figure = check_disk(disk, failing=disk["id"] in failing, usage=usage)
        if notes is not None and figure:
            notes[disk["id"]] = figure
    site = check_site(config["site"], get=get, sleep=sleep) if config.get("site") else {}
    offline = site is None
    if not offline:
        for release in config.get("releases", []):  # before the site's many cases, for the same reason as the disk
            results[release["id"]] = check_release(release, now, get=get)
        if site and all(code == "no_answer" for code in site.values()):
            # 11 Dec: a Wi-Fi reset connections to the site alone. One fact, not every page; the pages are not judged.
            results[REACH] = "unreachable"
            if notes is not None:
                notes[REACH] = urllib.parse.urlsplit(config["site"]["base"]).netloc
        else:
            results.update(site)
            if REACH in failing:
                results[REACH] = "ok"
                if notes is not None:
                    notes[REACH] = urllib.parse.urlsplit(config["site"]["base"]).netloc
    for record in config.get("records", []):
        if offline and record["path"].startswith("s3://"):
            continue                            # not judged: without a network it cannot be read, which says nothing
        results[record["id"]] = check_record(record, now)
    return results, offline


def plan(state: dict, results: dict, now: datetime) -> tuple[dict, list[str], list[str]]:
    """(new state, ids to report as failing, ids to report as recovered). Cases not judged keep their state."""
    new = {case: dict(entry) for case, entry in state.items()}
    failing, recovered = [], []
    for case, code in results.items():
        entry = new.get(case)
        if code == "not_due":
            continue
        if code == "ok":
            if entry:
                recovered.append(case)
                del new[case]
            continue
        if entry is None:
            new[case] = {"code": code, "since": status.iso(now), "told": None}
            failing.append(case)
        else:
            entry["code"] = code            # a failure that changes shape is the same failure, not a new alert
            told = status.parse_time(entry.get("told"))
            if told is None or now - told >= timedelta(seconds=REMIND_S):
                failing.append(case)
    return new, failing, recovered


def words(state: dict, failing: list[str], recovered: list[str], now: datetime, *, drill: bool = False,
          notes: dict | None = None) -> str:
    """The message. Ids, codes and figures only, within the Telegram sender's 400 characters."""
    lines = []
    if drill:
        lines.append("DRILL: a failure made on purpose.")
    stamp = now.astimezone(TZ).strftime("%H:%M %Z")
    notes = notes or {}
    if REACH in failing:
        lines.append(f"{stamp}: this Mac cannot reach {notes.get(REACH, 'the site')} (the internet works), so job runners "
                     "on it cannot pick up work. The site may be down, or this network may block it.")
        failing = [case for case in failing if case != REACH]
    if REACH in recovered:
        lines.append(f"{stamp}: this Mac can reach {notes.get(REACH, 'the site')} again.")
        recovered = [case for case in recovered if case != REACH]
    noted = [f"{case} ({notes[case]})" for case in recovered if case in notes]
    # A recovery with a figure keeps its place, however long the list of failures above it.
    reserve = 80 + len(", ".join(noted)) if noted else 60
    if failing:
        lines.append(f"mini-moi watcher on your Mac, {stamp}: {len(failing)} check(s) FAILED")
        shown = 0
        for case in failing:
            line = f"{case}: {state[case]['code']}"
            if len("\n".join(lines + [line])) > alert.MAX_CHARS - reserve:
                break
            lines.append(line)
            shown += 1
        if shown < len(failing):
            lines.append(f"and {len(failing) - shown} more")
    if recovered:
        head = f"mini-moi watcher, {stamp}: OK again: "
        line = head + ", ".join(f"{case} ({notes[case]})" if case in notes else case for case in recovered)
        if len(line) > alert.MAX_CHARS - len("\n".join(lines)) - 1:
            others = len(recovered) - len(noted)
            line = head + ", ".join(noted + ([f"{others} check(s)"] if others else []))
        lines.append(line)
    return "\n".join(lines)


def load_state(path: Path) -> dict:
    try:
        document = json.loads(path.read_text("utf-8"))
        return document if isinstance(document, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", "utf-8")
    os.replace(temp, path)


def forgive_short_blindness(config: dict, results: dict, state_path: Path, now: datetime, *, keep: bool) -> None:
    """GitHub refusing or timing out once is left unjudged; unread for ``BLIND_S`` it is reported as unreadable."""
    for release in config.get("releases", []):
        case = release["id"]
        if case not in results:
            continue
        seen = state_path.with_name(f"{state_path.stem}-{case}.seen")
        if results[case] != "unreadable":
            if keep:
                try:
                    save_state(seen, {"read_at": status.iso(now)})
                except OSError:     # a full disk must not stop the message that says so
                    pass
            continue
        last = status.parse_time(load_state(seen).get("read_at"))
        if last and now - last < timedelta(seconds=BLIND_S):
            results[case] = "not_due"


def run(config: dict, state_path: Path, *, send: bool, drill: bool = False, now: datetime | None = None,
        get=fetch, sleep=time.sleep, usage=shutil.disk_usage, sender=alert.send, out=print) -> dict:
    """One pass. Returns {"results", "offline", "message", "sent"}; ``sent`` is sent | not_sent | not_needed."""
    now = now or datetime.now(timezone.utc)
    state = load_state(state_path)
    notes: dict[str, str] = {}
    results, offline = run_checks(config, now, failing=frozenset(state), notes=notes, get=get, sleep=sleep, usage=usage)
    forgive_short_blindness(config, results, state_path, now, keep=send)
    new, failing, recovered = plan(state, results, now)
    message = words(new, failing, recovered, now, drill=drill, notes=notes) if failing or recovered else ""
    sent = "not_needed"
    if message and send:
        sent = sender(message)
        if sent == alert.SENT:
            for case in failing:
                new[case]["told"] = status.iso(now)
            save_state(state_path, new)
        else:
            # Kept as untold, so it is said again, and a failure that clears before a send works is still reported.
            save_state(state_path, {**new, **{case: state[case] for case in recovered}})
    elif message:
        out(message)
        sent = alert.NOT_SENT
    elif send:
        save_state(state_path, new)
    return {"results": results, "offline": offline, "message": message, "sent": sent}


def site_report(config: dict, now: datetime, source: str, *, get=fetch, sleep=time.sleep) -> dict:
    """The public-site reading the daily brief takes in (``minimoi.watch.public_site.v1``)."""
    site = config["site"]
    results = check_site(site, get=get, sleep=sleep)
    if results is None:
        failed, total = [{"check": "network", "url": "", "detail": "no_network"}], 0
    else:
        base, total = site["base"].rstrip("/"), len(results)
        failed = [{"check": case["id"], "url": base + case["path"], "detail": results[case["id"]]}
                  for case in site["cases"] if results[case["id"]] != "ok"]
    return {"schema": "minimoi.watch.public_site.v1", "checked_at": status.iso(now), "source": source,
            "ok": not failed, "checks_total": total, "failed": failed}


def write_status(outcome: dict, started: datetime) -> None:
    """The job's own status file, so the jobs watchdog notices when the watcher stops running."""
    bad = sum(1 for code in outcome["results"].values() if code not in ("ok", "not_due"))
    if outcome["offline"]:
        state, summary = "warn", "this machine is offline; site not judged"
    elif bad and outcome["sent"] == alert.NOT_SENT:
        state, summary = "failed", f"{bad} check(s) failing; alert not sent"
    else:
        state, summary = ("warn" if bad else "ok"), f"{bad} check(s) failing of {len(outcome['results'])}"
    root = Path(os.path.expanduser(os.environ.get("MINIMOI_JOBS_ROOT") or "~/minimoi-staging/data/jobs"))
    previous = status.read_status(root, f"{JOB_ID}.json", JOB_ID)
    now = datetime.now(timezone.utc)
    completed = state in status.COMPLETED
    status.write_status(root, f"{JOB_ID}.json", status.build(
        job_id=JOB_ID, host="mac", run_id=started.strftime("%Y%m%dT%H%M%SZ"), state=state,
        started_at=started, finished_at=now, exit_code=0 if completed else 1, summary=summary,
        next_due_by=now + timedelta(seconds=EVERY_S),
        # An offline run judged nothing: it must not count as a success, or a watcher that can never connect looks well.
        last_success_at=now if completed and not outcome["offline"]
        else status.parse_time((previous or {}).get("last_success_at")),
        alert=outcome["sent"]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("run", "check"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--send", action="store_true", help="send the alert; without it the message is printed")
    parser.add_argument("--drill", action="store_true", help="mark the message as a failure made on purpose")
    parser.add_argument("--status", action="store_true", help="write the job status file")
    parser.add_argument("--report", type=Path, help="with check: write the public-site reading to this file")
    parser.add_argument("--source", default="unnamed", help="with --report: where the check ran from")
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text("utf-8"))
    started = datetime.now(timezone.utc)
    if args.command == "check" and args.report:
        report = site_report(config, started, args.source)
        save_state(args.report, report)
        return 0 if report["ok"] else 1
    if args.command == "check":
        results, offline = run_checks(config, started)
        print(json.dumps({"schema_version": 1, "checked_at": status.iso(started), "offline": offline,
                          "results": results}, indent=1))
        return 1 if offline or any(code not in ("ok", "not_due") for code in results.values()) else 0
    outcome = run(config, args.state.expanduser(), send=args.send, drill=args.drill, now=started)
    if args.status:
        write_status(outcome, started)
    bad = {case: code for case, code in outcome["results"].items() if code not in ("ok", "not_due")}
    print(f"{status.iso(started)} checked={len(outcome['results'])} failing={len(bad)} "
          f"offline={outcome['offline']} alert={outcome['sent']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
