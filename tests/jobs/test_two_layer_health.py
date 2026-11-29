"""The two-layer health checks (28 Nov 2026): hourly liveness probes, a weekly functional run, red for a required job that
is not registered, both layers in health-<host>.json and on MC's health block, alerts through the #707 path.
Temp folders, fake docker / HTTP, an injected clock."""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.jobs import health, probes, registry, services, status

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)          # a Monday, 11:00 Chicago
H = timedelta(hours=1)


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = load("watchdog_2l", "scripts/jobs/watchdog.py")
sp = load("service_probes_2l", "scripts/jobs/service_probes.py")
fw = load("functional_weekly_2l", "scripts/jobs/functional_weekly.py")


class Sender:
    def __init__(self):
        self.sent = []

    def __call__(self, text):
        self.sent.append(text)
        return "sent"


def config_dir(tmp_path, mutate=None, registry_mutate=None):
    """A copy of the shipped registry and services list, optionally changed."""
    d = tmp_path / "config"
    d.mkdir(exist_ok=True)
    reg = json.loads((REPO / "config" / "scheduled_jobs.json").read_text())
    svc = json.loads((REPO / "config" / "services.json").read_text())
    if registry_mutate:
        registry_mutate(reg)
    if mutate:
        mutate(svc)
    (d / "scheduled_jobs.json").write_text(json.dumps(reg))
    (d / "services.json").write_text(json.dumps(svc))
    return d / "scheduled_jobs.json"


# ── the shipped lists ────────────────────────────────────────────────────────────────────────────────────────────────

def test_shipped_services_list_parses_and_every_route_has_a_check():
    parsed = services.load(REPO / "config" / "services.json")
    assert {r["check"] for r in parsed["routes"]} <= set(fw.CHECKS)
    routes = {r["route"] for r in parsed["routes"]}
    for wanted in ("chat-vault", "mc-vault", "curator", "mein-deutsch", "meu-portuguese", "cos-chat", "mc-chat",
                   "guildhall"):
        assert wanted in routes, wanted
    probed = {p["container"] for p in parsed["probes"] if p["kind"] == "container"}
    for wanted in ("minimoi-curator", "minimoi-german", "minimoi-portuguese", "minimoi-cos-bot", "minimoi-portal",
                   "minimoi-vault-ask", "minimoi-vault-ask-mc", "minimoi-vault-embedder", "minimoi-guildhall-cos",
                   "minimoi-guildhall-mc", "minimoi-records", "minimoi-mc-agent", "minimoi-mc-relay"):
        assert wanted in probed, wanted
    for r in parsed["routes"]:
        assert r["synthetic"]                          # every route says how it keeps away from real text


def test_every_required_job_is_registered_and_active():
    reg = registry.load(services=False)
    for q in services.load(REPO / "config" / "services.json")["required_jobs"]:
        job = reg.get(q["id"])
        assert job is not None and not job.retired and job.host == q["host"], q["id"]
    assert not [j for j in registry.load().jobs if j.evidence["kind"] == "unregistered"]


def test_load_merges_probes_and_routes_and_parse_alone_does_not():
    merged = registry.load()
    assert merged.get("svc-vault-ask").status_file == "svc-vault-ask.json"
    assert merged.get("fn-chat-vault").missed_after_s == 8 * 86400
    assert registry.load(services=False).get("svc-vault-ask") is None


def test_a_broken_services_list_is_a_registry_error(tmp_path):
    path = config_dir(tmp_path, mutate=lambda s: s["probes"].append({"id": "x"}))
    with pytest.raises(registry.RegistryError):
        registry.load(path)


# ── missing from the registry reads red, never silent ────────────────────────────────────────────────────────────────

def test_a_required_job_missing_from_the_registry_is_red_and_alerted_once_then_recovers(tmp_path):
    drop = lambda reg: reg.update(jobs=[j for j in reg["jobs"] if j["id"] != "canary-emit"])   # noqa: E731
    path = config_dir(tmp_path, registry_mutate=drop)
    reg = registry.load(path)
    job = reg.get("canary-emit")
    assert job.evidence["kind"] == "unregistered"
    report = health.host_report(reg, "mac", {"jobs": str(tmp_path / "jobs")}, NOW)
    item = next(i for i in report["items"] if i["id"] == "canary-emit")
    assert item["light"] == "red" and item["code"] == "not_registered"
    assert health.severity(item) == health.NEEDS_ACTION
    s = Sender()
    jobs = tmp_path / "jobs"
    wd.run(jobs_root=jobs, host="mac", registry_path=path, sender=s, now=lambda: NOW, out=io.StringIO())
    assert [t for t in s.sent if "canary-emit" in t] == ["minimoi job canary-emit on mac: expected, but not in the jobs registry (no run)"]
    wd.run(jobs_root=jobs, host="mac", registry_path=path, sender=s, now=lambda: NOW + H, out=io.StringIO())
    assert len([t for t in s.sent if "canary-emit" in t]) == 1                     # told once
    # registered and run: recovered
    good = config_dir(tmp_path)
    job = registry.load(good).get("canary-emit")
    run = status.start_run(jobs, job, "r1", NOW + 2 * H)
    status.finish_run(jobs, job, run, state="ok", now=NOW + 2 * H, exit_code=0, summary="ok", results={}, next_due_by=None)
    wd.run(jobs_root=jobs, host="mac", registry_path=good, sender=s, now=lambda: NOW + 3 * H, out=io.StringIO())
    assert s.sent[-1] == "minimoi job canary-emit on mac: recovered, now ok"


