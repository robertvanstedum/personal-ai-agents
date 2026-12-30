"""Health of every job on a host, in one small report MC and Robert can read (FF-19, #537).

Robert, 12 Nov 2026: "If something is failing for a day or two, I expect MC to know. If I ask how are things, it needs to
tell me." The watchdog on each host calls ``host_report``; the daily check calls ``daily_items`` over every host's
report. All of it is deterministic: the judging is ``core.jobs.judge``; this module adds the evidence kinds that are not
a status file, a severity, and how long a job has been off.

    observe(job, roots, now)            -> (status document or None, verdict)
    host_report(registry, host, roots, now, previous=None) -> report dict  (health-<host>.json)
    severity(item)                      -> "fine" | "watch" | "needs action"
    daily_items(reports, now)           -> every non-green item across hosts, worst first
    words(items, ...)                   -> short plain text, problems first, with durations

Severity:
    needs action  red: failed, missed, stuck, never ran, no completed run on record; any yellow job off for more than
                  24 h (YELLOW_ESCALATE_S); a host silent for more than 72 h
    watch         yellow late or warn for up to 24 h; a clock skew; a host whose watchdog report is stale or missing
    fine          not due yet, a first run in progress

Never any content: a report holds job ids, names from the registry, fixed codes and times only. Staging's also carries
its delivery record (``staging_delivery``): release, branch, commits and container ids.

Across hosts (FF-19 follow-up): every host's watchdog pushes its report to ``<dest>/health/<host>/health-<host>.json`` in
the Vault bucket (``push``), and production pulls the other hosts' reports into MC's folder hourly (``pull``). Each report
carries its own ``checked_at``, so a host that stops reporting reads "no new watchdog report, for N h", never silence.
"""
from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from pathlib import Path

from core.jobs import judge, status

REPORT_VERSION = 1
NEEDS_ACTION, WATCH, FINE = "needs action", "watch", "fine"
SEVERITY_ORDER = {NEEDS_ACTION: 0, WATCH: 1, FINE: 2}
RED_CODES = ("failed", "missed", "stuck", "never_ran", "no_success", "not_registered")
REPO_CODES = ("repo_skipped", "repo_behind", "repo_unreadable")      # MC's repository copy (#585)
WATCH_CODES = ("late", "failing", "warn", "skew", "report_stale", "report_missing", "report_unreadable",
               "optional_failed") + REPO_CODES
REPO_COPY_MAX = 1024                # the deploy writes one short line
TAIL_BYTES = 4096
TAIL_LINES = 5
REPORT_STALE_S = 3 * 3600           # a host's watchdog report older than this is itself a problem (hourly watchdogs)
STALE_AFTER_S = {"mac": 36 * 3600}  # the Mac's watchdog runs daily at 09:00 Chicago, and only while the Mac is awake
SILENT_ACTION_S = 72 * 3600         # no report for this long: needs action (a host or its watchdog is down)
YELLOW_ESCALATE_S = 24 * 3600       # a yellow job off for longer than this needs action: no yellow sits unseen (WS3 C0.1)
REPORT_CODES = ("report_stale", "report_missing", "report_unreadable")
HOW = {"failed": "last run failed", "missed": "no completed run in time", "stuck": "stuck, still running",
       "never_ran": "never ran", "no_success": "no completed run on record", "late": "late",
       "failing": "last run failed, tried again within minutes",
       "warn": "last run finished with warnings", "skew": "status time is in the future (clock skew)",
       "not_due": "not due yet", "first_run": "first run in progress", "not_tracked": "not watched yet",
       "report_stale": "no new watchdog report", "report_missing": "no watchdog report has arrived",
       "report_unreadable": "watchdog report unreadable", "ok": "ok",
       "not_registered": "expected, but not in the jobs registry, so nothing runs or watches it",
       "optional_failed": "an optional extra failed (not the main copy); fix when convenient",
       "repo_skipped": "the deploy could not refresh MC's repository copy, so MC reads older code",
       "repo_behind": "MC's repository copy is not at the commit the deploy wanted",
       "repo_unreadable": "the deploy's record of MC's repository copy is unreadable"}


def report_name(host: str) -> str:
    return f"health-{host}.json"


