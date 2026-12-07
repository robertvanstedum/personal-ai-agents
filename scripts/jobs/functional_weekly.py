#!/usr/bin/env python3
"""The weekly functional check: does every route actually work, end to end? (job ``functional-weekly``, production)

    python3 scripts/jobs/functional_weekly.py            run when due (Mondays from 16:00 UTC, once a week)
    python3 scripts/jobs/functional_weekly.py --force    run now

Robert, 28 Nov 2026: a daily check that everything is up (``service_probes.py`` plus the watchdog), and a weekly check that
it functionally works. The release lead: the daily layer catches "stopped", the weekly one "ran but wrong".

Run from ``host_watchdog.sh ec2 watch`` every hour, after the probes and before the watchdog; it does nothing unless a
week has passed since its last run and it is Monday after 16:00 UTC (10:00 Chicago), so it needs no cron line of its own.
Day 1 of the chat -> Vault check is the Mac's ``canary-emit`` (Sunday 12:00 Chicago); this is day 2, after the Mac's
overnight sync and production's apply.

For each enabled route of this host in ``config/services.json`` it runs the route's check and writes one status document,
``fn-<route>.json`` in the jobs root: pass -> ``ok``, fail -> ``failed`` (red: alerted within the hour through the
production path, #707, and repeated daily while open), skip -> ``warn`` (the check could not run, e.g. its code is not
deployed yet; yellow, which escalates after 24 h). A result older than 8 days, or none after ``active_from``, is red.

**Synthetic data only, and never mixed with real conversation text.** No check writes into a conversation store:
* chat -> Vault and MC's search read the indexes through ``core.memory_ask.route_check`` inside the Ask containers,
  which calls the search procedure directly (no Ask query-log line) and prints counts and codes only;
* CoS chat talks to CoS Agent A's model endpoint directly, as session user ``probe-health:weekly``, so no CoS history
  (and so no Vault export) is written; MC chat talks to the relay as ``guild-mc:health-probe``, never through the
  portal, so no MC conversation exists for the Vault export to read;
* every prompt starts with ``[minimoi-synthetic-probe]`` and asks for one fixed word; the reply is checked for being
  non-empty and is never stored or printed;
* the domain apps and Records are asked with GETs only.

Never any content in what it writes: route ids, fixed codes, counts, times. Standard library only (host python3).

Exit codes: 0 done or not due (whatever the routes' results); 1 the services list is unusable; 2 status not writable.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.jobs import registry, services, status  # noqa: E402

JOB_ID = "functional-weekly"
PASS, FAIL, SKIP = "pass", "fail", "skip"
STATE_FOR = {PASS: "ok", FAIL: "failed", SKIP: "warn"}
DUE_WEEKDAY, DUE_HOUR_UTC = 0, 16          # Monday, 16:00 UTC (10:00 Chicago in winter, 11:00 in summer)
MIN_GAP_S = 6 * 86400
EXEC_TIMEOUT_S = 180
MARK = "[minimoi-synthetic-probe]"
PROMPT = f"{MARK} Weekly health check. Reply with the single word pong. Use no tools."
CURATOR_LATEST = "/opt/minimoi/data/curator/curator_latest.json"
NOT_DEPLOYED = ("No module named", "ModuleNotFoundError")


# ── how a check reaches things (injectable for tests) ────────────────────────────────────────────────────────────────

def docker_exec(container: str, argv: list, timeout: float = EXEC_TIMEOUT_S, env_from: tuple = ()) -> tuple[int, str, str]:
    """``(returncode, stdout, stderr)`` of ``docker exec``; 125-127 for docker itself failing."""
    cmd = ["docker", "exec"]
    for name in env_from:
        cmd += ["-e", name]
    try:
        out = subprocess.run([*cmd, container, *argv], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError:
        return 127, "", "docker_unavailable"
    return out.returncode, out.stdout or "", out.stderr or ""


def http_json(url: str, timeout: float = 20.0) -> tuple[int, object]:
    request = urllib.request.Request(url, headers={"User-Agent": "minimoi-functional/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:     # noqa: S310 - loopback URLs only
            raw = response.read(2_000_000)
            code = response.status
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None
    try:
        return code, json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return code, None


def read_json_file(path: str):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return None


class Context:
    def __init__(self, now: datetime, *, exec_=docker_exec, http=http_json, read=read_json_file):
        self.now, self.exec, self.http, self.read = now, exec_, http, read


def _last_json(stdout: str) -> dict | None:
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return doc
    return None


def _from_container(ctx, container, argv, env_from=()) -> tuple[str, str]:
    rc, out, err = ctx.exec(container, argv, EXEC_TIMEOUT_S, env_from)
    if rc == 124:
        return FAIL, "timeout"
    if any(m in err for m in NOT_DEPLOYED) and "route_check" in err:
        return SKIP, "check_not_deployed"           # the image predates core/memory_ask/route_check.py
    if rc in (125, 126, 127):
        return FAIL, "container_unavailable"
    doc = _last_json(out)
    if not doc or doc.get("result") not in (PASS, FAIL, SKIP):
        return FAIL, "no_verdict"
    code = str(doc.get("code") or "unknown")
    return doc["result"], code


# ── the checks, one per route kind ───────────────────────────────────────────────────────────────────────────────────

def check_vault_canary(ctx, args) -> tuple[str, str]:
    """chat -> Vault: this week's canary, emitted on the Mac, found in production by keyword and by meaning."""
    days = [(ctx.now - timedelta(days=n)).strftime("%Y-%m-%d") for n in (1, 2, 3, 0)]
    return _from_container(ctx, args.get("container", "minimoi-vault-ask"), [
        "python", "-m", "core.memory_ask.route_check", "canary", "--days", ",".join(days),
        "--shelf-root", "/vault/current/shelf", "--index", args.get("index", "/vault/current/index/memory.sqlite")])