# ── the daily layer: liveness probes ─────────────────────────────────────────────────────────────────────────────────

class FakeRun:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


@pytest.mark.parametrize("rc,out,err,code", [
    (0, "running|healthy\n", "", "ok"), (0, "running|\n", "", "ok"), (0, "running|unhealthy", "", "unhealthy"),
    (0, "running|starting", "", "starting"), (0, "exited|", "", "not_running"),
    (1, "", "Error: No such object: x", "missing"), (1, "", "Cannot connect to the Docker daemon", "docker_unavailable")])
def test_container_probe_codes(rc, out, err, code):
    assert probes.docker_inspect("x", run=lambda *a, **k: FakeRun(rc, out, err)) == code


def test_http_probe_codes():
    import urllib.error

    class Resp:
        def __init__(self, s):
            self.status = s

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    assert probes.http_get("http://127.0.0.1:1/health", 200, opener=lambda r, timeout: Resp(200)) == "ok"
    assert probes.http_get("http://127.0.0.1:1/health", 200, opener=lambda r, timeout: Resp(204)) == "http_204"

    def refused(r, timeout):
        raise urllib.error.URLError(ConnectionRefusedError())
    assert probes.http_get("http://127.0.0.1:1/health", 200, opener=refused) == "refused"


def test_a_probe_retries_before_it_fails():
    seen = iter(["not_running", "ok"])
    row = {"kind": "container", "container": "c"}
    assert probes.probe(row, docker=lambda name: next(seen), sleep=lambda s: None) == "ok"
    assert probes.probe(row, docker=lambda name: "unhealthy", sleep=lambda s: None) == "unhealthy"


def test_probe_run_writes_one_status_per_service_and_the_watchdog_alerts_red_then_recovery(tmp_path):
    path = config_dir(tmp_path)
    jobs = tmp_path / "jobs"
    down = {"minimoi-vault-ask-mc"}
    docker = lambda name: "not_running" if name in down else "ok"                 # noqa: E731
    http = lambda url, expect, host=None: "ok"                                     # noqa: E731
    out = io.StringIO()
    assert sp.run(jobs_root=jobs, host="ec2", registry_path=path, now=lambda: NOW, out=out, docker=docker, http=http,
                  sleep=lambda s: None) == 0
    own = status.read_status(jobs, "service-probes.json", "service-probes")
    assert own["state"] == "warn" and own["results"]["svc-vault-ask-mc"] == "not_running"
    doc = status.read_status(jobs, "svc-vault-ask-mc.json", "svc-vault-ask-mc")
    assert doc["state"] == "failed" and doc["summary"] == "probe: not_running"
    assert status.read_status(jobs, "svc-vault-ask.json", "svc-vault-ask")["state"] == "ok"
    s = Sender()
    wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=s, now=lambda: NOW, out=io.StringIO())
    assert any(t.startswith("minimoi job svc-vault-ask-mc on ec2: last run failed") for t in s.sent)
    report = health.read_report(jobs, "ec2")
    assert report["layers"]["liveness"]["down"] == ["vault-ask-mc"]
    down.clear()
    sp.run(jobs_root=jobs, host="ec2", registry_path=path, now=lambda: NOW + H, out=io.StringIO(), docker=docker,
           http=http, sleep=lambda s: None)
    wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=s, now=lambda: NOW + H, out=io.StringIO())
    assert "minimoi job svc-vault-ask-mc on ec2: recovered, now ok" in s.sent


def test_probe_results_that_stop_arriving_go_red(tmp_path):
    path = config_dir(tmp_path)
    jobs = tmp_path / "jobs"
    sp.run(jobs_root=jobs, host="ec2", registry_path=path, now=lambda: NOW, out=io.StringIO(),
           docker=lambda n: "ok", http=lambda *a: "ok", sleep=lambda s: None)
    reg = registry.load(path)
    later = health.host_report(reg, "ec2", {"jobs": str(jobs)}, NOW + 4 * H)
    item = next(i for i in later["items"] if i["id"] == "svc-curator")
    assert item["light"] == "red" and item["code"] == "missed"