def root_for(job, roots: dict) -> Path | None:
    """The folder that holds ``job``'s status file on this host, or None when the host has not mapped its root."""
    value = roots.get(job.status_root)
    return Path(value) if value else None


def _tail_has(path: Path, marker: str) -> bool:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read().decode("utf-8", "replace")
    lines = [line for line in tail.splitlines() if line.strip()][-TAIL_LINES:]
    return any(marker in line for line in lines)


def observe(job, roots: dict, now: datetime):
    """``(doc, verdict)``. ``doc`` is the job's status document (or one built from a file's write time), or None.

    An optional job's red becomes yellow ``optional_failed``: visible, never paged (registry ``optional``)."""
    doc, verdict = _observe(job, roots, now)
    if getattr(job, "optional", False) and verdict.state == "red":
        verdict = judge.Verdict("yellow", "optional_failed", verdict.key)
    return doc, verdict


def _observe(job, roots: dict, now: datetime):
    kind = job.evidence.get("kind", "status_file")
    if kind == "none":
        return None, judge.Verdict("unknown", "not_tracked", "none")
    if kind == "unregistered":                          # config/services.json requires it; the registry lacks it
        return None, judge.Verdict("red", "not_registered", "registry")
    if kind == "mtime":
        path = Path(job.evidence["path"])
        try:
            written = datetime.fromtimestamp(path.stat().st_mtime, now.tzinfo)
            failed = bool(job.evidence.get("fail_marker")) and _tail_has(path, job.evidence["fail_marker"])
        except OSError:
            return None, judge.judge(job, None, now)
        moment = status.iso(written)
        doc = {"run_id": "mtime", "state": "failed" if failed else "ok", "started_at": moment, "finished_at": moment,
               "last_success_at": None if failed else moment}
        return doc, judge.judge(job, doc, now)
    if kind == "repo_copy":
        return repo_copy(Path(job.evidence["path"]))
    root = root_for(job, roots)
    doc = status.read_status(root, job.status_file, job.id) if root is not None else None
    return doc, judge.judge(job, doc, now)