def check_mc_vault(ctx, args) -> tuple[str, str]:
    """MC's minimoi_vault_search index: meaning-labelled hits, built with the expected access rules."""
    argv = ["python", "-m", "core.memory_ask.route_check", "mc", "--shelf-root", "/vault/current/shelf",
            "--index", args.get("index", "/vault-mc/index/memory-mc.sqlite")]
    if args.get("expect_digest"):
        argv += ["--expect-digest", args["expect_digest"]]
    return _from_container(ctx, args.get("container", "minimoi-vault-ask-mc"), argv)


def check_embedder(ctx, args) -> tuple[str, str]:
    return _from_container(ctx, args.get("container", "minimoi-vault-ask"),
                           ["python", "-m", "core.memory_ask.route_check", "embedder"])


def check_curator(ctx, args) -> tuple[str, str]:
    """Curator: a briefing dated today or yesterday (UTC; the daily run fires 12:00-20:00 UTC) and the briefing API answers."""
    latest = ctx.read(args.get("latest", CURATOR_LATEST))
    first = latest[0] if isinstance(latest, list) and latest and isinstance(latest[0], dict) else None
    day = str((first or {}).get("briefing_date") or "")[:10]
    fresh = {(ctx.now - timedelta(days=n)).strftime("%Y-%m-%d") for n in (0, 1)}
    if day not in fresh:
        return FAIL, "briefing_stale" if day else "no_briefing"
    code, body = ctx.http(args.get("url", "http://127.0.0.1:8766/api/briefing"))
    if code != 200 or body is None:
        return FAIL, f"briefing_api_{code}"
    return PASS, "briefing_fresh_and_served"


def check_german(ctx, args) -> tuple[str, str]:
    code, body = ctx.http("http://127.0.0.1:8767/health")
    if code != 200 or not isinstance(body, dict) or body.get("service") != "german":
        return FAIL, f"health_{code}"
    code, body = ctx.http("http://127.0.0.1:8767/api/personas")
    if code != 200 or not body:
        return FAIL, f"personas_{code}" if code != 200 else "personas_empty"
    return PASS, "personas_served"


def check_portuguese(ctx, args) -> tuple[str, str]:
    """Meu Portuguese: the reading list answers from Postgres (an empty answer can hide a database error, so at least
    one of the source categories must have articles)."""
    code, body = ctx.http("http://127.0.0.1:8770/health")
    if code != 200 or not isinstance(body, dict) or body.get("service") != "portuguese":
        return FAIL, f"health_{code}"
    for category in args.get("categories", ("noticias", "cotidiano", "cultura", "rio")):
        code, body = ctx.http(f"http://127.0.0.1:8770/api/pt/leitura-category?category={category}")
        if code == 200 and isinstance(body, dict) and body.get("articles"):
            return PASS, "articles_served"
    return FAIL, "no_articles"


_COS_TURN = (
    "import json,os,urllib.request\n"
    "t=os.environ.get('COS_AGENT_RUNTIME_TOKEN','')\n"
    "b=json.dumps({'model':'openclaw/cos-agent-a','user':'probe-health:weekly','stream':False,"
    "'messages':[{'role':'user','content':%r}]}).encode()\n"
    "r=urllib.request.Request('http://cos-agent-a:18789/v1/chat/completions',data=b,method='POST',"
    "headers={'Content-Type':'application/json','Authorization':'Bearer '+t})\n"
    "try:\n"
    " s=urllib.request.urlopen(r,timeout=150);d=json.load(s);ok=bool(d['choices'][0]['message']['content'].strip())\n"
    " print(json.dumps({'result':'pass' if ok else 'fail','code':'reply' if ok else 'empty_reply'}))\n"
    "except urllib.error.HTTPError as e:\n"
    " print(json.dumps({'result':'fail','code':'http_%%d'%%e.code}))\n"
    "except Exception as e:\n"
    " print(json.dumps({'result':'fail','code':'unreachable'}))\n"
) % PROMPT


