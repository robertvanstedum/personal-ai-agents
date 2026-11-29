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
gapi = _load("grafana_api_t", "scripts/observability/grafana_api.py")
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


SPEC = json.loads((CONF / "grafana_notifications.json").read_text())


def _route(labels: dict, policies: dict) -> tuple[str, list]:
    """Grafana's first-match routing over object_matchers (no continue in this tree)."""
    def matches(matchers):
        for key, op, val in matchers:
            have = labels.get(key, "")
            ok = {"=": have == val, "!=": have != val, "=~": bool(re.fullmatch(val, have)),
                  "!~": not re.fullmatch(val, have)}[op]
            if not ok:
                return False
        return True
    for route in policies.get("routes", []):
        assert not route.get("continue")
        if matches(route.get("object_matchers", [])):
            return route["receiver"], route.get("mute_time_intervals", [])
    return policies["receiver"], []


@pytest.mark.parametrize("name", sorted(_rules()))
def test_every_rule_reaches_the_receiver_its_route_names(name):
    labels = {"alertname": name, **_rules()[name]["labels"]}
    receiver, mutes = _route(labels, SPEC["policies"])
    if labels["route"] == "deadman":
        assert receiver == "deadman" and mutes == []
    else:
        assert receiver == "ops-telegram"
    if labels["route"] == "board":
        assert mutes == ["board-only"]                           # seen in Grafana, never sent
    elif labels["severity"] == "critical":
        assert mutes == []                                       # red is never held
    elif labels["route"] == "page":
        assert mutes == ["quiet-hours"]


def test_every_receiver_and_mute_timing_the_tree_names_is_defined():
    names = {c["name"] for c in SPEC["contact_points"]}
    timings = {m["name"] for m in SPEC["mute_timings"]}
    routes = [SPEC["policies"]] + SPEC["policies"]["routes"]
    assert {r["receiver"] for r in routes} <= names
    assert {t for r in routes for t in r.get("mute_time_intervals", [])} <= timings


def test_quiet_hours_are_22_to_07_chicago_and_board_only_is_always():
    timings = {m["name"]: m for m in SPEC["mute_timings"]}
    (quiet,) = timings["quiet-hours"]["time_intervals"]
    assert quiet["location"] == "America/Chicago"
    assert quiet["times"] == [{"start_time": "22:00", "end_time": "24:00"}, {"start_time": "00:00", "end_time": "07:00"}]
    (always,) = timings["board-only"]["time_intervals"]
    assert always == {"times": [{"start_time": "00:00", "end_time": "24:00"}]}


def test_job_lights_stay_on_the_board_until_the_cutover():
    """#707 already pages job lights; Grafana paging them too would be two senders for one problem."""
    for name in ("JobRed", "JobYellowForADay", "JobUnknown"):
        assert _rules()[name]["labels"]["route"] == "board"


def test_routing_holds_no_secret():
    raw = (CONF / "grafana_notifications.json").read_text()
    assert "@@OPS_TELEGRAM_BOT_TOKEN@@" in raw and "@@GRAFANA_DEADMAN_URL@@" in raw
    assert not re.search(r"\d{6,}:[A-Za-z0-9_-]{30,}", raw) and "hc-ping.com/" not in raw


def test_rules_json_is_the_yaml_file():
    assert json.loads((CONF / "rules" / "minimoi_baseline.json").read_text()) == \
        yaml.safe_load((CONF / "rules" / "minimoi_baseline.yaml").read_text())


def test_the_telegram_template_is_plain_text_and_defines_its_name():
    text = (CONF / "templates" / "telegram.tmpl").read_text()
    assert '{{ define "minimoi.telegram" }}' in text and "<b>" not in text and "<code>" not in text


# --- render (inside grafana_api.py) ----------------------------------------------------------------------------

ROUTING_ENV = {"OPS_TELEGRAM_BOT_TOKEN": TOKEN, "GRAFANA_DEADMAN_URL": DEADMAN}


def test_routing_render_fills_placeholders_and_reads_the_template():
    spec = gapi.render_spec(ROUTING_ENV)
    cps = {c["name"]: c for c in spec["contact_points"]}
    assert cps["ops-telegram"]["settings"]["bottoken"] == TOKEN and cps["deadman"]["settings"]["url"] == DEADMAN
    assert "@@" not in json.dumps(spec)
    assert spec["templates"][0]["template"].startswith('{{ define "minimoi.telegram" }}')