def _repo_fields(path: Path) -> dict | None:
    """The deploy's ``status=.. commit=.. wanted=.. at=..`` line as a dict, or None when there is no such file yet.
    Raises ValueError when it is there but not that line."""
    try:
        # The folder is writable by the agent: take only a plain file, and never wait on a pipe put there.
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("not a file")
            raw = f.read(REPO_COPY_MAX + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("unreadable") from exc
    if len(raw) > REPO_COPY_MAX:
        raise ValueError("too long")
    fields = {}
    for part in raw.decode("utf-8", "replace").split():
        key, sep, value = part.partition("=")
        if sep and key in ("status", "commit", "wanted", "at"):
            fields[key] = value
    if fields.get("status") not in ("ok", "skipped", "held"):
        raise ValueError("no status")
    return fields


def repo_copy(path: Path):
    """``(doc, verdict)`` for MC's repository copy from the deploy's record (#585). skipped: watch, since when the deploy
    wrote it. ok but not at the wanted commit: watch. ok at the wanted commit: green. No record yet: not watched."""
    try:
        fields = _repo_fields(path)
    except ValueError:
        return None, judge.Verdict("yellow", "repo_unreadable", "unreadable")
    if fields is None:
        return None, judge.Verdict("unknown", "not_tracked", "none")
    sha = lambda v: v if re.fullmatch(r"[0-9a-f]{7,40}", v or "") else ""                      # noqa: E731
    commit, wanted = sha(fields.get("commit")), sha(fields.get("wanted"))     # only a commit id reaches a report
    moment = status.iso(status.parse_time(fields.get("at")))
    short = lambda v: v[:12] if v else "unknown"                                              # noqa: E731
    if fields["status"] in ("skipped", "held"):                 # held: frozen by the operator, so not at the release
        code = "repo_skipped"
    elif not commit or (wanted and commit != wanted):
        code = "repo_behind"
    else:
        code = "ok"
    doc = {"run_id": "repo_copy", "state": "ok" if code == "ok" else "warn", "started_at": moment,
           "finished_at": moment, "last_success_at": moment if code == "ok" else None,
           "summary": f"copy at {short(commit)}, deploy wanted {short(wanted)}, recorded {moment or 'unknown'}"}
    return doc, judge.Verdict("green" if code == "ok" else "yellow", code, f"{commit}:{wanted}")


def _off_since(code: str, doc: dict | None, job, prior: dict | None, now: datetime) -> str | None:
    """When the job stopped being green. Failing jobs: since their last success (so "failing 2 days" means 2 days
    without a good run). Other conditions: carried forward from the previous report, else now."""
    if code in ("ok", "not_tracked"):
        return None
    if code in REPO_CODES and (doc or {}).get("finished_at"):
        return doc["finished_at"]                     # when the deploy recorded it, not when a watchdog first saw it
    if prior and prior.get("off_since") and prior.get("code") != "ok":
        carried = prior["off_since"]
    else:
        carried = None
    if code in RED_CODES + ("late", "failing"):
        success = status.parse_time((doc or {}).get("last_success_at"))
        if success is not None:
            return status.iso(success)
        if job.active_from is not None and job.active_from <= now and not carried:
            return status.iso(job.active_from)
    return carried or status.iso(now)


def host_report(reg, host: str, roots: dict, now: datetime, previous: dict | None = None,
                exclude: tuple = ()) -> dict:
    """Judge every active job of ``host``. ``previous`` is the last report (for carried-forward durations)."""
    prior_items = {i.get("id"): i for i in (previous or {}).get("items", []) if isinstance(i, dict)}
    items = []
    for job in reg.for_host(host):
        if job.id in exclude:
            continue
        doc, verdict = observe(job, roots, now)
        since = _off_since(verdict.code, doc, job, prior_items.get(job.id), now)
        items.append({"id": job.id, "name": job.name, "host": host, "light": verdict.state, "code": verdict.code,
                      "key": verdict.key, "evidence_at": evidence_at(verdict.code, doc),
                      "evidence": job.evidence.get("kind", "status_file"),
                      "last_success_at": (doc or {}).get("last_success_at"), "off_since": since,
                      "summary": (doc or {}).get("summary", "")
                      if job.evidence.get("kind") in ("status_file", "repo_copy") else ""})
        if job.optional:
            items[-1]["optional"] = True
    report = {"schema_version": REPORT_VERSION, "host": host, "checked_at": status.iso(now),
              "worst": judge.worst(i["light"] for i in items if i["code"] != "not_tracked"),
              "counts": _counts(items), "items": items}
    layers = two_layers(items, now)
    if layers["liveness"]["total"] or layers["functional"]:
        report["layers"] = layers
    return report


# ── the two layers (28 Nov 2026): "is everything up?" daily, "does it work?" weekly ─────────────────────────────────

PROBE_PREFIX, ROUTE_PREFIX = "svc-", "fn-"          # == core.jobs.services
ROUTE_RESULT = {"ok": "pass", "failed": "fail", "warn": "skip", "missed": "stale", "never_ran": "missing",
                "no_success": "fail", "not_due": "not_yet", "late": "pass", "skew": "unknown"}


def route_result(item: dict) -> str:
    """One word for a weekly route: pass | fail | skip | stale | missing | not_yet | unknown. ``late`` (between the week
    and the 8-day limit) still counts as the last pass."""
    code = item.get("code")
    said = str(item.get("summary", "")).split(":", 1)[0]
    if code in ("late", "warn", "failed", "no_success") and said in ("pass", "fail", "skip"):
        return said                                   # the run's own word (a skip with no earlier pass is red, but a skip)
    return ROUTE_RESULT.get(code, "unknown")


def two_layers(items, now: datetime) -> dict:
    """Both layers from a host's items: liveness {up, total, down: [ids]} and functional {route: {result, light,
    checked_at, age_s}}. Stale (over 8 days) or missing weekly results are red already in the items (missed / never_ran)."""
    probes = [i for i in items if str(i.get("id", "")).startswith(PROBE_PREFIX)]
    down = sorted(i["id"][len(PROBE_PREFIX):] for i in probes if i.get("light") != "green")
    functional = {}
    for i in items:
        if not str(i.get("id", "")).startswith(ROUTE_PREFIX):
            continue
        at = status.parse_time(i.get("evidence_at"))
        functional[i["id"][len(ROUTE_PREFIX):]] = {
            "result": route_result(i), "light": i.get("light"), "checked_at": i.get("evidence_at"),
            "age_s": None if at is None else max(0, int((now - at).total_seconds())), "name": i.get("name", "")}
    return {"liveness": {"up": len(probes) - len(down), "total": len(probes), "down": down}, "functional": functional}


def layer_lines(reports: dict) -> list[str]:
    """Plain lines for MC: liveness per host, then each weekly route with its result and age. A host with routes in the
    registry but no layers in its report reads as missing, never as fine."""
    lines = []
    for host, report in sorted(reports.items()):
        layers = (report or {}).get("layers")
        if not layers:
            continue
        live = layers["liveness"]
        if live["total"]:
            text = f"Up ({host}): {live['up']} of {live['total']} services answering"
            lines.append(text + (f"; down: {', '.join(live['down'])}." if live["down"] else "."))
        routes = layers.get("functional") or {}
        if routes:
            parts = []
            for rid, r in sorted(routes.items(), key=lambda kv: (kv[1]["result"] == "pass", kv[0])):
                age = duration(r.get("age_s"))
                word = r["result"].upper() if r["result"] != "pass" else "pass"
                parts.append(f"{rid} {word}" + (f" ({age} ago)" if age else ""))
            lines.append(f"Weekly functional check ({host}; stale over 8 days or missing is red): " + "; ".join(parts) + ".")
    return lines


def evidence_at(code: str, doc: dict | None) -> str | None:
    """The time of the evidence that makes a condition, the boundary a recovery must be strictly newer than (Codex
    stack integration recheck): a failed run's finish, a stuck run's start, a missed job's last success; otherwise the
    document's finish or start. None when there is no document."""
    if not doc:
        return None
    if code in ("failed", "failing"):
        return doc.get("finished_at") or doc.get("started_at")
    if code == "stuck":
        return doc.get("started_at")
    if code == "missed":
        return doc.get("last_success_at")
    return doc.get("finished_at") or doc.get("started_at")


def _counts(items) -> dict:
    out = {"green": 0, "yellow": 0, "red": 0, "unknown": 0, "not_tracked": 0}
    for i in items:
        out["not_tracked" if i["code"] == "not_tracked" else i["light"]] += 1
    return out


def severity(item: dict) -> str:
    code = item.get("code")
    if item.get("optional"):                          # best-effort extras are watched, never escalated or paged
        return WATCH if item.get("light") in ("yellow", "red") or code in WATCH_CODES else FINE
    if code in RED_CODES or item.get("light") == "red":
        return NEEDS_ACTION
    if code == "report_stale" and (item.get("off_for_s") or 0) > SILENT_ACTION_S:
        return NEEDS_ACTION
    if code in WATCH_CODES or item.get("light") == "yellow":
        if item.get("light") == "yellow" and code not in REPORT_CODES and (item.get("off_for_s") or 0) > YELLOW_ESCALATE_S:
            return NEEDS_ACTION                       # yellow for more than a day: escalated, never left unseen
        return WATCH
    return FINE


def off_for_s(item: dict, now: datetime) -> int | None:
    since = status.parse_time(item.get("off_since"))
    return None if since is None else max(0, int((now - since).total_seconds()))


def duration(seconds: int | None) -> str:
    """"2 days", "40 h", "40 min"; None -> "" (unknown). Hours up to two days, so a day and a half reads "36 h"."""
    if seconds is None:
        return ""
    if seconds >= 2 * 86400:
        return f"{seconds // 86400} days"
    if seconds >= 3600:
        return f"{seconds // 3600} h"
    return f"{max(1, seconds // 60)} min"


def read_report(folder, host: str) -> dict | None:
    """A host's report, or None when missing, unreadable or not a report of this host."""
    import json
    try:
        doc = json.loads((Path(folder) / report_name(host)).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema_version") != REPORT_VERSION or doc.get("host") != host \
            or not isinstance(doc.get("items"), list) or status.parse_time(doc.get("checked_at")) is None:
        return None
    return doc


def daily_items(reports: dict, now: datetime, expected_hosts=()) -> list[dict]:
    """Every non-green item across ``reports`` ({host: report or None}), each with severity and how long it has been
    off, worst first. A host whose report is missing or stale is itself an item: silence is never health."""
    out = []
    for host in sorted(set(reports) | set(expected_hosts)):
        report = reports.get(host)
        if report is None:
            out.append({"id": f"watchdog-{host}", "name": f"Watchdog report from {host}", "host": host,
                        "light": "unknown", "code": "report_missing", "off_since": None})
            continue
        age = (now - status.parse_time(report["checked_at"])).total_seconds()
        if age > STALE_AFTER_S.get(host, REPORT_STALE_S):
            out.append({"id": f"watchdog-{host}", "name": f"Watchdog report from {host}", "host": host,
                        "light": "unknown", "code": "report_stale", "off_since": report["checked_at"]})
        for item in report["items"]:
            if item.get("code") in ("ok", "not_tracked"):
                continue
            out.append(dict(item))
    for item in out:
        item["off_for_s"] = off_for_s(item, now)
        item["off_for"] = duration(item["off_for_s"])
        item["severity"] = severity(item)
    out.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], -(i["off_for_s"] or 0), i["host"], i["id"]))
    return out


