#!/usr/bin/env python3
"""Day 1 of the weekly chat -> Vault check: put this week's canary on the Mac's master shelf (job ``canary-emit``).

    venv/bin/python scripts/jobs/canary_emit.py

Registered as job ``canary-emit`` (Mac, Sundays 12:00 Chicago). It runs from the pinned Vault runtime, never from a checkout:
``scripts/vault/runtime_install.py prepare`` pins it and writes its candidate ``com.vanstedum.minimoi-canary-emit.plist``.
28 Nov 2026: the canary producer existed since M2 but was never scheduled, so production's F3 check found nothing.

* Writes the fixed synthetic canary conversation (``core.memory_shelf.canary``) into a **canary-only inbox**
  (``MINIMOI_CANARY_INBOX``, default ``~/minimoi-canary-inbox``), never the real inbox, and runs one inbox pass over
  that folder with no approval, so only a canary file can travel (``inbox.process(approved=None)`` takes canary files
  and nothing else). Synthetic data never meets real conversation text: the canary's turns are fixed byte for byte, it
  is ``kind: canary``, and every ordinary listing and Ask leaves it out.
* The regular Vault sync (``vault-sync``, every 2 h) carries the new record to production; production applies and
  indexes it. Day 2, production's ``functional_weekly.py`` asks both Ask services for it by keyword and by meaning.
* Its status file names the canary day (``results.day``), so the board can say which canary the next check looks for.

Exit codes: 0 ok (or the canary for today was already on the shelf); 1 the canary could not be put on the shelf;
2 the status file could not be written.
"""
from __future__ import annotations

import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.jobs import alert, registry, status  # noqa: E402

JOB_ID = "canary-emit"
DEFAULT_JOBS_ROOT = "~/minimoi-staging/data/jobs"
DEFAULT_CANARY_INBOX = "~/minimoi-canary-inbox"


def _job(registry_path):
    try:
        job = registry.load(registry_path, services=False).get(JOB_ID)
        if job:
            return job
    except registry.RegistryError:
        pass
    return registry.parse({"schema_version": 1, "jobs": [{
        "id": JOB_ID, "name": "Vault canary emit (weekly, day 1)", "host": "mac",
        "schedule": {"text": "weekly", "kind": "interval", "every_s": 604800},
        "expected_every_s": 604800, "missed_after_s": 691200, "stuck_after_s": 1800,
        "status_file": f"{JOB_ID}.json", "owner": "robert", "runbook": "core/memory_shelf/canary.py"}]}).jobs[0]


def put_on_shelf(shelf, canary_inbox: Path, now: datetime) -> dict:
    """Emit today's canary into ``canary_inbox`` and take it onto ``shelf``. {"day", "inbox": taken|already|failed}."""
    from core.memory_shelf import canary, codes, inbox
    day = now.strftime("%Y-%m-%d")
    canary_inbox = Path(canary_inbox)
    canary.emit(canary_inbox, now)
    shelf.init_layout()
    res = inbox.process(shelf, canary_inbox, now=now, approved=None)   # no approval: canary files only
    counts = res.get("counts") or {}
    # Judged by the canary itself, not by every file in the folder: anything else there is refused and stays put.
    on_shelf = any(canary.canary_id(day) in str(e.get("dir", "")) for e in shelf.list_records(canary=True))
    if not on_shelf:
        state = "failed"
    elif counts.get(codes.CAPTURED) or counts.get(codes.EDITION_ADDED):
        state = "taken"
    else:
        state = "already"                     # unchanged, or an earlier pass today already took it
    return {"day": day, "inbox": state}


def run(*, jobs_root, registry_path=None, shelf=None, canary_inbox=None, sender=alert.send,
        now=lambda: datetime.now(timezone.utc), out=sys.stdout, err=sys.stderr) -> int:
    job = _job(registry_path)
    started = now()
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    try:
        running = status.start_run(jobs_root, job, run_id, started)
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the status file ({type(exc).__name__})", file=err)
        return 2
    try:
        if shelf is None:
            from core.memory_shelf import config
            from core.memory_shelf.shelf import Shelf
            cfg = config.load(os.environ.get("MOI_CONFIG") or None)
            shelf = Shelf(cfg.shelf_root, min_free_bytes=cfg.min_free_bytes, min_free_fraction=cfg.min_free_fraction)
        target = Path(canary_inbox or os.environ.get("MINIMOI_CANARY_INBOX") or DEFAULT_CANARY_INBOX).expanduser()
        results = put_on_shelf(shelf, target, started)
        state = "ok" if results["inbox"] in ("taken", "already") else "failed"
    except Exception as exc:                            # noqa: BLE001 - a fixed code, never the message
        results, state = {"emit": f"exception_{type(exc).__name__.lower()}"[:40]}, "failed"
    alert_result = "not_needed"
    if state == "failed":
        alert_result = sender(f"minimoi job {JOB_ID} FAILED on mac, run {run_id}: the canary is not on the shelf")
        alert_result = alert_result if alert_result in status.ALERT_VALUES else alert.NOT_SENT
    code = 0 if state == "ok" else 1
    try:
        status.finish_run(jobs_root, job, running, state=state, now=now(), exit_code=code,
                          summary="canary on the shelf" if state == "ok" else "canary not on the shelf",
                          results=results, next_due_by=None, alert=alert_result)
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the final status ({type(exc).__name__})", file=err)
        return 2
    print(f"{JOB_ID} {state} {results}", file=out)
    return code


def main() -> int:
    root = Path(os.environ.get("MINIMOI_JOBS_ROOT") or DEFAULT_JOBS_ROOT).expanduser()
    return run(jobs_root=root, registry_path=os.environ.get("MINIMOI_JOBS_REGISTRY") or None)


if __name__ == "__main__":
    sys.exit(main())