def check_cos_chat(ctx, args) -> tuple[str, str]:
    """CoS chat: one synthetic turn to CoS Agent A's model endpoint (no scheduler, so no CoS history and no Vault export)."""
    if not args.get("turn", True):
        return SKIP, "turn_disabled"
    return _from_container(ctx, args.get("container", "minimoi-cos-scheduler"), ["python", "-c", _COS_TURN])


_MC_TURN = (
    "const t=process.env.MC_RELAY_TOKEN||'';"
    "fetch('http://127.0.0.1:8790/v1/chat/completions',{method:'POST',headers:{'content-type':'application/json',"
    "authorization:'Bearer '+t},body:JSON.stringify({model:'openclaw/mc-chat',user:'guild-mc:health-probe',stream:false,"
    "messages:[{role:'user',content:%s}]}),signal:AbortSignal.timeout(150000)})"
    ".then(async r=>{if(r.status!==200){console.log(JSON.stringify({result:'fail',code:'http_'+r.status}));return}"
    "const d=await r.json();const c=((d.choices||[])[0]||{}).message||{};const ok=!!String(c.content||'').trim();"
    "console.log(JSON.stringify({result:ok?'pass':'fail',code:ok?'reply':'empty_reply'}))})"
    ".catch(()=>console.log(JSON.stringify({result:'fail',code:'unreachable'})))"
) % json.dumps(PROMPT)


def check_mc_chat(ctx, args) -> tuple[str, str]:
    """MC chat: one synthetic turn through the relay to the MC agent (never the portal, so no MC conversation exists)."""
    if not args.get("turn", True):
        return SKIP, "turn_disabled"
    return _from_container(ctx, args.get("container", "minimoi-mc-relay"), ["node", "-e", _MC_TURN])


_GUILDHALL = (
    "import json,os,time,urllib.request\n"
    "from datetime import datetime,timezone\n"
    "try:\n"
    " a=open('/tmp/rooms-worker/alive').read().strip().replace('Z','+00:00')\n"
    " age=(datetime.now(timezone.utc)-datetime.fromisoformat(a)).total_seconds()\n"
    "except Exception:\n"
    " age=None\n"
    "if age is None or age>900:\n"
    " print(json.dumps({'result':'fail','code':'worker_heartbeat_stale'}));raise SystemExit\n"
    "tok=open(%r).read().strip()\n"
    "r=urllib.request.Request(os.environ.get('RECORDS_URL','http://minimoi-records:18880')+'/api/v1/hosted-teammates',"
    "headers={'Authorization':'Bearer '+tok})\n"
    "try:\n"
    " s=urllib.request.urlopen(r,timeout=30);json.load(s)\n"
    " print(json.dumps({'result':'pass','code':'worker_alive_records_answer'}))\n"
    "except urllib.error.HTTPError as e:\n"
    " print(json.dumps({'result':'fail','code':'records_http_%%d'%%e.code}))\n"
    "except Exception:\n"
    " print(json.dumps({'result':'fail','code':'records_unreachable'}))\n"
)


def check_guildhall_records(ctx, args) -> tuple[str, str]:
    """Guildhall and Records: each Guildhall worker is looping, and Records answers its read-only housekeeping call."""
    seats = args.get("seats", [["minimoi-guildhall-mc", "/run/secrets/guildhall-mc/rooms-worker.token"],
                               ["minimoi-guildhall-cos", "/run/secrets/guildhall-cos/rooms-worker-cos.token"]])
    for container, token in seats:
        result, code = _from_container(ctx, container, ["python", "-c", _GUILDHALL % token])
        if result != PASS:
            return result, code
    return PASS, "worker_alive_records_answer"


CHECKS = {"vault_canary": check_vault_canary, "mc_vault": check_mc_vault, "embedder": check_embedder,
          "curator": check_curator, "german": check_german, "portuguese": check_portuguese,
          "cos_chat": check_cos_chat, "mc_chat": check_mc_chat, "guildhall_records": check_guildhall_records}


