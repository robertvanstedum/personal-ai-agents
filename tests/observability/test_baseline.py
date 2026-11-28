"""WS3 Wave 2 baseline: what leaves the host (§6.4), the series budget, rules, routing, dashboard and the operator
scripts. promtool and amtool run in CI (.github/workflows/observability-config.yml); these tests run anywhere."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CONF = REPO / "config" / "observability"
ALLOY = (CONF / "alloy" / "config.alloy").read_text("utf-8")
NOW = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
TOKEN = "123456789:AAH" + "x" * 32
DEADMAN = "https://hc-ping.com/0f3a2b7c-1d4e-4f5a-9b8c-7d6e5f4a3b2c"


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


meta = _load("check_rules_meta_t", "scripts/observability/check_rules_meta.py")
render = _load("render_t", "scripts/observability/render.py")
exporter = _load("exporter_t2", "scripts/jobs/exporter.py")


# --- a small emulator of the Alloy relabel pipeline (prometheus.relabel "public") ----------------------------------

def _relabel_rules(text: str = ALLOY) -> list[dict]:
    section = text.split('\nprometheus.relabel "public"', 1)[1].split('\nprometheus.remote_write', 1)[0]
    rules = []
    assert section.count("rule {") >= 8
    for block in re.findall(r"rule\s*\{(.*?)\n\s*\}", section, flags=re.S):
        rule = {}
        for key, value in re.findall(r'(\w+)\s*=\s*(\[[^\]]*\]|"[^"]*"|sys\.env\("[A-Z_]+"\))', block):
            if value.startswith("["):
                rule[key] = re.findall(r'"([^"]*)"', value)
            elif value.startswith("sys.env"):
                rule[key] = ("env", re.search(r'"([A-Z_]+)"', value).group(1))
            else:
                rule[key] = value[1:-1]
        rules.append(rule)
    return rules


def relabel(samples: list[dict], env: dict) -> list[dict]:
    out = []
    for labels in samples:
        labels = dict(labels)
        keep = True
        for rule in _relabel_rules():
            action = rule.get("action", "replace")
            regex = re.compile(rule.get("regex", "(.*)"))
            joined = ";".join(labels.get(name, "") for name in rule.get("source_labels", []))
            if action == "keep" and not regex.fullmatch(joined):
                keep = False
            elif action == "drop" and regex.fullmatch(joined):
                keep = False
            elif action == "labelkeep":
                labels = {k: v for k, v in labels.items() if regex.fullmatch(k)}
            elif action == "replace" and regex.fullmatch(joined):
                value = rule.get("replacement", "$1")
                value = env[value[1]] if isinstance(value, tuple) else value
                if value:
                    labels[rule["target_label"]] = value
                else:
                    labels.pop(rule["target_label"], None)
            if not keep:
                break
        if keep:
            out.append({k: v for k, v in labels.items() if not k.startswith("__") or k == "__name__"})
    return out


def _parse_prom(text: str, scrape_labels: dict) -> list[dict]:
    samples = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})? ", line)
        labels = {"__name__": m.group(1), **scrape_labels}
        labels.update(dict(re.findall(r'([a-zA-Z_]+)="([^"]*)"', m.group(3) or "")))
        samples.append(labels)
    return samples


HOST_SCRAPE = {"instance": "ip-10-0-1-23.ec2.internal", "job": "integrations/unix"}
NODE = """\
node_filesystem_avail_bytes{device="/dev/nvme0n1p1",fstype="xfs",mountpoint="/"} 1
node_filesystem_size_bytes{device="/dev/nvme0n1p1",fstype="xfs",mountpoint="/"} 2
node_filesystem_avail_bytes{device="/dev/nvme1n1",fstype="ext4",mountpoint="/home/robert/private-client"} 1
node_filesystem_avail_bytes{device="overlay",fstype="overlay",mountpoint="/var/lib/docker/overlay2/abc/merged"} 1
node_memory_MemAvailable_bytes 1
node_memory_MemTotal_bytes 2
node_load1 0.1
node_load5 0.1
node_load15 0.1
node_cpu_seconds_total{cpu="0",mode="idle"} 1
node_cpu_seconds_total{cpu="0",mode="user"} 1
node_cpu_seconds_total{cpu="1",mode="idle"} 1
node_cpu_seconds_total{cpu="1",mode="iowait"} 1
node_network_receive_bytes_total{device="eth0"} 1
node_uname_info{nodename="ip-10-0-1-23",release="6.1",machine="x86_64"} 1
node_textfile_scrape_error 0
node_textfile_mtime_seconds{file="/var/lib/minimoi-metrics/minimoi.prom"} 1
container_last_seen{name="minimoi-portal",image="ghcr.io/private/portal:abc"} 1
go_goroutines 10
up 1
scrape_samples_scraped 100
"""


def _snapshot(tmp_path) -> str:
    sys.path.insert(0, str(REPO))
    from core.jobs import health, registry, status
    reg = registry.load()
    hdir, jobs = tmp_path / "health", tmp_path / "jobs"
    for host in sorted(set(reg.hosts()) - {"github"}):
        items = [{"id": j.id, "light": "red", "code": "failed", "last_success_at": status.iso(NOW - timedelta(hours=3)),
                  "off_since": status.iso(NOW - timedelta(hours=2))} for j in reg.for_host(host)]
        items.append({"id": "acme-client-billing", "light": "red", "code": "failed"})       # private-looking id
        health.publish(hdir, health.report_name(host), {"schema_version": health.REPORT_VERSION, "host": host,
                                                       "checked_at": status.iso(NOW), "items": items})
    return exporter.build(reg, hdir, {"jobs": str(jobs)}, "ec2", exporter.Aliases.load(), NOW)


def _leaving(tmp_path) -> list[dict]:
    samples = _parse_prom(_snapshot(tmp_path), HOST_SCRAPE) + _parse_prom(NODE, HOST_SCRAPE)
    return relabel(samples, {"MINIMOI_HOST_ALIAS": "ec2"})


def test_only_allow_listed_names_and_labels_leave_the_host(tmp_path):
    out = _leaving(tmp_path)
    keep_names, keep_labels = meta.alloy_keep_names(), meta.alloy_keep_labels()
    assert out
    for labels in out:
        assert keep_names.fullmatch(labels["__name__"]), labels
        assert all(keep_labels.fullmatch(k) for k in labels), labels
        assert labels["instance"] == "ec2" and labels["job"] == "minimoi-host"


def test_private_values_never_leave(tmp_path):
    text = json.dumps(_leaving(tmp_path))
    for private in ("ip-10-0-1-23", "nvme", "/dev/", "robert", "private-client", "overlay", "xfs", "ghcr.io",
                    "minimoi-portal", "acme-client-billing", "eth0", "minimoi.prom", "integrations/unix"):
        assert private not in text, private


def test_host_families_are_scoped(tmp_path):
    out = _leaving(tmp_path)
    fs = [l for l in out if l["__name__"].startswith("node_filesystem_")]
    cpu = [l for l in out if l["__name__"] == "node_cpu_seconds_total"]
    assert {l["mountpoint"] for l in fs} == {"/"} and len(fs) == 2
    assert {l["mode"] for l in cpu} == {"idle"} and len(cpu) == 2
    names = {l["__name__"] for l in out}
    assert not names & {"node_network_receive_bytes_total", "node_uname_info", "go_goroutines", "container_last_seen",
                        "node_textfile_mtime_seconds"}


def test_the_full_set_of_exported_label_keys_is_pinned(tmp_path):
    """§6.4 snapshot: adding a label key anywhere is a reviewed change to this table."""
    shape = {}
    for labels in _leaving(tmp_path):
        shape.setdefault(labels["__name__"], set()).add(tuple(sorted(k for k in labels if k != "__name__")))
    base = ("instance", "job")
    expected = {
        "minimoi_exporter_snapshot_timestamp_seconds": {base},
        "minimoi_exporter_dropped": {base},
        "minimoi_exporter_invalid": {base},
        "minimoi_health_report_timestamp_seconds": {("host",) + base},
        "minimoi_job_light": {("host", "instance", "job", "job_id")},
        "minimoi_job_condition": {("code", "host", "instance", "job", "job_id")},
        "minimoi_job_last_success_timestamp_seconds": {("host", "instance", "job", "job_id")},
        "minimoi_job_off_since_timestamp_seconds": {("host", "instance", "job", "job_id")},
        "minimoi_job_threshold_seconds": {("instance", "job", "job_id", "kind")},
        "node_filesystem_avail_bytes": {("instance", "job", "mountpoint")},
        "node_filesystem_size_bytes": {("instance", "job", "mountpoint")},
        "node_memory_MemAvailable_bytes": {base},
        "node_memory_MemTotal_bytes": {base},
        "node_load1": {base}, "node_load5": {base}, "node_load15": {base},
        "node_cpu_seconds_total": {("cpu", "instance", "job", "mode")},
        "node_textfile_scrape_error": {base},
        "up": {base},
        "scrape_samples_scraped": {base},
    }
    assert {k: shape[k] for k in sorted(shape)} == {k: expected[k] for k in sorted(expected)}


def test_alloy_lets_every_exporter_metric_through():
    keep = meta.alloy_keep_names()
    missing = sorted(m for m in meta.exporter_metrics() if not keep.fullmatch(m))
    assert not missing


def test_alloy_ships_no_logs_or_traces_and_reads_secrets_from_files():
    for forbidden in ("loki.", "otelcol.", "pyroscope.", "faro.", "discovery.docker", "prometheus.exporter.cadvisor"):
        assert forbidden not in ALLOY
    assert 'is_secret = true' in ALLOY and "password = local.file.metrics_token.content" in ALLOY
    assert not re.search(r"glc_|https://[a-z0-9.-]+grafana\.net", ALLOY)        # no token or stack URL in the repo


def test_alloy_container_is_pinned_capped_and_publishes_no_port():
    compose = yaml.safe_load((CONF / "alloy" / "docker-compose.alloy.yml").read_text())
    svc = compose["services"]["alloy"]
    assert re.fullmatch(r"grafana/alloy:v\d+\.\d+\.\d+(@sha256:[0-9a-f]{64})?", svc["image"])
    assert "ports" not in svc and svc["mem_limit"] == "256m" and svc["read_only"] is True
    assert "--server.http.listen-addr=127.0.0.1:12345" in svc["command"]
    assert all(v.endswith(":ro") or v.endswith(":ro,rslave") or v.startswith("alloy-data:") for v in svc["volumes"])


# --- series budget ---------------------------------------------------------------------------------------------

def test_worst_case_series_fit_the_budget(tmp_path):
    sys.path.insert(0, str(REPO))
    from core.jobs import registry
    budget = json.loads((CONF / "series_budget.json").read_text())
    reg = registry.load()
    hosts = sorted(set(reg.hosts()) - {"github"})
    status_jobs = [j for j in reg.for_host("ec2") if j.evidence.get("kind", "status_file") == "status_file" and j.status_file]
    worst = (sum(1 + 4 * len(reg.for_host(h)) for h in hosts)   # report time + light, condition, success, off_since
             + 5 * len(status_jobs)                              # thresholds
             + 4 * len(status_jobs)                              # refusal, work_due, progress time, phase
             + 3)                                                # snapshot time, dropped, invalid
    actual = len(_parse_prom(_snapshot(tmp_path), {}))
    assert sum(4 * len(reg.for_host(h)) for h in hosts) <= actual <= worst                                      # the bound really bounds the exporter
    node = len([l for l in _leaving(tmp_path) if not l["__name__"].startswith("minimoi_")])
    assert node <= budget["node_series_max"]
    assert worst + budget["node_series_max"] <= budget["budget_series"] < budget["free_tier_series"]
    assert budget["scrape_sample_limit"] >= worst + 1000         # room for the host's raw series before relabelling
    assert f"sample_limit    = {budget['scrape_sample_limit']}" in ALLOY


# --- rules -----------------------------------------------------------------------------------------------------

def test_rule_hygiene_passes(capsys):
    assert meta.main() == 0, capsys.readouterr().out


def test_hygiene_catches_a_metric_that_cannot_arrive():
    keep, published = meta.alloy_keep_names(), meta.exporter_metrics()
    assert meta.metric_problems("X", "node_network_receive_bytes_total > 0", keep, published)
    assert meta.metric_problems("X", "minimoi_job_running == 1", keep, published)
    assert not meta.metric_problems("X", "minimoi_job_light == 2", keep, published)


def _rules():
    return {r["alert"]: r for r in meta.load_rules()}


def _route(labels: dict, am: dict) -> tuple[str, list]:
    def matches(matchers):
        for m in matchers:
            key, op, val = re.fullmatch(r'(\w+)(=~|=)"(.*)"', m).groups()
            have = labels.get(key, "")
            if not (re.fullmatch(val, have) if op == "=~" else have == val):
                return False
        return True
    for route in am["route"].get("routes", []):
        if matches(route.get("matchers", [])):
            return route["receiver"], route.get("mute_time_intervals", [])
    return am["route"]["receiver"], []


AM = yaml.safe_load((CONF / "alertmanager.yml").read_text().replace("@@OPS_TELEGRAM_BOT_TOKEN@@", "x")
                    .replace("@@GRAFANA_DEADMAN_URL@@", "https://hc-ping.com/x"))


@pytest.mark.parametrize("name", sorted(_rules()))
def test_every_rule_reaches_the_receiver_its_route_names(name):
    labels = {"alertname": name, **_rules()[name]["labels"]}
    receiver, mutes = _route(labels, AM)
    want = {"page": "ops-telegram", "board": "blackhole", "deadman": "deadman"}[labels["route"]]
    assert receiver == want
    if labels["severity"] == "critical":
        assert mutes == []                                       # red is never held
    if labels["route"] == "page" and labels["severity"] == "warning":
        assert mutes == ["quiet-hours"]


def test_quiet_hours_are_22_to_07_chicago():
    (interval,) = AM["time_intervals"]
    (spec,) = interval["time_intervals"]
    assert interval["name"] == "quiet-hours" and spec["location"] == "America/Chicago"
    assert spec["times"] == [{"start_time": "22:00", "end_time": "24:00"}, {"start_time": "00:00", "end_time": "07:00"}]


def test_job_lights_stay_on_the_board_until_the_cutover():
    """#707 already pages job lights; Grafana paging them too would be two senders for one problem."""
    for name in ("JobRed", "JobYellowForADay", "JobUnknown"):
        assert _rules()[name]["labels"]["route"] == "board"