@pytest.mark.parametrize("token,url", [
    ("", DEADMAN),
    (TOKEN + '", "evil": "1', DEADMAN),                         # injection attempt
    (TOKEN, "https://evil.example/abc"),
    (TOKEN, DEADMAN + "?x=1"),
])
def test_routing_render_refuses_bad_values_without_echoing_them(token, url):
    with pytest.raises(gapi.ApiError) as exc:
        gapi.render_spec({"OPS_TELEGRAM_BOT_TOKEN": token, "GRAFANA_DEADMAN_URL": url})
    assert (not token or token[:12] not in str(exc.value)) and "evil" not in str(exc.value)


# --- grafana_api.py against a fake Grafana ---------------------------------------------------------------------

class FakeGrafana:
    def __init__(self, groups=(), contact_points=(), mute_timings=(), datasources=None, fail=None):
        self.groups = {g: {"name": g} for g in groups}
        self.cps = {c: {"uid": c, "name": c} for c in contact_points}
        self.mts = set(mute_timings)
        self.datasources = datasources if datasources is not None else [
            {"name": "grafanacloud-zestydragonfly854-prom", "uid": "grafanacloud-prom", "type": "prometheus"},
            {"name": "grafanacloud-zestydragonfly854-usage-insights", "uid": "u1", "type": "loki"},
            {"name": "grafanacloud-zestydragonfly854-alert-state-history", "uid": "u2", "type": "loki"}]
        self.fail, self.calls, self.policies, self.dashboards, self.templates = fail, [], None, {}, {}

    def __call__(self, method, url, data, headers):
        assert url.startswith("https://zestydragonfly854.grafana.net/")
        path = url.split(".grafana.net", 1)[1]
        body = json.loads(data) if data else None
        self.calls.append((method, path, headers))
        if self.fail and self.fail in path:
            return 500, b'{"message": "boom with secret glsa_ECHO"}'
        conv = gapi.CONVERT + "/" + gapi.NAMESPACE
        if path == "/api/datasources":
            return 200, json.dumps(self.datasources).encode()
        if path == conv and method == "GET":
            if not self.groups:
                return 404, b""
            return 200, ("minimoi-baseline:\n" + "".join(f"    - name: {g}\n      rules: []\n" for g in self.groups)).encode()
        if path == conv and method == "POST":
            assert headers["X-Grafana-Alerting-Datasource-UID"] == "grafanacloud-prom"
            self.groups[body["name"]] = body
            return 202, b"{}"
        if path.startswith(conv + "/") and method == "DELETE":
            self.groups.pop(path.rsplit("/", 1)[1])
            return 202, b"{}"
        if path == gapi.PROV + "/contact-points" and method == "GET":
            return 200, json.dumps(list(self.cps.values())).encode()
        if path == gapi.PROV + "/contact-points" and method == "POST":
            self.cps[body["uid"]] = body
            return 202, b"{}"
        if path.startswith(gapi.PROV + "/contact-points/") and method == "PUT":
            self.cps[body["uid"]] = body
            return 202, b"{}"
        if path.startswith(gapi.PROV + "/mute-timings/") and method == "GET":
            return (200, b"{}") if path.rsplit("/", 1)[1] in self.mts else (404, b"")
        if path.startswith(gapi.PROV + "/mute-timings") and method in ("POST", "PUT"):
            self.mts.add(body["name"])
            return 201, b"{}"
        if path.startswith(gapi.PROV + "/templates/") and method == "PUT":
            self.templates[path.rsplit("/", 1)[1]] = body["template"]
            return 202, b"{}"
        if path == gapi.PROV + "/policies" and method == "PUT":
            self.policies = body
            return 202, b"{}"
        if path == "/api/dashboards/db" and method == "POST":
            self.dashboards[body["dashboard"]["uid"]] = body
            return 200, b"{}"
        return 404, b""


BASE_ENV = {"GRAFANA_URL": "https://zestydragonfly854.grafana.net", "GRAFANA_TOKEN": "glsa_SECRETTOKEN"}