# ── the run ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def due(previous: dict | None, now: datetime) -> bool:
    """Monday from 16:00 UTC, and no run started in the last 6 days (so a missed Monday runs the next hour it can)."""
    last = status.parse_time((previous or {}).get("started_at"))
    if last is not None and (now - last).total_seconds() < MIN_GAP_S:
        return False
    if last is not None and (now - last).total_seconds() >= 8 * 86400:
        return True                                     # overdue: catch up at once rather than wait for Monday
    return now.weekday() == DUE_WEEKDAY and now.hour >= DUE_HOUR_UTC


def write_route(jobs_root, route: dict, result: str, code: str, started, finished) -> dict:
    job_id = services.route_id(route)
    name = f"{job_id}.json"
    previous = status.read_status(jobs_root, name, job_id)
    last = status.parse_time(previous.get("last_success_at")) if previous else None
    state = STATE_FOR[result]
    if result == PASS:
        last = finished
    code = code if status._CODE.match(code or "") else "unknown"
    doc = status.build(job_id=job_id, host=route["host"], run_id=f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}",
                       state=state, started_at=started, finished_at=finished, exit_code=0 if result == PASS else 1,
                       summary=f"{result}: {code}"[:120], results={"result": result, "code": code},
                       last_success_at=last, alert="not_needed")
    status.write_status(jobs_root, name, doc)
    return doc


def run_routes(routes, jobs_root, host, *, now, ctx_factory=Context) -> dict:
    out = {}
    for route in routes:
        if route["host"] != host or not route["enabled"]:
            continue
        started = now()
        fn = CHECKS.get(route["check"])
        if fn is None:
            result, code = SKIP, "unknown_check"
        else:
            try:
                result, code = fn(ctx_factory(started), route.get("args") or {})
            except Exception as exc:                    # noqa: BLE001 - a fixed code, never the message
                result, code = FAIL, f"exception_{type(exc).__name__.lower()}"[:40]
        write_route(jobs_root, route, result, code, started, now())
        out[route["id"]] = result
    return out


def _own(reg, host):
    job = reg.get(JOB_ID) if reg else None
    return job or registry.parse({"schema_version": 1, "jobs": [{
        "id": JOB_ID, "name": "Weekly functional check", "host": host,
        "schedule": {"text": "weekly", "kind": "interval", "every_s": 604800},
        "expected_every_s": 604800, "missed_after_s": 691200, "stuck_after_s": 3600,
        "status_file": f"{JOB_ID}.json", "owner": "robert", "runbook": "config/services.json"}]}).jobs[0]


def run(*, jobs_root, host="ec2", registry_path=None, force=False, now=lambda: datetime.now(timezone.utc),
        out=sys.stdout, err=sys.stderr, ctx_factory=Context) -> int:
    started = now()
    reg_path = Path(registry_path) if registry_path else registry.DEFAULT_PATH
    try:
        reg = registry.load(reg_path, services=False)
    except registry.RegistryError:
        reg = None
    own = _own(reg, host)
    previous = status.read_status(jobs_root, own.status_file, own.id)
    if not force and not due(previous, started):
        print(f"{JOB_ID} not due", file=out)
        return 0
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    try:
        running = status.start_run(jobs_root, own, run_id, started)
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the status file ({type(exc).__name__})", file=err)
        return 2
    try:
        parsed = services.load(services.path_beside(reg_path))
        if parsed is None:
            raise services.ServicesError("missing")
        results = run_routes(parsed["routes"], jobs_root, host, now=now, ctx_factory=ctx_factory)
        failed = sum(1 for r in results.values() if r == FAIL)
        skipped = sum(1 for r in results.values() if r == SKIP)
        outcome, code = ("ok" if not failed and not skipped else "warn"), 0
        summary = f"{len(results)} routes: {len(results) - failed - skipped} pass, {failed} fail, {skipped} skip"
    except services.ServicesError:
        outcome, code, summary, results = "failed", 1, "services list unusable", {"services": "unusable"}
    except Exception as exc:                            # noqa: BLE001
        outcome, code, summary = "failed", 1, "functional run could not finish"
        results = {"run": f"exception_{type(exc).__name__.lower()}"[:40]}
    try:
        status.finish_run(jobs_root, own, running, state=outcome, now=now(), exit_code=code, summary=summary,
                          results=dict(list(results.items())[:status.RESULTS_MAX]), next_due_by=None,
                          alert="not_needed")
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the final status ({type(exc).__name__})", file=err)
        return 2
    print(f"{JOB_ID} {outcome} {summary}", file=out)
    return code


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(os.environ.get("MINIMOI_JOBS_ROOT") or "~/minimoi-staging/data/jobs").expanduser()
    return run(jobs_root=root, host=os.environ.get("MINIMOI_JOBS_HOST") or "ec2",
               registry_path=os.environ.get("MINIMOI_JOBS_REGISTRY") or None, force="--force" in argv)


if __name__ == "__main__":
    sys.exit(main())