def untracked(reports: dict) -> list[dict]:
    return [i for r in reports.values() if r for i in r["items"] if i.get("code") == "not_tracked"]


def line(item: dict) -> str:
    how = HOW.get(item.get("code"), item.get("code", ""))
    if item.get("code") in RED_CODES and item.get("off_for"):
        how = f"{how}, not working for {item['off_for']}"
    elif item.get("off_for"):
        how = f"{how}, for {item['off_for']}"
    if item.get("code") in REPO_CODES and item.get("summary"):
        how = f"{how} ({item['summary']})"
    return f"[{item['severity']}] {item['name']} ({item['host']}): {how}"


def count_words(items: list[dict]) -> str:
    """How many jobs are off, by severity: "1 needs action, 2 watch", or "all green"."""
    counts = {s: sum(1 for i in items if i["severity"] == s) for s in (NEEDS_ACTION, WATCH, FINE)}
    return ", ".join(f"{n} {s}" for s, n in counts.items() if n) or "all green"


def words(items: list[dict], *, hosts=(), not_tracked: int = 0, limit: int = 12) -> str:
    """Problems first, short, with durations. All green: one line."""
    if not items:
        text = f"All watched jobs are green on {', '.join(hosts) or 'the hosts reporting'}."
    else:
        rows = [line(i) for i in items[:limit]]
        if len(items) > limit:
            rows.append(f"... and {len(items) - limit} more")
        text = f"{count_words(items)}.\n" + "\n".join(rows)
    if not_tracked:
        text += f"\n{not_tracked} listed jobs write nothing a watchdog can read yet (not watched)."
    return text