def _run(fake, mode, env=None):
    import io
    out, err = io.StringIO(), io.StringIO()
    code = gapi.main([mode], env={**BASE_ENV, **(env or {})}, opener=fake, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_rules_import_every_group_into_our_folder_and_delete_only_our_stale_groups():
    fake = FakeGrafana(groups=["minimoi-old", "minimoi-jobs"])
    code, out, err = _run(fake, "rules")
    assert code == 0, err
    assert set(fake.groups) == {"minimoi-monitor", "minimoi-host", "minimoi-jobs"}
    assert all(p.startswith(gapi.CONVERT + "/minimoi-baseline") for m, p, h in fake.calls if "convert" in p)
    assert '"delete": ["minimoi-old"]' in out
    posted = fake.groups["minimoi-monitor"]
    assert [r["alert"] for r in posted["rules"]][0] == "Watchdog"


def test_plan_writes_nothing():
    fake = FakeGrafana(groups=["minimoi-jobs"], contact_points=["minimoi-deadman"])
    code, out, err = _run(fake, "plan", ROUTING_ENV)
    assert code == 0, err
    assert not [c for c in fake.calls if c[0] in ("POST", "PUT", "DELETE")]
    assert '"create": ["minimoi-monitor", "minimoi-host"]' in out
    assert '"ops-telegram": "create"' in out and '"deadman": "update"' in out


def test_routing_provisions_template_contact_points_timings_then_the_tree():
    fake = FakeGrafana(mute_timings=["quiet-hours"])
    code, out, err = _run(fake, "routing", ROUTING_ENV)
    assert code == 0, err
    writes = [(m, p) for m, p, h in fake.calls if m in ("POST", "PUT")]
    assert writes[0][1].endswith("/templates/minimoi.telegram") and writes[-1][1].endswith("/policies")
    assert fake.cps["minimoi-ops-telegram"]["settings"]["bottoken"] == TOKEN
    assert fake.policies == SPEC["policies"] and fake.mts == {"quiet-hours", "board-only"}
    assert TOKEN not in out + err and DEADMAN not in out + err


def test_the_token_goes_only_in_the_authorization_header():
    fake = FakeGrafana()
    _run(fake, "rules")
    assert all(h["Authorization"] == "Bearer glsa_SECRETTOKEN" for m, p, h in fake.calls)
    assert all("glsa_" not in p for m, p, h in fake.calls)


def test_errors_say_the_step_and_status_never_the_body():
    code, out, err = _run(FakeGrafana(fail="/policies"), "routing", ROUTING_ENV)
    assert code == 1 and "notification policies: HTTP 500" in err and "glsa_" not in err + out


def test_the_prometheus_data_source_is_found_or_the_run_stops():
    assert _run(FakeGrafana(), "check")[1].startswith("datasource: grafanacloud-prom")
    two = [{"name": "grafanacloud-a-prom", "uid": "a", "type": "prometheus"},
           {"name": "grafanacloud-b-prom", "uid": "b", "type": "prometheus"}]
    code, out, err = _run(FakeGrafana(datasources=two), "rules")
    assert code == 1 and "found 2" in err
    code, out, err = _run(FakeGrafana(datasources=two), "check", {"MINIMOI_GRAFANA_DS_UID": "b"})
    assert code == 0 and "datasource: b" in out


@pytest.mark.parametrize("url", ["http://zestydragonfly854.grafana.net", "https://evil.example",
                                 "https://zestydragonfly854.grafana.net.evil.example", ""])
def test_only_a_grafana_net_stack_url_is_used(url):
    fake = FakeGrafana()
    code, out, err = _run(fake, "check", {"GRAFANA_URL": url})
    assert code == 1 and fake.calls == []


def test_dashboard_is_loaded_by_uid_with_overwrite():
    fake = FakeGrafana()
    code, out, err = _run(fake, "dashboard")
    assert code == 0 and fake.dashboards["minimoi-platform-overview"]["overwrite"] is True



# --- dashboard -------------------------------------------------------------------------------------------------

def test_dashboard_queries_only_series_that_can_arrive():
    dash = json.loads((CONF / "dashboards" / "platform_overview.json").read_text())
    keep, published = meta.alloy_keep_names(), meta.exporter_metrics()
    exprs = [t["expr"] for p in dash["panels"] for t in p["targets"]]
    assert dash["uid"] == "minimoi-platform-overview" and len(exprs) >= 8
    for expr in exprs:
        assert not meta.metric_problems("dashboard", expr, keep, published), expr
    assert all(p["datasource"]["uid"] == "${datasource}" for p in dash["panels"])


# --- operator scripts, with fake aws, docker and python ----------------------------------------------------------------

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


def _fake_python(tmp_path) -> str:
    log = tmp_path / "py.log"
    fake = tmp_path / "bin" / "fakepy"
    fake.write_text(f"""#!{sys.executable}
import os, sys
with open({str(log)!r}, "a") as fh:
    fh.write("ARGV " + " ".join(sys.argv[1:]) + "\\n")
    for k in ("GRAFANA_URL", "GRAFANA_TOKEN", "OPS_TELEGRAM_BOT_TOKEN", "GRAFANA_DEADMAN_URL"):
        fh.write(k + "=" + os.environ.get(k, "<unset>") + "\\n")
""")
    fake.chmod(0o755)
    return str(fake)


SSM_ALL = {f"{GC}/grafana_url": "https://zestydragonfly854.grafana.net", f"{GC}/grafana_sa_token": "glsa_SECRETTOKEN",
           "/minimoi/production/ops_telegram_bot_token": TOKEN, "/minimoi/production/grafana_deadman_url": DEADMAN}


@pytest.mark.parametrize("mode,routing", [("routing", True), ("plan", True), ("rules", False), ("dashboard", False)])
def test_grafana_apply_passes_values_only_through_the_environment(tmp_path, mode, routing):
    hooks = _fakes(tmp_path, SSM_ALL)
    hooks.pop("log")
    hooks["PYTHON"] = _fake_python(tmp_path)
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/grafana_apply.sh"), mode],
                          env={**os.environ, **hooks}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    log = (tmp_path / "py.log").read_text()
    argv = [l for l in log.splitlines() if l.startswith("ARGV")]
    assert argv == [f"ARGV -I -B {REPO}/scripts/observability/grafana_api.py {mode}"]
    assert "GRAFANA_TOKEN=glsa_SECRETTOKEN" in log
    assert (f"OPS_TELEGRAM_BOT_TOKEN={TOKEN}" in log) == routing
    for secret in ("glsa_SECRETTOKEN", TOKEN, DEADMAN):
        assert secret not in done.stdout + done.stderr


def test_grafana_apply_check_lists_names_only_and_stops_when_missing(tmp_path):
    hooks = _fakes(tmp_path, {f"{GC}/grafana_sa_token": "glsa_SECRETTOKEN"})
    hooks.pop("log")
    hooks["PYTHON"] = _fake_python(tmp_path)
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/observability/grafana_apply.sh"), "check"],
                          env={**os.environ, **hooks}, capture_output=True, text=True)
    assert done.returncode == 1 and f"present {GC}/grafana_sa_token" in done.stdout
    assert f"missing {GC}/grafana_url" in done.stdout and "glsa_" not in done.stdout
    assert not (tmp_path / "py.log").exists()