# ── the weekly layer: functional checks ──────────────────────────────────────────────────────────────────────────────

def test_due_on_monday_afternoon_utc_once_a_week_and_catches_up_when_overdue():
    monday = datetime(2026, 12, 14, 16, 30, tzinfo=timezone.utc)
    assert fw.due(None, monday)
    assert not fw.due(None, monday.replace(hour=15))
    assert not fw.due(None, monday + timedelta(days=1))
    assert not fw.due({"started_at": status.iso(monday)}, monday + 2 * H)
    assert fw.due({"started_at": status.iso(monday - timedelta(days=7))}, monday)
    assert fw.due({"started_at": status.iso(monday - timedelta(days=9))}, monday + timedelta(days=2))


class FakeCtx:
    """docker exec and loopback HTTP answered from tables; records what was asked."""
    calls: list = []
    execs: dict = {}
    https: dict = {}
    files: dict = {}

    def __init__(self, now):
        self.now = now

    def exec(self, container, argv, timeout, env_from=()):
        FakeCtx.calls.append((container, argv))
        return FakeCtx.execs.get(container, (125, "", "Error: No such container"))

    def http(self, url):
        FakeCtx.calls.append(("http", url))
        for prefix, answer in FakeCtx.https.items():
            if url.startswith(prefix):
                return answer
        return 0, None

    def read(self, path):
        return FakeCtx.files.get(path)


def all_pass(now):
    ok = lambda code: (0, json.dumps({"result": "pass", "code": code}) + "\n", "")   # noqa: E731
    FakeCtx.calls = []
    FakeCtx.execs = {"minimoi-vault-ask": ok("found_keyword_and_meaning"), "minimoi-vault-ask-mc": ok("meaning_labelled_and_filtered"),
                     "minimoi-cos-scheduler": ok("reply"), "minimoi-mc-relay": ok("reply"),
                     "minimoi-guildhall-mc": ok("worker_alive_records_answer"),
                     "minimoi-guildhall-cos": ok("worker_alive_records_answer")}
    FakeCtx.https = {"http://127.0.0.1:8766/api/briefing": (200, {"x": 1}),
                     "http://127.0.0.1:8767/health": (200, {"service": "german"}),
                     "http://127.0.0.1:8767/api/personas": (200, [{"id": 1}]),
                     "http://127.0.0.1:8770/health": (200, {"service": "portuguese"}),
                     "http://127.0.0.1:8770/api/pt/leitura-category?category=noticias": (200, {"articles": [1]})}
    FakeCtx.files = {fw.CURATOR_LATEST: [{"briefing_date": now.strftime("%Y-%m-%d")}]}


def run_weekly(tmp_path, path, now, force=False):
    return fw.run(jobs_root=tmp_path / "jobs", host="ec2", registry_path=path, force=force, now=lambda: now,
                  out=io.StringIO(), ctx_factory=FakeCtx)


def test_weekly_run_writes_pass_fail_skip_per_route_and_red_is_alerted(tmp_path):
    path = config_dir(tmp_path)
    all_pass(NOW)
    FakeCtx.execs["minimoi-mc-relay"] = (0, '{"result": "fail", "code": "http_502"}\n', "")
    FakeCtx.execs["minimoi-vault-ask-mc"] = (1, "", "/usr/bin/python: No module named core.memory_ask.route_check")
    assert run_weekly(tmp_path, path, NOW) == 0
    jobs = tmp_path / "jobs"
    read = lambda rid: status.read_status(jobs, f"fn-{rid}.json", f"fn-{rid}")      # noqa: E731
    assert read("chat-vault")["state"] == "ok" and read("chat-vault")["results"]["code"] == "found_keyword_and_meaning"
    assert read("mc-chat")["state"] == "failed" and read("mc-chat")["summary"] == "fail: http_502"
    assert read("mc-vault")["state"] == "warn" and read("mc-vault")["results"]["code"] == "check_not_deployed"
    assert read("curator")["state"] == "ok" and read("meu-portuguese")["state"] == "ok"
    own = status.read_status(jobs, "functional-weekly.json", "functional-weekly")
    assert own["state"] == "warn" and own["results"]["mc-chat"] == "fail"
    s = Sender()
    wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=s, now=lambda: NOW + H, out=io.StringIO())
    assert any(t.startswith("minimoi job fn-mc-chat on ec2: last run failed") for t in s.sent)
    layers = health.read_report(jobs, "ec2")["layers"]["functional"]
    assert layers["mc-chat"]["result"] == "fail" and layers["chat-vault"]["result"] == "pass"
    assert layers["mc-vault"]["result"] == "skip"
    assert run_weekly(tmp_path, path, NOW + 2 * H) == 0                             # not due again within the week
    assert status.read_status(jobs, "functional-weekly.json", "functional-weekly")["started_at"] == status.iso(NOW)


