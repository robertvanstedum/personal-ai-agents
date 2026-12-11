#!/usr/bin/env python3
"""Gather the morning record on AWS staging (INIT-2026-0029 block 7). Plain code: no model, no partner, nothing sent.

    gather.py [--print]        write <mc-observations volume>/morning/YYYY-MM-DD.json and the job's status file, and
                               put the arrival marker where the outside watcher looks (block 4)

Run daily by minimoi-morning-record.timer (scripts/morning/install_staging.sh). Each part is read on its own: one that
fails is written as missing, with a fixed phrase for why, and the others are still gathered. It reads:

  public_site  block 4's own checks (scripts/watch/watch.py, config/watch.json): signed out, from this host, which is
               outside the production host and its tunnel
  system       docker, the disk and /proc/meminfo on this host
  readings     the jobs watchdog's reports (health-<host>.json) and the helper seats' containers
  in_flight    block 3's readings, taken inside the portal (scripts/morning/in_flight.py)
  status_page  STATUS_APPRENTICE.md from this host's copy of the planning repository

Python 3.9, standard library only (the host's own python3).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for entry in (str(ROOT), str(ROOT / "scripts" / "watch")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from core.jobs import status  # noqa: E402
from core.morning import record as R  # noqa: E402

JOB_ID = "morning-record"
HOST = "staging"
STAGING = Path(os.environ.get("MINIMOI_STAGING_ROOT") or "/opt/minimoi-staging")
STATUS_PAGE = "initiatives/INIT-2026-0029-road-to-master/STATUS_APPRENTICE.md"
REPORT_STALE_S = 3 * 3600
MIRROR_STALE_S = 2 * 3600
PAGE_STALE_DAYS = 2
DISK_LOW = 0.10
# Summaries the daily health job writes beside the hosts' reports (scripts/jobs/daily_health.py); not a host's report.
NOT_HOST_REPORTS = ("health-daily.json", "health-daily-state.json")
SEVERITY = ("RED", "YELLOW", "UNKNOWN")
BAD_SHOWN = 8
SITE_BUDGET_S = 180          # a hanging site must not cost the whole record (the unit is killed at 600 s)
# Block 4's watcher reads this to know today's record arrived (config/watch.json "records"). The date and the time
# only: nothing the record says leaves this host.
MARKER = "s3://minimoi-backups/vault/health/dev/morning-record.json"
# Containers this host can't do without: absent counts as down.
CORE = ("minimoi-portal", "minimoi-mc-agent", "minimoi-mc-relay", "minimoi-mc-tools-door", "minimoi-model-gateway",
        "minimoi-supervisor", "minimoi-cos-scheduler", "minimoi-cos-agent-a", "postgres-ai-agents")
HELPERS = ("minimoi-helper-apprentice", "minimoi-helper-ea")


def run(args, timeout=60, stdin=None) -> str:
    done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=stdin)
    if done.returncode:
        raise RuntimeError(f"{args[0]} exited {done.returncode}")
    return done.stdout


def containers(docker=run) -> dict:
    out = {}
    for line in docker(["docker", "ps", "-a", "--format", "{{.Names}}|{{.State}}|{{.Status}}"]).splitlines():
        name, state, words = (line.split("|", 2) + ["", ""])[:3]
        if name:
            out[name] = (state, words)
    return out


def _up(entry) -> bool:
    return bool(entry) and entry[0] == "running" and "unhealthy" not in entry[1]


def _listed(head: str, items: list) -> str:
    """``head`` and as many items as one record line holds; what does not fit is counted, never dropped unsaid."""
    shown = []
    for item in items:
        if len(head + ", ".join(shown + [item]) + f", and {len(items)} more") > R.LINE_MAX:
            break
        shown.append(item)
    left = len(items) - len(shown)
    return head + ", ".join(shown) + (f", and {left} more" if left else "")


def system_part(now, *, docker=run, disk=shutil.disk_usage, meminfo="/proc/meminfo") -> dict:
    found = containers(docker)
    down_core = [name for name in CORE if not _up(found.get(name))]
    down_other = sorted(name for name, entry in found.items() if not _up(entry) and name not in CORE)
    lines = [f"{sum(1 for e in found.values() if e[0] == 'running')} of {len(found)} containers running"]
    needs = []
    for name in down_core:
        lines.append(f"CORE container not healthy: {name} ({found.get(name, ('', 'absent'))[1]})")
    if down_core:
        needs.append(f"Staging: core container(s) down or unhealthy: {', '.join(down_core)}")
    if down_other:
        lines.append(_listed(f"Also not running or unhealthy (not core), {len(down_other)}: ",
                             [f"{n} ({found[n][1]})" for n in down_other]))
    # A container someone stopped is not a thing to do; one that is failing is.
    faulty = [n for n in down_other if found[n][0] in ("restarting", "dead") or "unhealthy" in found[n][1]]
    if faulty:
        needs.append(_listed(f"Staging: {len(faulty)} other container(s) unhealthy or restarting: ", faulty))
    usage = disk(str(STAGING))
    free = usage.free / usage.total
    lines.append(f"Disk: {usage.free / 1e9:.1f} GB free of {usage.total / 1e9:.0f} GB ({free:.0%} free)")
    if free < DISK_LOW:
        needs.append(f"Staging disk is nearly full: {free:.0%} free")
    why = ""
    try:
        values = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+) kB", Path(meminfo).read_text(), re.M))
        lines.append(f"Memory: {int(values['MemAvailable']) / 1e6:.1f} GB available of "
                     f"{int(values['MemTotal']) / 1e6:.1f} GB")
    except (OSError, KeyError, ValueError):
        lines.append("Memory: could not be read")
        why = "memory could not be read"
    return R.part("partial" if why else "ok", "docker, disk and /proc on the staging host", as_of=now, why=why,
                  lines=lines, needs_owner=needs)


def readings_part(now, health_dir, *, docker=run) -> dict:
    reports, damaged = {}, []
    for path in sorted(Path(health_dir).glob("health-*.json")):
        if path.name in NOT_HOST_REPORTS:
            continue
        try:
            doc = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("items"), list) and doc.get("host"):
            reports[str(doc["host"])] = doc
            if not all(isinstance(i, dict) for i in doc["items"]):
                damaged.append(path.name)
        else:
            damaged.append(path.name)
    unread = f"damaged or unreadable watchdog report: {', '.join(damaged)}" if damaged else ""
    if not reports:
        return R.part("missing", "jobs watchdog reports",
                      why=unread or "no watchdog report is readable on this host")
    lines, needs, bad, stale_hosts, oldest = [], [], [], [], None
    ran, backups = [], []
    since = now - timedelta(hours=24)
    for host, doc in sorted(reports.items()):
        checked = R.parse_time(doc.get("checked_at"))
        if checked is None or (now - checked).total_seconds() > REPORT_STALE_S:
            stale_hosts.append(host)
        if checked and (oldest is None or checked < oldest):
            oldest = checked
        items = [i for i in doc["items"] if isinstance(i, dict)]
        counts = {}
        for item in items:
            light = str(item.get("light"))
            counts[light] = counts.get(light, 0) + 1
            ident, success = str(item.get("id")), R.parse_time(item.get("last_success_at"))
            if light in ("red", "yellow", "unknown"):
                bad.append(f"{light.upper()} {ident} ({host}): {item.get('code')}"
                           + (f" since {item['off_since']}" if item.get("off_since") else ""))
            if light == "red":
                needs.append(f"Job {ident} on {host} is red: {item.get('code')}")
            if success and success >= since:
                ran.append(ident)
            if "backup" in ident:
                backups.append(f"{ident} ({host}): last success {R.local(success) if success else 'not recorded'}, "
                               f"{light}")
        lines.append(f"Jobs on {host}: " + ", ".join(f"{n} {light}" for light, n in sorted(counts.items())))
    if unread:
        lines.insert(0, f"NOT READ: {unread}; the jobs in it are unknown")
    bad.sort(key=lambda line: SEVERITY.index(line.split(" ", 1)[0]))       # stable: each light keeps its order
    lines += bad[:BAD_SHOWN]
    if len(bad) > BAD_SHOWN:
        rest = [line.split(" ", 1)[0] for line in bad[BAD_SHOWN:]]
        lines.append(f"{len(rest)} more not green, not listed here: "
                     + ", ".join(f"{rest.count(light)} {light.lower()}" for light in SEVERITY if light in rest))
    lines += [f"Backup: {b}" for b in backups] or ["Backup: no backup job is in these reports"]
    done = sorted(set(ran))
    lines.append(_listed(f"Completed in the last 24 h, {len(done)}: ", done) if done
                 else "Completed in the last 24 h: none recorded")
    unchecked = ""
    try:
        found = containers(docker)
        lines.append("Helper seats: " + ", ".join(
            f"{n.replace('minimoi-helper-', '')} {'up' if _up(found.get(n)) else 'NOT up'}" for n in HELPERS)
            + " (containers only; the seats took no reading of their own)")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        lines.append("Helper seats: could not be checked")
        unchecked = "the helper seats could not be checked"
    lines.append("Only this host's jobs are reported here; production's and the Mac's jobs are not read.")
    why = [f"watchdog report older than 3 h for {', '.join(stale_hosts)}"] if stale_hosts else []
    return R.part("stale" if stale_hosts else "partial" if damaged or unchecked else "ok",
                  "jobs watchdog reports on the staging host", as_of=oldest,
                  why="; ".join(why + [words for words in (unread, unchecked) if words]),
                  lines=lines, needs_owner=needs)


def public_site_part(now, config_path, *, check=None, fetch=None, clock=time.monotonic) -> dict:
    import watch  # block 4's checks, reused as they are
    config = json.loads(Path(config_path).read_text("utf-8"))
    site = config["site"]
    deadline, cut, made = clock() + SITE_BUDGET_S, set(), {}

    def get(url):
        # Past the limit nothing more is fetched; the machine's own network test is always made, so a slow site is
        # never mistaken for "this host is offline".
        if url != site.get("offline_reference") and clock() >= deadline:
            cut.add(url)
            return made.get(url, (None, "", b""))  # a retry past the limit keeps the answer already got
        made[url] = (fetch or watch.fetch)(url)
        return made[url]
    results = check(site) if check else watch.check_site(site, get=get)
    source = f"signed-out fetch of {site['base']} from the staging host (block 4's checks)"
    if results is None:
        return R.part("missing", source, why="this host had no network, so the site was not judged")
    base = site["base"].rstrip("/")
    unchecked = {c["id"] for c in site.get("cases", []) if base + c["path"] in cut - set(made)}
    bad = {case: code for case, code in results.items() if code != "ok" and case not in unchecked}
    lines = [f"{len(results) - len(unchecked)} checks made, {len(bad)} failing"]
    groups = {}
    for case, code in sorted(bad.items()):
        groups.setdefault(("preview page" if case.startswith("preview-") else case, code), []).append(case)
    for (name, code), cases in groups.items():
        label = f"{len(cases)} preview pages" if name == "preview page" else name
        lines.append(f"FAILING {label}: {code}")
    needs = []
    if bad:
        needs.append(f"Public site: {len(bad)} signed-out check(s) failing on the live site: "
                     + "; ".join(line.replace("FAILING ", "") for line in lines[1:4])
                     + (f"; and {len(groups) - 3} more kinds" if len(groups) > 3 else ""))
    if unchecked:
        lines.insert(1, f"{len(unchecked)} checks NOT made: the site was too slow and the time limit ran out")
    return R.part("partial" if unchecked else "ok", source, as_of=now,
                  why="the site was too slow for every check to be made" if unchecked else "",
                  lines=lines, needs_owner=needs)


def in_flight_part(now, *, runner=run) -> dict:
    """Block 3's readings, taken inside the portal: {"read_at", "source", "lines", "needs_owner", "complete"}."""
    source = "block 3's readings, taken in the staging portal"
    script = (Path(__file__).with_name("in_flight.py")).read_text("utf-8")
    try:
        out = runner(["docker", "exec", "-i", "minimoi-portal", "python", "-"], timeout=90, stdin=script)
        doc = json.loads(out.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, RuntimeError, subprocess.SubprocessError):
        return R.part("missing", source, why="the portal could not give block 3's reading (is it deployed here?)")
    as_of = R.parse_time(doc.get("read_at"))
    if as_of is None or not isinstance(doc.get("lines"), list):
        return R.part("missing", source, why="the portal gave no reading")
    whole = bool(doc.get("complete"))
    return R.part("ok" if whole else "partial", doc.get("source") or source, as_of=as_of,
                  why="" if whole else str(doc.get("why") or "some of it could not be read"), lines=doc["lines"],
                  needs_owner=doc.get("needs_owner") or [], urgent=doc.get("urgent") or [],
                  own_words=doc.get("own_words") is True)          # an older portal script declares nothing