def test_routing_holds_no_secret():
    raw = (CONF / "alertmanager.yml").read_text()
    assert "@@OPS_TELEGRAM_BOT_TOKEN@@" in raw and "@@GRAFANA_DEADMAN_URL@@" in raw
    assert not re.search(r"\d{6,}:[A-Za-z0-9_-]{30,}", raw) and "hc-ping.com/" not in raw


# --- render.py -------------------------------------------------------------------------------------------------

def test_routing_render_fills_placeholders_into_a_private_file(tmp_path):
    dst = tmp_path / "am.yml"
    assert render.main(["routing", str(CONF / "alertmanager.yml"), str(dst)],
                       env={"OPS_TELEGRAM_BOT_TOKEN": TOKEN, "GRAFANA_DEADMAN_URL": DEADMAN}) == 0
    text = dst.read_text()
    assert TOKEN in text and DEADMAN in text and "@@" not in text
    assert stat.S_IMODE(dst.stat().st_mode) == 0o600
    doc = yaml.safe_load(text)
    assert doc["receivers"][1]["telegram_configs"][0]["bot_token"] == TOKEN


@pytest.mark.parametrize("token,url", [
    ("", DEADMAN),
    (TOKEN + "'\n  evil: 1", DEADMAN),                           # YAML injection
    (TOKEN, "https://evil.example/abc"),
    (TOKEN, DEADMAN + "?x=1"),
])
def test_routing_render_refuses_bad_values_without_echoing_them(tmp_path, capsys, token, url):
    dst = tmp_path / "am.yml"
    assert render.main(["routing", str(CONF / "alertmanager.yml"), str(dst)],
                       env={"OPS_TELEGRAM_BOT_TOKEN": token, "GRAFANA_DEADMAN_URL": url}) == 1
    err = capsys.readouterr().err
    assert not dst.exists() or dst.read_text() == ""
    assert (not token or token[:12] not in err) and "evil" not in err


