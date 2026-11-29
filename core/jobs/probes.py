"""Liveness probes: is each long-running service up? (the daily layer of Robert's two-layer health checks, 28 Nov 2026)

    run_probes(probes, jobs_root, now, docker=..., http=...) -> {probe id: code}

One status document per probe (``svc-<id>.json`` in the jobs root, the jobs status contract), so the watchdog judges a
probe like any job: ``ok`` green, a failed probe red at once (the hourly production alert, #707), no fresh result for
3 h red (``missed``: the probe run itself stopped). ``last_success_at`` is the last time the service answered, so
"down for 2 days" is measured from there.

A probe is tried up to ``ATTEMPTS`` times, ``RETRY_S`` apart, before it counts as failed: a container restarting for a
deploy is not an outage. Codes (fixed words, never output):

    container   ok | starting (health check still starting: warn) | not_running | unhealthy | missing | docker_unavailable
    http        ok | http_<status> | refused | timeout | unreachable

Standard library only (ships to the hosts' jobs tools). Reads nothing but container state and a status line; never a
response body.
"""
from __future__ import annotations

import secrets
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime

from core.jobs import status

ATTEMPTS = 3
RETRY_S = 10.0
HTTP_TIMEOUT_S = 8.0
DOCKER_TIMEOUT_S = 20.0
OK_CODES = ("ok",)
WARN_CODES = ("starting",)
INSPECT_FORMAT = "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}"


def docker_inspect(name: str, *, run=subprocess.run) -> str:
    """The container's state as a fixed code."""
    try:
        out = run(["docker", "inspect", "-f", INSPECT_FORMAT, name], capture_output=True, text=True,
                  timeout=DOCKER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return "docker_unavailable"
    if out.returncode != 0:
        err = (out.stderr or "").lower()
        return "missing" if "no such" in err else "docker_unavailable"
    state, _, health = (out.stdout or "").strip().partition("|")
    if state != "running":
        return "not_running"
    if health in ("", "healthy"):
        return "ok"
    if health == "starting":
        return "starting"
    return "unhealthy"


def http_get(url: str, expect: int, host_header: str | None = None, *, opener=urllib.request.urlopen) -> str:
    """``ok`` when ``url`` answers ``expect``; otherwise a fixed code. The body is never read past the status."""
    headers = {"User-Agent": "minimoi-probe/1"}
    if host_header:
        headers["Host"] = host_header
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener(request, timeout=HTTP_TIMEOUT_S) as response:        # noqa: S310 - loopback only (services.py)
            code = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ConnectionRefusedError):
            return "refused"
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            return "timeout"
        return "unreachable"
    except TimeoutError:
        return "timeout"
    except (OSError, ValueError):
        return "unreachable"
    return "ok" if code == expect else f"http_{int(code)}"


def probe_once(probe: dict, *, docker=docker_inspect, http=http_get) -> str:
    if probe["kind"] == "container":
        return docker(probe["container"])
    return http(probe["url"], probe["expect_status"], probe.get("host_header"))


def probe(probe_row: dict, *, docker=docker_inspect, http=http_get, sleep=time.sleep,
          attempts: int = ATTEMPTS) -> str:
    """The probe's code after up to ``attempts`` tries; the first ``ok`` wins."""
    code = "unreachable"
    for n in range(max(1, attempts)):
        code = probe_once(probe_row, docker=docker, http=http)
        if code in OK_CODES:
            return code
        if n + 1 < attempts:
            sleep(RETRY_S)
    return code


def write_result(jobs_root, job_id: str, host: str, code: str, started: datetime, finished: datetime) -> dict:
    """The probe's status document. ok: state ok; starting: warn; anything else: failed. ``last_success_at`` carries
    forward from the previous document so a failure keeps when the service last answered."""
    name = f"{job_id}.json"
    previous = status.read_status(jobs_root, name, job_id)
    last = status.parse_time(previous.get("last_success_at")) if previous else None
    state = "ok" if code in OK_CODES else "warn" if code in WARN_CODES else "failed"
    if state in status.COMPLETED:
        last = finished
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    doc = status.build(job_id=job_id, host=host, run_id=run_id, state=state, started_at=started, finished_at=finished,
                       exit_code=0 if state == "ok" else 1, summary=f"probe: {code}", results={"probe": code},
                       last_success_at=last, alert="not_needed")
    status.write_status(jobs_root, name, doc)
    return doc


def run_probes(rows, jobs_root, host: str, *, now, docker=docker_inspect, http=http_get, sleep=time.sleep) -> dict:
    """Probe every enabled row of ``host``; write each result. Returns {svc id: code}."""
    from core.jobs import services as S
    codes = {}
    for row in rows:
        if row["host"] != host or not row["enabled"]:
            continue
        started = now()
        code = probe(row, docker=docker, http=http, sleep=sleep)
        job_id = S.probe_id(row)
        write_result(jobs_root, job_id, host, code, started, now())
        codes[job_id] = code
    return codes