def _cells(line: str) -> list:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def status_page_part(now, tree) -> dict:
    source = "STATUS_APPRENTICE.md in this host's copy of the planning repository"
    page = Path(tree) / STATUS_PAGE
    try:
        text = page.read_text("utf-8")
    except OSError:
        return R.part("missing", source, why="the status page is not in the planning copy")
    why, as_of = [], None
    try:
        mirror = (Path(tree) / "PLANNING_STATUS.txt").read_text("utf-8")
        fields = dict(re.findall(r"(\w+)=(\S+)", mirror))
        fetched = R.parse_time(fields.get("fetched"))
        if fields.get("status") != "ok" or fetched is None or (now - fetched).total_seconds() > MIRROR_STALE_S:
            why.append("the planning copy is not refreshing")
        as_of = fetched
    except OSError:
        why.append("the planning copy's own status is unreadable")
    lines, needs, rows = [], [], False
    updated = re.search(r"Updated (\d{1,2} [A-Za-z]+ \d{4})", text)
    edited = None
    for form in ("%d %b %Y", "%d %B %Y"):
        try:
            edited = datetime.strptime(updated.group(1), form).date() if updated and not edited else edited
        except ValueError:
            pass
    if edited is None:
        why.append("the page's own date can't be read")
    else:
        lines.append(f"Page last updated {updated.group(1)}")
        if (now.astimezone(R.ZONE).date() - edited).days > PAGE_STALE_DAYS:
            why.append(f"the page was last updated {updated.group(1)}")
    for line in text.splitlines():
        cells = _cells(line)
        if len(cells) >= 6 and cells[0].isdigit():
            rows = True
            block, name, _ticket, done, staging, waits = cells[:6]
            lines.append(f"Block {block} {R.clean(name, 40)}: done: {R.clean(done, 90)}; on staging: "
                         f"{R.clean(staging, 40)}; waits on owner: {R.clean(waits, 80)}")
            if waits and not re.match(r"(nothing|n/a|none)\b", waits, re.I):
                needs.append(f"Apprentice block {block} ({R.clean(name, 40)}) waits on you: {R.clean(waits, 140)}")
        elif len(cells) >= 6 and cells[0] == "8":
            rows = True
    if not rows:
        return R.part("missing", source, why="the status table could not be read")
    return R.part("stale" if why else "ok", source, as_of=as_of, why="; ".join(why), lines=lines, needs_owner=needs)