def test_rules_render_adds_the_namespace(tmp_path):
    dst = tmp_path / "r.yml"
    assert render.main(["rules", str(CONF / "rules" / "minimoi_baseline.yaml"), str(dst)], env={}) == 0
    doc = yaml.safe_load(dst.read_text())
    assert doc["namespace"] == "minimoi-baseline" and len(doc["groups"]) == 3


# --- dashboard -------------------------------------------------------------------------------------------------

def test_dashboard_queries_only_series_that_can_arrive():
    dash = json.loads((CONF / "dashboards" / "platform_overview.json").read_text())
    keep, published = meta.alloy_keep_names(), meta.exporter_metrics()
    exprs = [t["expr"] for p in dash["panels"] for t in p["targets"]]
    assert dash["uid"] == "minimoi-platform-overview" and len(exprs) >= 8
    for expr in exprs:
        assert not meta.metric_problems("dashboard", expr, keep, published), expr
    assert all(p["datasource"]["uid"] == "${datasource}" for p in dash["panels"])


# --- operator scripts, with fake aws and docker ----------------------------------------------------------------

def _fakes(tmp_path, values: dict) -> dict:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    store = tmp_path / "ssm.json"
    store.write_text(json.dumps(values))
    log = tmp_path / "calls.log"
    (bin_ / "aws").write_text(f"""#!{sys.executable}
import json, sys
store = json.load(open({str(store)!r}))
args = sys.argv[1:]
if "describe-parameters" in args:
    name = args[args.index("--parameter-filters") + 1].split("Values=", 1)[1]
    print(1 if name in store else 0)
elif "get-parameter" in args:
    name = args[args.index("--name") + 1]
    if name not in store:
        sys.exit(255)
    print(store[name])
""")
    (bin_ / "docker").write_text(f"""#!{sys.executable}
import os, sys, glob
with open({str(log)!r}, "a") as fh:
    fh.write("ARGV " + " ".join(sys.argv[1:]) + "\\n")
    fh.write("ENVKEYS " + " ".join(sorted(k for k in os.environ if k.startswith("MIMIR_"))) + "\\n")
    args = sys.argv[1:]
    if "-v" in args:
        src = args[args.index("-v") + 1].split(":", 1)[0]
        for f in sorted(glob.glob(src + "/*")):
            fh.write("FILE " + os.path.basename(f) + " " + oct(os.stat(f).st_mode & 0o777) + " " + open(f).read().replace("\\n", "\\\\n") + "\\n")
""")
    for f in bin_.iterdir():
        f.chmod(0o755)
    return {"AWS": str(bin_ / "aws"), "DOCKER": str(bin_ / "docker"), "PYTHON": sys.executable, "log": str(log)}