def overview(folder, hosts, now: datetime) -> dict:
    """Every host's report in ``folder`` read and judged once, for MC's typed block and the voices' status digest (#542):
    {items (daily_items over the hosts reporting), reporting {host: report}, missing [hosts with no report here],
    not_tracked (count)}. Reads files only; raises nothing a missing or unreadable report causes."""
    reports = {h: read_report(folder, h) for h in hosts}
    reporting = {h: r for h, r in reports.items() if r is not None}
    return {"items": daily_items(reporting, now), "reporting": reporting,
            "missing": sorted(set(hosts) - set(reporting)), "not_tracked": len(untracked(reporting))}


DELIVERY_FORMAT = "minimoi.staging-delivery/1"       # written by scripts/staging/record_delivery.py
DELIVERY_MAX = 32 * 1024
_DELIVERY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,119}")
_DELIVERY_SHA = re.compile(r"[0-9a-f]{40}")


def staging_delivery(doc) -> dict | None:
    """Staging's delivery record, checked and cut to its known fields, or None when it is not one. Used on both ends
    of the trip to production, so nothing but these names, ids and times can travel in a health report."""
    if not isinstance(doc, dict) or doc.get("format") != DELIVERY_FORMAT:
        return None
    name = lambda v: v if isinstance(v, str) and _DELIVERY_NAME.fullmatch(v) else None         # noqa: E731
    sha = lambda v: v if isinstance(v, str) and _DELIVERY_SHA.fullmatch(v) else None           # noqa: E731
    moment = lambda v: status.iso(status.parse_time(v))                                        # noqa: E731
    branches, rows = doc.get("branches"), doc.get("containers")
    out = {"format": DELIVERY_FORMAT, "recorded_at": moment(doc.get("recorded_at")), "status": doc.get("status"),
           "release": name(doc.get("release")), "commit": sha(doc.get("commit")), "by": name(doc.get("by")),
           "branches": [name(b) for b in branches][:1] if isinstance(branches, list) else [],
           "confirmed": doc.get("confirmed") is True}
    if out["status"] not in ("deployed", "rolled_back") or not isinstance(rows, list) or not out["branches"] \
            or None in (out["recorded_at"], out["release"], out["commit"], out["by"], out["branches"][0]):
        return None
    out["containers"] = [{"name": name(c.get("name")), "container": name(c.get("container")),
                          "image": c["image"] if re.fullmatch(r"sha256:[0-9a-f]{64}", str(c.get("image"))) else None,
                          "commit": sha(c.get("commit")), "promoted": c.get("promoted") is True,
                          "started_at": moment(c.get("started_at"))}
                         for c in rows[:30] if isinstance(c, dict) and name(c.get("name"))]
    return out


