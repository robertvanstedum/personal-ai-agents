"""What happens on the server, brought into the record by the server (INIT-2026-0038, cube Phase 1 slice 2).

Releases, job health, backups and guarded effects used to reach a partner only through a live look-up. Here each becomes
an occurrence like any other, with the Mac asleep and no session open. No model, no network: it reads the files the
deploys and the watchdogs leave on this host, and the work threads.

    release   the deploy's observation file, once it has finished (scripts/operations/release_status.py); on staging,
              which has none, the delivery record of each promotion (scripts/staging/record_delivery.py)
    job       a job that comes to need action, and its return (core/jobs/health.py). Nothing on the way there.
    backup    each completed backup, kept and openable and never handed as news: a backup that fails is a job's news
    tasks     what the task service sent and has no confirmed result for: a reading for the status, never an occurrence
    handoffs  the dated entries of the handoff files (handoffs.py), kept to be found and never handed as news
    guard     a guarded effect done, failed, held or expired (work threads)

Every producer is read apart: one that cannot be read is logged, is not marked as heard from, and stops no other. Being
marked says "I looked and could read", so a silent one shows in the status. An old watchdog report is brought in and does
not count as heard from: on 31 December 2026 one stood still for a day, and the status did not say so. Off unless MINIMOI_CUBE_PRODUCERS=1.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

FLAG = "MINIMOI_CUBE_PRODUCERS"
RELEASE_DIR = "/app/runtime/release"                       # the portal's read-only mounts (docker-compose.prod.yml)
HEALTH_DIR = "/app/runtime/mc-observations/health"
EVERY_S = 30
GUARD_EVERY_S = 60
REPORT_FRESH = timedelta(hours=3)                          # the watchdog writes every hour
CLOCK_AHEAD = timedelta(minutes=1)                         # == core.jobs.judge.SKEW_S
GUARD_WORKS = 40                                           # the most recent works looked at
SETTLED = ("done", "failed", "held", "expired")
AUTHOR = "platform"
_log = logging.getLogger("cube.producers")


def enabled(environ=None) -> bool:
    from core import occurrences
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1" and occurrences.enabled(env)


def _time(value):
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return at.astimezone(timezone.utc) if at.tzinfo else None
    except ValueError:
        return None


def _bring(record, source, source_id, revision, sort, words, at, pointer, relations, **more) -> int:
    """One item, if this record does not hold it at this revision. Asked first: the same files are read every half
    minute, and a later release may word an old fact differently, which is no conflict."""
    if record.has(source, source_id, revision):
        return 0
    return record.ingest(source, source_id, revision, sort, author=AUTHOR, happened_at=at, body=words, pointer=pointer,
                         relations=relations, **more)["state"] == "recorded"


def release(record, folder=RELEASE_DIR) -> int:
    """The last finished deploy here. One under way is not an event yet; the next look finds it finished."""
    path = Path(folder) / "status.json"
    if not path.exists():
        return _delivery(record, Path(folder) / "staging-delivery.json")
    if path.stat().st_size > 65536:
        raise ValueError("release_status_too_large")
    doc = json.loads(path.read_text("utf-8"))
    at, result = _time(doc.get("observed_at")), doc.get("status")
    if at is None or result == "deployment_in_progress":
        return 0
    if result not in ("selected_images_observed", "selected_image_check_failed"):
        raise ValueError("release_status_unknown")
    manifest = doc.get("manifest") if isinstance(doc.get("manifest"), dict) else {}
    tag, where, services = str(doc.get("requested_tag")), str(doc.get("environment")), [str(s) for s in doc.get("selected") or []]
    words = (f"Release {tag} on {where}: " + ("the selected containers are running it." if result == "selected_images_observed"
             else "THE CHECK FAILED: not every selected container is running it.") + f" Containers: {', '.join(services)}.")
    if isinstance(manifest.get("subject"), str) and manifest["subject"]:
        words += f"\nCommit: {manifest['subject'][:300]}"
    return _bring(record, "release", f"{where}:{tag}", at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "release", words, at,
                  "the host's release status file", {"environment": where, "tag": tag, "result": result, "containers": services})


def _delivery(record, path) -> int:
    """Staging's last promotion or rollback, as its own record states it and as the running images bore it out."""
    from core.jobs import health
    doc = health.read_delivery(path)
    if doc is None:
        raise ValueError("no_release_record")
    names = [c["name"] for c in doc["containers"] if c["promoted"]]
    words = (f"Release {doc['release']} on staging: {'deployed' if doc['status'] == 'deployed' else 'ROLLED BACK'} by {doc['by']}, "
             + ("confirmed by the running images." if doc["confirmed"] else "NOT CONFIRMED by the running images.")
             + f" Containers: {', '.join(names)}.\nCommit: {doc['commit'][:9]} on branch {doc['branches'][0]}.")
    return _bring(record, "release", f"staging:{doc['release']}", doc["recorded_at"], "release", words, _time(doc["recorded_at"]),
                  "staging's delivery record", {"environment": "staging", "tag": doc["release"], "result": doc["status"],
                                                "confirmed": doc["confirmed"], "containers": names})


def _reports(folder):
    """Every host's readable report. None at all is a failure: the watchdogs write at least one."""
    from core.jobs import health
    found = [health.read_report(folder, p.name[len("health-"):-len(".json")]) for p in sorted(Path(folder).glob("health-*.json"))]
    if not any(found):
        raise ValueError("no_health_report")
    return [r for r in found if r]