GC = "/minimoi/production/grafana_cloud"


def test_grafana_apply_routing_keeps_secrets_off_the_command_line(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/alertmanager_url": "https://am.example", f"{GC}/alertmanager_user": "123",
                              f"{GC}/admin_token": "glc_ADMINSECRET", "/minimoi/production/ops_telegram_bot_token": TOKEN,
                              "/minimoi/production/grafana_deadman_url": DEADMAN})
    log = hooks.pop("log")
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/grafana_apply.sh"), "routing"],
                          env={**os.environ, **hooks}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    calls = Path(log).read_text()
    argv = "\n".join(l for l in calls.splitlines() if l.startswith("ARGV"))
    assert "alertmanager load alertmanager.yml telegram.tmpl" in argv
    for secret in (TOKEN, "glc_ADMINSECRET", DEADMAN, "https://am.example"):
        assert secret not in argv and secret not in done.stdout + done.stderr
    assert "ENVKEYS MIMIR_ADDRESS MIMIR_API_KEY MIMIR_TENANT_ID" in calls
    assert re.search(r"FILE alertmanager.yml 0o600 .*" + re.escape(TOKEN), calls)


def test_grafana_apply_rules_syncs_only_our_namespace(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/ruler_url": "https://p.example", f"{GC}/ruler_user": "1",
                              f"{GC}/admin_token": "glc_ADMINSECRET"})
    log = hooks.pop("log")
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/grafana_apply.sh"), "rules"],
                          env={**os.environ, **hooks}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    calls = Path(log).read_text()
    assert "rules sync --rule-files=minimoi_baseline.yaml --namespaces=minimoi-baseline" in calls
    assert "FILE minimoi_baseline.yaml 0o600 namespace: minimoi-baseline" in calls
    assert "glc_ADMINSECRET" not in calls