def read_delivery(path) -> dict | None:
    """The record file at ``path``, checked, or None. A missing one is ordinary: nothing was recorded yet."""
    import json
    try:
        with open(path, "rb") as f:
            raw = f.read(DELIVERY_MAX + 1)
        return staging_delivery(json.loads(raw)) if len(raw) <= DELIVERY_MAX else None
    except (OSError, ValueError, RecursionError):
        return None


def remote_key(host: str) -> str:
    return f"health/{host}/{report_name(host)}"


def _aws(run, args, timeout=60):
    import subprocess
    try:
        return run(["aws", *args, "--only-show-errors"], capture_output=True, text=True, timeout=timeout).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def push(path, dest: str, host: str, *, run=None, dest_factory=None) -> str:
    """``"ok"`` or ``"failed"``: this host's report to ``<dest>/health/<host>/``. On the Mac the pinned Vault principal
    writes it (core.memory_backup.backup.Dest: identity proven first, SSE); on EC2 and Dev, the instance role through the
    aws CLI. Never raises; nothing about the failure but the word."""
    import subprocess
    if not dest.startswith(("s3://", "file://")):
        return "failed"
    try:
        if dest_factory is None:
            try:
                from core.memory_backup import backup as B                   # the Mac's runtime pin carries it
                dest_factory = B.Dest
            except ImportError:
                dest_factory = None
        if dest_factory is not None:
            dest_factory(dest).put(Path(path), remote_key(host), replace=True)
            return "ok"
        if dest.startswith("file://"):
            return "failed"
        ok = _aws(run or subprocess.run, ["s3", "cp", str(path), f"{dest.rstrip('/')}/{remote_key(host)}", "--sse", "AES256"])
        return "ok" if ok else "failed"
    except Exception:                                   # noqa: BLE001
        return "failed"


def pull(dest: str, host: str, folder, now: datetime, *, run=None, fetch=None) -> str:
    """Fetch ``host``'s report from ``<dest>/health/<host>/`` into ``folder``: ``"ok"``, ``"missing"`` (nothing there
    yet, or not readable) or ``"invalid"`` (not a report of that host, or dated in the future). The previous copy stays
    when a fetch fails, so its own ``checked_at`` shows how old it is."""
    import json
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / report_name(host)
        if fetch is not None:
            got = fetch(remote_key(host), local)
        else:
            got = _aws(run or subprocess.run, ["s3", "cp", f"{dest.rstrip('/')}/{remote_key(host)}", str(local)])
        if not got or not local.is_file():
            return "missing"
        doc = read_report(tmp, host)
        if doc is None or status.parse_time(doc["checked_at"]) > now + _skew():
            return "invalid"
        publish(folder, report_name(host), doc)
        return "ok"


def _skew():
    from datetime import timedelta
    return timedelta(seconds=judge.SKEW_S)


def publish(folder, name: str, obj: object) -> Path:
    """Write ``obj`` where another reader (the portal, as its own user) can read it: atomic, the file 0644, owned like
    the folder it lands in. Only reports go here: job ids, registry names, fixed codes and times, never content."""
    import json
    target = Path(folder)
    target.mkdir(mode=0o755, parents=True, exist_ok=True)
    tmp = target / f".{name}.tmp-{os.getpid()}"
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        st = target.stat()
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, target / name)
    return target / name