def observations_dir(docker=run) -> Path:
    named = os.environ.get("MINIMOI_MORNING_OBSERVATIONS")
    if named:
        return Path(named)
    source = docker(["docker", "inspect", "-f", '{{range .Mounts}}{{if eq .Destination "/app/runtime/mc-observations"}}'
                     "{{.Source}}{{end}}{{end}}", "minimoi-portal"]).strip()
    if not source:
        raise RuntimeError("the portal has no mc-observations volume")
    return Path(source)


def gather(now, observations: Path) -> dict:
    readers = {
        "public_site": lambda: public_site_part(now, ROOT / "config" / "watch.json"),
        "system": lambda: system_part(now),
        "readings": lambda: readings_part(now, observations / "health"),
        "in_flight": lambda: in_flight_part(now),
        "status_page": lambda: status_page_part(now, STAGING / "planning" / "tree"),
    }
    parts = {}
    for key, reader in readers.items():
        try:
            parts[key] = reader()
            if key != "in_flight":                       # this host's own checks, reports and status page
                parts[key]["own_words"] = True
        except Exception as exc:                          # noqa: BLE001 - one part never stops the others
            parts[key] = R.part("missing", "the gatherer", why=f"reading it failed ({type(exc).__name__})")
    return R.build(parts, now, HOST)