def test_grafana_apply_check_lists_names_only(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/admin_token": "glc_ADMINSECRET"})
    hooks.pop("log")
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/grafana_apply.sh"), "check"],
                          env={**os.environ, **hooks}, capture_output=True, text=True)
    assert done.returncode == 1 and f"present {GC}/admin_token" in done.stdout
    assert f"missing {GC}/ruler_url" in done.stdout and "glc_" not in done.stdout


def test_install_alloy_writes_private_secret_files_and_starts_compose(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/metrics_url": "https://prom.example/api/prom/push", f"{GC}/metrics_user": "42",
                              f"{GC}/metrics_write_token": "glc_WRITESECRET"})
    log = hooks.pop("log")
    tools = tmp_path / "tools"
    (tools / "config/observability/alloy").mkdir(parents=True)
    for f in ("config.alloy", "docker-compose.alloy.yml"):
        (tools / "config/observability/alloy" / f).write_text((CONF / "alloy" / f).read_text())
    alloy_dir = tmp_path / "alloy"
    env = {**os.environ, **hooks, "MINIMOI_TOOLS": str(tools), "MINIMOI_ALLOY_DIR": str(alloy_dir)}
    script = (REPO / "scripts/observability/install_alloy.sh").read_text().replace("mkdir -p /var/lib/minimoi-metrics", ":")
    (tmp_path / "install.sh").write_text(script)
    done = subprocess.run(["/bin/sh", str(tmp_path / "install.sh"), "ec2", "install"], env=env,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    secrets = alloy_dir / "secrets"
    assert sorted(p.name for p in secrets.iterdir()) == ["metrics_token", "metrics_url", "metrics_user"]
    assert (secrets / "metrics_token").read_text() == "glc_WRITESECRET"           # no trailing newline
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in secrets.iterdir())
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o700
    assert "glc_WRITESECRET" not in done.stdout + done.stderr + Path(log).read_text()
    assert "compose -f docker-compose.alloy.yml -p minimoi-alloy up -d" in Path(log).read_text()


