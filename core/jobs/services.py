"""The services and routes list: ``config/services.json`` (schema_version 1). Robert, 28 Nov 2026: "a daily check that
everything is up, and a weekly check that it functionally works".

``config/scheduled_jobs.json`` lists what runs on a clock. This file lists the rest of what must be watched:

* ``probes``: long-running services. Each has a **liveness probe** the hourly probe run (``scripts/jobs/service_probes.py``)
  performs on its host: ``container`` (``docker inspect``: running, and healthy when the image has a health check) or
  ``http`` (a GET on a loopback URL answers with the expected status). Each probe becomes a judged item ``svc-<id>``.
* ``routes``: the user-facing routes. Each has a **weekly functional check** (``scripts/jobs/functional_weekly.py``)
  that exercises it end to end with fixed synthetic data and writes pass / fail / skip. Each becomes an item
  ``fn-<id>``; a result older than ``FUNCTIONAL_MISSED_S`` (8 days) or none at all after ``active_from`` is red.
* ``required_jobs``: scheduled jobs that must be in the jobs registry. One that is missing there reads red
  (``not_registered``), never silent (28 Nov: the Vault canary was never scheduled and nothing noticed).

``core.jobs.registry.load`` merges these into the registry as ordinary jobs, so the watchdog judges them, the hourly
production alert and the daily repeat (#707) carry them, and ``health-<host>.json`` lists them beside the jobs.

Standard library only: this module ships to the hosts' jobs tools (config/host_scripts.json). Never any content: ids,
names, container names, loopback URLs and fixed codes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SCHEMA_VERSION = 1
FILE_NAME = "services.json"
PROBE_EVERY_S = 3600                 # the hourly watch
PROBE_MISSED_S = 3 * 3600            # no probe result for 3 h: the probe run itself stopped (red)
FUNCTIONAL_EVERY_S = 7 * 86400       # weekly
FUNCTIONAL_MISSED_S = 8 * 86400      # Robert: a stale or missing weekly result is red
PROBE_PREFIX, ROUTE_PREFIX = "svc-", "fn-"
PROBE_KINDS = ("container", "http")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_HOST = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_CONTAINER = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
_URL = re.compile(r"^http://127\.0\.0\.1:[0-9]{2,5}/[A-Za-z0-9/._-]{0,80}$")
_HOST_HEADER = re.compile(r"^[a-z0-9.-]{1,80}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class ServicesError(ValueError):
    """The services list is unusable. The message names the field only."""


def path_beside(registry_path) -> Path:
    return Path(registry_path).with_name(FILE_NAME)


def _text(raw, key, where):
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ServicesError(f"{where}: {key} is required")
    return value.strip()


def _common(raw, where, ids):
    if not isinstance(raw, dict):
        raise ServicesError(f"{where}: must be an object")
    sid = raw.get("id")
    if not isinstance(sid, str) or not _ID.match(sid):
        raise ServicesError(f"{where}: id must be lowercase letters, digits and dashes")
    if sid in ids:
        raise ServicesError(f"{where} {sid}: duplicate id")
    ids.add(sid)
    host = raw.get("host")
    if not isinstance(host, str) or not _HOST.match(host):
        raise ServicesError(f"{where} {sid}: host must be a lowercase token")
    active = raw.get("active_from")
    if not isinstance(active, str) or not _ISO.match(active):
        raise ServicesError(f"{where} {sid}: active_from must be an ISO time such as 2026-12-01T16:00:00Z")
    if not isinstance(raw.get("enabled", True), bool):
        raise ServicesError(f"{where} {sid}: enabled must be true or false")
    return {"id": sid, "host": host, "name": _text(raw, "name", f"{where} {sid}"),
            "route": _text(raw, "route", f"{where} {sid}"), "active_from": active,
            "owner": raw.get("owner") or "robert", "runbook": _text(raw, "runbook", f"{where} {sid}"),
            "enabled": raw.get("enabled", True)}


def _probe(raw, ids) -> dict:
    out = _common(raw, "probe", ids)
    kind = raw.get("kind")
    if kind not in PROBE_KINDS:
        raise ServicesError(f"probe {out['id']}: kind must be container or http")
    out["kind"] = kind
    if kind == "container":
        name = raw.get("container")
        if not isinstance(name, str) or not _CONTAINER.match(name):
            raise ServicesError(f"probe {out['id']}: container must be a container name")
        out["container"] = name
    else:
        url = raw.get("url")
        if not isinstance(url, str) or not _URL.match(url) or ".." in url:
            raise ServicesError(f"probe {out['id']}: url must be a loopback http URL")
        out["url"] = url
        expect = raw.get("expect_status", 200)
        if isinstance(expect, bool) or not isinstance(expect, int) or not 100 <= expect <= 599:
            raise ServicesError(f"probe {out['id']}: expect_status must be an HTTP status")
        out["expect_status"] = expect
        if "host_header" in raw:
            if not isinstance(raw["host_header"], str) or not _HOST_HEADER.match(raw["host_header"]):
                raise ServicesError(f"probe {out['id']}: host_header must be a host name")
            out["host_header"] = raw["host_header"]
    return out


def _route(raw, ids) -> dict:
    out = _common(raw, "route", ids)
    check = raw.get("check")
    if not isinstance(check, str) or not _ID.match(check.replace("_", "-")):
        raise ServicesError(f"route {out['id']}: check must name a check")
    out["check"] = check
    out["synthetic"] = _text(raw, "synthetic", f"route {out['id']}")     # how the check keeps away from real text
    args = raw.get("args", {})
    if not isinstance(args, dict) or len(json.dumps(args)) > 2000:
        raise ServicesError(f"route {out['id']}: args must be a small object")
    out["args"] = args
    return out


def parse(doc) -> dict:
    """{"probes": [...], "routes": [...], "required_jobs": [...]} or ServicesError."""
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION:
        raise ServicesError("not a services list (schema_version 1)")
    ids: set = set()
    probes = [_probe(r, ids) for r in doc.get("probes") or []]
    ids = set()
    routes = [_route(r, ids) for r in doc.get("routes") or []]
    required, seen = [], set()
    for raw in doc.get("required_jobs") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not _ID.match(raw["id"]) \
                or not isinstance(raw.get("host"), str) or not _HOST.match(raw["host"]):
            raise ServicesError("required_jobs: each needs an id and a host")
        if raw["id"] in seen:
            raise ServicesError(f"required_jobs {raw['id']}: duplicate id")
        seen.add(raw["id"])
        required.append({"id": raw["id"], "host": raw["host"], "why": _text(raw, "why", f"required_jobs {raw['id']}")})
    return {"probes": probes, "routes": routes, "required_jobs": required}


def load(path) -> dict | None:
    """The parsed list, or None when there is no such file (a host whose tools predate it). Raises ServicesError when
    the file is there but unusable."""
    try:
        doc = json.loads(Path(path).read_text("utf-8"))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ServicesError("the services list cannot be read") from exc
    except ValueError as exc:
        raise ServicesError("the services list is not valid JSON") from exc
    return parse(doc)


def probe_id(probe: dict) -> str:
    return PROBE_PREFIX + probe["id"]


def route_id(route: dict) -> str:
    return ROUTE_PREFIX + route["id"]


def registry_rows(parsed: dict, registered_ids) -> list[dict]:
    """Raw registry rows for the probes, the routes and any required job missing from ``registered_ids``.
    Disabled probes and routes are left out (they are listed in the plan as gaps, not judged)."""
    rows = []
    for p in parsed["probes"]:
        if not p["enabled"]:
            continue
        what = f"container {p['container']} running and healthy" if p["kind"] == "container" \
            else f"{p['url']} answers {p['expect_status']}"
        rows.append({"id": probe_id(p), "name": f"Up: {p['name']}", "host": p["host"],
                     "schedule": {"text": "hourly, with the watchdog (scripts/jobs/service_probes.py)",
                                  "kind": "interval", "every_s": PROBE_EVERY_S},
                     "expected_every_s": PROBE_EVERY_S, "missed_after_s": PROBE_MISSED_S, "stuck_after_s": 900,
                     "grace_s": 1800, "active_from": p["active_from"], "status_file": f"{probe_id(p)}.json",
                     "owner": p["owner"], "runbook": p["runbook"], "healthy": f"liveness probe: {what}"})
    for r in parsed["routes"]:
        if not r["enabled"]:
            continue
        rows.append({"id": route_id(r), "name": f"Works (weekly): {r['name']}", "host": r["host"],
                     "schedule": {"text": "weekly functional check (scripts/jobs/functional_weekly.py)",
                                  "kind": "interval", "every_s": FUNCTIONAL_EVERY_S},
                     "expected_every_s": FUNCTIONAL_EVERY_S, "missed_after_s": FUNCTIONAL_MISSED_S,
                     "stuck_after_s": 3600, "grace_s": 86400, "active_from": r["active_from"],
                     "status_file": f"{route_id(r)}.json", "owner": r["owner"], "runbook": r["runbook"],
                     "healthy": "the last weekly functional check passed, within 8 days"})
    registered = set(registered_ids)
    for q in parsed["required_jobs"]:
        if q["id"] in registered:
            continue
        rows.append({"id": q["id"], "name": f"{q['id']} (expected, but not in the jobs registry)", "host": q["host"],
                     "schedule": {"text": "not scheduled", "kind": "interval", "every_s": 86400},
                     "expected_every_s": 86400, "missed_after_s": 86400, "stuck_after_s": 3600,
                     "evidence": {"kind": "unregistered", "why": q["why"]}, "owner": "robert",
                     "runbook": "config/services.json#required_jobs", "healthy": "registered and running"})
    return rows