def put_marker(doc: dict, destination: str = MARKER, *, runner=run) -> bool:
    body = json.dumps({"schema": "minimoi.morning.marker.v1", "date": doc["date"], "gathered_at": doc["gathered_at"]})
    try:
        runner(["aws", "s3", "cp", "-", destination, "--sse", "AES256", "--region", "us-east-1", "--only-show-errors"],
               timeout=60, stdin=body)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return True


def write_status(root: Path, doc: dict, started: datetime, *, marked: bool = True) -> None:
    now = datetime.now(timezone.utc)
    states = {key.replace("_", "-"): part["state"] for key, part in doc["parts"].items()}
    state = "ok" if marked and all(s == "ok" for s in states.values()) else "warn"
    read = sum(1 for s in states.values() if s == "ok")
    status.write_status(root, f"{JOB_ID}.json", status.build(
        job_id=JOB_ID, host="dev", run_id=started.strftime("%Y%m%dT%H%M%SZ"), state=state, started_at=started,
        finished_at=now, exit_code=0, summary=f"{read} of {len(states)} parts read",
        results={**states, "marker": "ok" if marked else "failed"},
        next_due_by=now + timedelta(hours=25), last_success_at=now, alert="not_needed"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--print", action="store_true", help="also print the text a status question would be given")
    args = parser.parse_args(argv)
    started = datetime.now(timezone.utc)
    observations = observations_dir()
    doc = gather(started, observations)
    path = R.write(observations / "morning", doc)
    marked = put_marker(doc)
    write_status(STAGING / "data" / "jobs", doc, started, marked=marked)
    print(f"{R.iso(started)} wrote {path.name}: " + " ".join(f"{k}={v['state']}" for k, v in doc["parts"].items())
          + f" marker={'ok' if marked else 'failed'}")
    if args.print:
        print(R.words(observations / "morning"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