def test_install_alloy_stops_when_a_parameter_is_missing(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/metrics_url": "u"})
    hooks.pop("log")
    tools = tmp_path / "tools"
    (tools / "config/observability/alloy").mkdir(parents=True)
    for f in ("config.alloy", "docker-compose.alloy.yml"):
        (tools / "config/observability/alloy" / f).write_text("x")
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/install_alloy.sh"), "ec2", "install"],
                          env={**os.environ, **hooks, "MINIMOI_TOOLS": str(tools), "MINIMOI_ALLOY_DIR": str(tmp_path / "a")},
                          capture_output=True, text=True)
    assert done.returncode != 0 and "cannot read" in done.stderr


# --- the host side: exporter scheduled and everything shipped -----------------------------------------------------

def test_exporter_runs_every_minute_on_production():
    install = (REPO / "scripts/jobs/install_host_watchdog.sh").read_text()
    assert '"* * * * * root $w ec2 export >> /opt/minimoi/logs/jobs-exporter.log 2>&1"' in install
    assert 'export)' in (REPO / "scripts/jobs/host_watchdog.sh").read_text()


def _entries(name):
    return {e["repo"]: e for e in json.loads((REPO / "config" / name).read_text())["entries"]}


def test_every_operator_file_is_in_the_ops_bundle_and_not_the_main_one():
    ops, main = _entries("host_scripts_ops.json"), _entries("host_scripts.json")
    need = {"scripts/jobs/exporter.py", "config/metrics_public_aliases.json", "config/observability/alloy/config.alloy",
            "config/observability/alloy/docker-compose.alloy.yml", "config/observability/rules/minimoi_baseline.yaml",
            "config/observability/alertmanager.yml", "config/observability/templates/telegram.tmpl",
            "scripts/observability/install_alloy.sh", "scripts/observability/grafana_apply.sh",
            "scripts/observability/render.py"}
    assert need == set(ops) and all(e["ship"] for e in ops.values())
    assert not set(ops) & set(main)                              # one owner per host file
    assert all(e["host"] == "/opt/minimoi/jobs-tools/" + repo for repo, e in ops.items())