def test_a_stale_or_missing_weekly_result_is_red_on_the_board(tmp_path):
    path = config_dir(tmp_path)
    all_pass(NOW)
    run_weekly(tmp_path, path, NOW)
    jobs = tmp_path / "jobs"
    reg = registry.load(path)
    later = NOW + timedelta(days=9)
    report = health.host_report(reg, "ec2", {"jobs": str(jobs)}, later)
    item = next(i for i in report["items"] if i["id"] == "fn-cos-chat")
    assert item["light"] == "red" and item["code"] == "missed"
    assert report["layers"]["functional"]["cos-chat"]["result"] == "stale"
    assert report["layers"]["functional"]["cos-chat"]["age_s"] == 9 * 86400
    # never run at all, long after active_from: red as well
    empty = health.host_report(reg, "ec2", {"jobs": str(tmp_path / "nothing")}, later)
    assert next(i for i in empty["items"] if i["id"] == "fn-cos-chat")["code"] == "never_ran"
    assert empty["layers"]["functional"]["cos-chat"]["result"] == "missing"


def test_the_checks_use_only_synthetic_prompts_and_never_the_portal_or_a_history(tmp_path):
    assert fw.MARK in fw.PROMPT
    assert "probe-health:weekly" in fw._COS_TURN and "cos-agent-a:18789/v1/chat/completions" in fw._COS_TURN
    assert "guild-mc:health-probe" in fw._MC_TURN and "8790/v1/chat/completions" in fw._MC_TURN
    assert ":8769/chat" not in fw._COS_TURN and "/api/mc/" not in fw._MC_TURN       # never the history-writing paths
    path = config_dir(tmp_path)
    all_pass(NOW)
    run_weekly(tmp_path, path, NOW)
    for container, argv in [c for c in FakeCtx.calls if c[0] != "http"]:
        joined = " ".join(argv)
        assert "route_check" in joined or fw.MARK in joined or "rooms-worker" in joined
    assert all(url.startswith("http://127.0.0.1:") for kind, url in FakeCtx.calls if kind == "http")
    canary_args = next(argv for c, argv in FakeCtx.calls if c == "minimoi-vault-ask" and "canary" in argv)
    days = canary_args[canary_args.index("--days") + 1].split(",")
    assert days[0] == (NOW - timedelta(days=1)).strftime("%Y-%m-%d")              # day 2 looks for day 1's canary


def test_a_curator_without_a_fresh_briefing_fails():
    ctx = FakeCtx(NOW)
    all_pass(NOW)
    FakeCtx.files = {fw.CURATOR_LATEST: [{"briefing_date": (NOW - timedelta(days=3)).strftime("%Y-%m-%d")}]}
    assert fw.check_curator(ctx, {}) == ("fail", "briefing_stale")
    FakeCtx.files = {}
    assert fw.check_curator(ctx, {}) == ("fail", "no_briefing")


# ── visibility: MC's health block shows both layers ─────────────────────────────────────────────────────────────────

def test_mc_health_block_shows_liveness_and_each_weekly_route_with_its_age(tmp_path):
    from minimoi_portal.guild_ui import jobs_health
    path = config_dir(tmp_path)
    all_pass(NOW)
    FakeCtx.execs["minimoi-mc-relay"] = (0, '{"result": "fail", "code": "http_502"}\n', "")
    run_weekly(tmp_path, path, NOW)
    jobs = tmp_path / "jobs"
    sp.run(jobs_root=jobs, host="ec2", registry_path=path, now=lambda: NOW + 2 * H, out=io.StringIO(),
           docker=lambda n: "unhealthy" if n == "minimoi-vault-embedder" else "ok", http=lambda *a: "ok",
           sleep=lambda s: None)
    board = tmp_path / "board"
    wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=Sender(), now=lambda: NOW + 2 * H, out=io.StringIO(),
           health_dir=board)
    text = jobs_health.block("robert", environ={"MINIMOI_MC_JOBS_HEALTH_OWNER": "robert"}, now=NOW + 2 * H,
                             root=board, registry_loader=lambda: registry.load(path))
    assert "Up (ec2):" in text and "down: vault-embedder" in text
    assert "Weekly functional check (ec2" in text and "mc-chat FAIL" in text and "chat-vault pass (2 h ago)" in text
    items = health.daily_items({"ec2": health.read_report(board, "ec2")}, NOW + 2 * H)
    red = next(i for i in items if i["id"] == "fn-mc-chat")                         # the red route is also a problem item
    assert red["severity"] == health.NEEDS_ACTION