def job(record, folder=HEALTH_DIR) -> int:
    """A job's change into or out of "needs action". The first time a host is seen, only what needs action is written."""
    from core.jobs import health
    added = 0
    for report in _reports(folder):
        host, at = report["host"], _time(report["checked_at"])
        last = record.latest("job", f"{host}:")
        for item in report["items"]:
            bad, key = health.severity(item) == health.NEEDS_ACTION, f"{host}:{item['id']}"
            was = (last.get(key) or {}).get("needs_action", False)
            if bad == was or item.get("code") == "not_tracked":
                continue
            how = health.HOW.get(item.get("code"), item.get("code"))
            words = f"Job {item.get('name') or item['id']} on {host} " + (f"needs action: {how}." if bad else f"is no longer needing action: {how}.")
            if bad and item.get("off_since"):
                words += f" Off since {item['off_since']}."
            added += _bring(record, "job", key, report["checked_at"], "job health", words, at, f"{host}'s watchdog report",
                            {"needs_action": bad, "code": item.get("code"), "host": host})
    return added


def backup(record, folder=HEALTH_DIR) -> int:
    """The last backup that ended well. Not the report's ``evidence_at``: while one runs, that is when it started, and on
    1 January 2027 the record said "completed" in the minute the night's backup began."""
    added = 0
    for report in _reports(folder):
        for item in report["items"]:
            at = _time(item.get("last_success_at"))
            if "backup" not in item["id"] or at is None:
                continue
            added += _bring(record, "backup", f"{report['host']}:{item['id']}", item["last_success_at"], "backup result",
                            f"{item.get('name') or item['id']} on {report['host']} completed.", at,
                            f"{report['host']}'s watchdog report", {"host": report["host"], "job": item["id"]}, baseline=True)
    return added


def timely(produce, host, folder=HEALTH_DIR):
    """``produce``, and then a failure when this host's own watchdog has written nothing for hours, or its report carries a
    time to come, which would look fresh for as long as the clock was wrong."""
    def made(record):
        added = produce(record, folder)
        at = max((_time(r["checked_at"]) for r in _reports(folder) if r["host"] == host and _time(r["checked_at"])), default=None)
        if at is None or not -CLOCK_AHEAD <= datetime.now(timezone.utc) - at <= REPORT_FRESH:
            raise ValueError("old_health_report")
        return added
    return made


def guard(record, threads, owner) -> int:
    """Effects behind the work threads' guard that have settled, or whose result is unknown (held). The guard does not
    say when: the time is this record's. What had settled before the first complete look is history, not news."""
    added, history = 0, "producer:guard" not in record.sources()
    for work in threads.works(owner, GUARD_WORKS):
        for e in threads.effects(work["work"], owner):
            if e["state"] not in SETTLED:
                continue
            what = f"Merge {e['target']}" if e.get("kind", "merge") == "merge" else "An action the owner does by hand"
            word = {"done": "was carried out", "failed": "FAILED", "held": "has NO CONFIRMED RESULT",
                    "expired": "was approved and never started; the approval has lapsed"}[e["state"]]
            added += _bring(record, "guard", f"{work['work']}:{e['no']}", e["state"], "guard result",
                            f"{what}: {word}. Work {work.get('ref') or ''}, proposal {e['no']}.", None,
                            f"work thread {work.get('ref') or work['work']}",
                            {"thread": work.get("ref") or "", "state": e["state"], "proposed_by": e.get("proposed_by") or ""},
                            baseline=history)
    return added


def tasks(record, client) -> int:
    """The task service's own record is in a store this process has no login for, so it is asked. Its answer is kept as it
    stands; core/cube/status.py judges it, and stops believing it when it is not renewed."""
    got = client.unconfirmed_effects()
    count, oldest = got["unconfirmed"], _time(got["oldest_at"])
    if type(count) is not int or count < 0 or type(got["complete"]) is not bool or (count == 0) != (oldest is None):
        raise ValueError("effects_answer_not_understood")
    record.effects_read("task service", got["complete"], count, oldest)
    return 0


def look(record, producers) -> dict:
    """One pass: {name: rows added, or None when it could not be read}."""
    out = {}
    for name, produce in producers.items():
        try:
            out[name] = int(produce(record))
            record.heard("producer:" + name)
        except Exception as exc:
            out[name] = None
            _log.warning("cube: %s was not brought in (%s)", name, type(exc).__name__)
    return out


def start(environ=None, *, threads=None, owner="", task_client=None, handoffs=None, every_s=EVERY_S, wait=time.sleep):
    """The portal's own thread for this. Several portal processes may each run one: an item is recorded once whoever
    is first. Returns the thread, or None when switched off or the record is not ready."""
    from core import occurrences
    if not enabled(environ):
        return None

    def run():
        turn = 0
        while True:
            try:
                record = occurrences.record()
                if record.producers_ready():
                    from core.cube import host
                    here = host(environ)
                    todo = {"release": release, "job": timely(job, here), "backup": timely(backup, here)}
                    if threads is not None and turn % max(1, GUARD_EVERY_S // every_s) == 0:
                        todo["guard"] = lambda r: guard(r, threads(), owner)
                    if task_client is not None and turn % max(1, GUARD_EVERY_S // every_s) == 0 and record.effects_ready():
                        todo["tasks"] = lambda r: tasks(r, task_client)
                    if handoffs is not None and turn % max(1, GUARD_EVERY_S // every_s) == 0:
                        todo["handoffs"] = handoffs
                    look(record, todo)
            except Exception as exc:
                _log.warning("cube: producers' pass failed (%s)", type(exc).__name__)
            turn += 1
            wait(every_s)
    thread = threading.Thread(target=run, name="cube-producers", daemon=True)
    thread.start()
    return thread