def test_the_ops_bundle_stays_well_under_the_ssm_limit(tmp_path):
    import base64
    out = tmp_path / "ops.txz"
    subprocess.run([sys.executable, str(REPO / "scripts/operations/host_script_parity.py"), "bundle", "--config",
                    "config/host_scripts_ops.json", "--commit", "0" * 40, "--out", str(out)], cwd=REPO, check=True,
                   capture_output=True)
    assert len(base64.b64encode(out.read_bytes())) < 60_000


def test_the_minute_line_is_a_no_op_until_the_ops_bundle_is_installed():
    sh = (REPO / "scripts/jobs/host_watchdog.sh").read_text()
    assert '[ -f "$tools/scripts/jobs/exporter.py" ] || exit 0' in sh


def test_the_exporter_writes_its_own_status_for_the_watchdog(tmp_path):
    sys.path.insert(0, str(REPO))
    from core.jobs import registry, status
    job = registry.load().get("jobs-exporter-ec2")
    assert job.status_file == "jobs-exporter-ec2.json" and job.evidence.get("kind", "status_file") == "status_file"
    jobs = tmp_path / "jobs"
    env = {"MINIMOI_JOBS_ROOT": str(jobs), "MINIMOI_JOBS_HOST": "ec2", "MINIMOI_JOBS_HEALTH_DIR": str(tmp_path / "h"),
           "MINIMOI_METRICS_FILE": str(tmp_path / "m" / "minimoi.prom")}
    assert exporter.run(environ=env, now=lambda: NOW) == 0
    doc = status.read_status(jobs, job.status_file, job.id)
    assert doc["state"] == "ok" and doc["exit_code"] == 0 and doc["last_success_at"] == status.iso(NOW)
    (tmp_path / "blocker").write_text("x")                       # the snapshot's folder cannot be created
    env["MINIMOI_METRICS_FILE"] = str(tmp_path / "blocker" / "minimoi.prom")
    assert exporter.run(environ=env, now=lambda: NOW + timedelta(minutes=1), err=open(os.devnull, "w")) == 1
    doc = status.read_status(jobs, job.status_file, job.id)
    assert doc["state"] == "failed" and doc["last_success_at"] == status.iso(NOW)   # the last good run is kept