def test_the_old_ruler_and_alertmanager_parameters_are_not_needed():
    text = (REPO / "scripts/observability/grafana_apply.sh").read_text()
    for gone in ("ruler_url", "ruler_user", "alertmanager_url", "alertmanager_user", "admin_token", "mimirtool"):
        assert gone not in text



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


def test_every_operator_file_ships_in_the_host_scripts_bundle():
    """One bundle, so every deploy ships and parity-checks the operator files. #715 split it into two SSM commands:
    the exporter and its alias list go with the jobs tools (part 2), the Grafana files with part 1."""
    main = _entries("host_scripts.json")
    need = {"scripts/jobs/exporter.py", "config/metrics_public_aliases.json", "config/observability/alloy/config.alloy",
            "config/observability/alloy/docker-compose.alloy.yml", "config/observability/rules/minimoi_baseline.json",
            "config/observability/dashboards/platform_overview.json", "config/observability/grafana_notifications.json",
            "config/observability/templates/telegram.tmpl", "scripts/observability/install_alloy.sh",
            "scripts/observability/grafana_apply.sh", "scripts/observability/grafana_api.py"}
    assert need <= set(main)
    for repo in need:
        e = main[repo]
        assert e["ship"] and e["host"] == "/opt/minimoi/jobs-tools/" + repo
        assert e.get("part", 1) == (2 if repo in {"scripts/jobs/exporter.py", "config/metrics_public_aliases.json"} else 1)
    assert not (REPO / "config" / "host_scripts_ops.json").exists()


@pytest.mark.parametrize("part", ["1", "2"])
def test_each_part_stays_under_the_ssm_limit_with_headroom(tmp_path, part):
    import base64
    out = tmp_path / f"part{part}.txz"
    subprocess.run([sys.executable, str(REPO / "scripts/operations/host_script_parity.py"), "bundle", "--config",
                    "config/host_scripts.json", "--part", part, "--commit", "0" * 40, "--out", str(out)], cwd=REPO,
                   check=True, capture_output=True)
    assert len(base64.b64encode(out.read_bytes())) < 85_000


def test_the_minute_line_is_a_no_op_until_part_2_is_installed():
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
