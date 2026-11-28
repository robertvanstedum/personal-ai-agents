"""WS3 C3.2 smallest slice: offline registry coverage. The twelve acceptance cases of
OPS_REGISTRY_COVERAGE_BUILD_CONTRACT_v0.1, on synthetic envelopes and bindings (no collector, no command run)."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.jobs import coverage as C
from core.jobs import registry

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
SHA = "a" * 64

ROWS = [
    {"id": "nightly-backup", "name": "Backup", "host": "ec2", "schedule": {"text": "x", "kind": "interval", "every_s": 86400},
     "expected_every_s": 86400, "missed_after_s": 180000, "stuck_after_s": 7200, "status_file": "b.json",
     "owner": "robert", "runbook": "x", "active_from": "2026-11-13T00:00:00Z"},
    {"id": "old-sync", "name": "Old", "host": "ec2", "schedule": {"text": "x", "kind": "interval", "every_s": 3600},
     "expected_every_s": 3600, "missed_after_s": 7200, "stuck_after_s": 600, "status_file": "o.json",
     "owner": "robert", "runbook": "x", "retired": True},
    {"id": "loop-g", "name": "Loop", "host": "ec2", "schedule": {"text": "x", "kind": "interval", "every_s": 3600},
     "expected_every_s": 3600, "missed_after_s": 7200, "stuck_after_s": 600, "owner": "robert", "runbook": "x",
     "evidence": {"kind": "none", "why": "no record"}},
    {"id": "mac-agent", "name": "Mac", "host": "mac", "schedule": {"text": "x", "kind": "interval", "every_s": 7200},
     "expected_every_s": 7200, "missed_after_s": 21600, "stuck_after_s": 600, "status_file": "m.json",
     "owner": "robert", "runbook": "x", "active_from": "2026-11-13T00:00:00Z"},
]
REG = registry.parse({"schema_version": 1, "jobs": ROWS})
SERVICES = C.parse_services({"schema_version": 1, "scope": "selected", "services": [
    {"id": "portal", "host": "ec2", "active": True, "monitoring_ref": "C2 availability"},
    {"id": "vault-ask", "host": "ec2", "active": True}]})


def env(collector, namespace, items, *, host="ec2", status="complete", plane="configured", at=NOW - timedelta(hours=1),
        snap="s1", sha=SHA):
    return {"schema_version": 1, "snapshot_id": snap, "host": host, "environment": "prod", "collector": collector,
            "namespace": namespace, "plane": plane, "observed_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": status,
            "scope": "fixture", "provenance_sha256": sha, "items": items}


def binding(kind, tid, entries, host="ec2", mode="all", environment="prod", plane=None):
    if plane is None:
        plane = "runtime" if entries[0][0] == "docker" else "source" if entries[0][0] == "compose" else "configured"
    return {"kind": kind, "id": tid, "host": host, "mode": mode, "environment": environment, "plane": plane,
            "entries": [{"collector": c, "namespace": n, "native_id": i} for c, n, i in entries]}


def scope_doc(bindings, complete_scopes=(), hosts=("ec2", "mac"), exclude=()):
    return {"schema_version": 1, "targets": bindings,
            "complete_scopes": [{"host": h, "environment": "prod", "collector": c, "namespace": n,
                                 "plane": "runtime" if c == "docker" else "configured"} for h, c, n in complete_scopes],
            "selected_scope": {"hosts": list(hosts), "environment": "prod", "exclude": list(exclude)}}


def run(bindings, envelopes, complete_scopes=(), policy=None, selected=True, **kw):
    """Every row by default (as the code returns them); ``selected=False`` drops the declared scope's unbound rows."""
    targets, scopes, sel = C.parse_bindings(scope_doc(bindings, complete_scopes, **kw), REG, SERVICES)
    rows = C.compare(REG, SERVICES, targets, scopes, [C.parse_envelope(e) for e in envelopes], NOW, policy, sel)
    return rows if selected else [r for r in rows if "unbound" not in r["flags"] and "excluded" not in r["flags"]]


def result(rows, target):
    return next(r for r in rows if r.get("target") == target)


CRON_B = binding("job", "nightly-backup", [("cron", "root", "minimoi:backup-local")])


# 1 ---------------------------------------------------------------------------------------------------------------------
def test_1_exact_complete_match_and_duplicates_do_not_inflate():
    e = env("cron", "root", [{"native_id": "minimoi:backup-local"}, {"native_id": "minimoi:backup-local"}])
    rows = run([CRON_B], [e], selected=False)
    assert result(rows, "job:nightly-backup")["result"] == "registered_observed"
    assert C.parse_envelope(e).duplicates == 1 and len(rows) == 1


# 2 ---------------------------------------------------------------------------------------------------------------------
def test_2_unbound_observation_is_unregistered_only_in_a_complete_binding_scope():
    e = env("cron", "root", [{"native_id": "minimoi:backup-local"}, {"native_id": "minimoi:leitura"}])
    complete = run([CRON_B], [e], complete_scopes=[("ec2", "cron", "root")])
    assert next(r for r in complete if r.get("native") == "minimoi:leitura")["result"] == "observed_unregistered"
    incomplete = run([CRON_B], [e])
    assert next(r for r in incomplete if r.get("native") == "minimoi:leitura")["result"] == "identity_unresolved"


# 3 ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status, expected", [("complete", "registered_not_observed"), ("partial", "observation_unknown"),
                                              ("unavailable", "observation_unknown"), ("invalid", "observation_unknown")])
def test_3_absence_needs_a_complete_comparable_scope(status, expected):
    rows = run([CRON_B], [env("cron", "root", [], status=status)])
    assert result(rows, "job:nightly-backup")["result"] == expected


def test_3_a_missing_namespace_on_a_collected_host_is_unknown_and_an_uncollected_host_out_of_scope():
    rows = run([CRON_B, binding("job", "mac-agent", [("launchd", "gui/501", "com.x.agent")], host="mac")],
               [env("cron", "ec2-user", [])])
    assert result(rows, "job:nightly-backup")["result"] == "observation_unknown"
    assert result(rows, "job:mac-agent")["result"] == "out_of_scope"


# 4 ---------------------------------------------------------------------------------------------------------------------
def test_4_retired_rows_and_no_auto_retirement():
    old = binding("job", "old-sync", [("cron", "root", "minimoi:old-sync")])
    still = run([old, CRON_B], [env("cron", "root", [{"native_id": "minimoi:old-sync"}])])
    assert result(still, "job:old-sync")["result"] == "retired_observed"
    assert result(still, "job:nightly-backup")["result"] == "registered_not_observed"   # active stays active
    gone = run([old], [env("cron", "root", [])])
    assert result(gone, "job:old-sync")["result"] == "retired_not_observed"
    assert not REG.get("nightly-backup").retired                                         # nothing was retired


# 5 ---------------------------------------------------------------------------------------------------------------------
def test_5_the_same_native_label_on_another_host_or_namespace_never_matches():
    b = binding("job", "mac-agent", [("launchd", "gui/501", "com.x.agent")], host="mac")
    other_host = env("launchd", "gui/501", [{"native_id": "com.x.agent"}], host="ec2")
    other_domain = env("launchd", "system", [{"native_id": "com.x.agent"}], host="mac")
    rows = run([b], [other_host, other_domain])
    assert result(rows, "job:mac-agent")["result"] == "observation_unknown"             # gui/501 on mac not collected
    with pytest.raises(C.CoverageInputError):                                            # a cross-host binding is refused
        run([binding("job", "mac-agent", [("launchd", "gui/501", "com.x.agent")], host="ec2")], [])


def test_5_one_native_identity_cannot_be_bound_to_two_targets():
    with pytest.raises(C.CoverageInputError) as exc:
        run([binding("service", "portal", [("docker", "engine", "minimoi-portal")]),
             binding("service", "vault-ask", [("docker", "engine", "minimoi-portal")])], [])
    assert str(exc.value) == "binding_ambiguous"


# 6 ---------------------------------------------------------------------------------------------------------------------
def test_6_unselected_profiles_and_name_only_runtime_attribution():
    portal = binding("service", "portal", [("compose", "minimoi/profile:base", "portal")])
    rows = run([portal], [env("compose", "minimoi/profile:minimoi-1-2", [{"native_id": "portal"}], plane="source")])
    assert result(rows, "service:portal")["result"] == "observation_unknown"            # only another profile collected
    docker = env("docker", "engine", [{"native_id": "minimoi-portal"}, {"native_id": "epic_davinci"}], plane="runtime")
    bound = run([binding("service", "portal", [("docker", "engine", "minimoi-portal")])], [docker])
    assert result(bound, "service:portal")["result"] == "registered_observed"
    assert next(r for r in bound if r.get("native") == "epic_davinci")["result"] == "identity_unresolved"


# 7 ---------------------------------------------------------------------------------------------------------------------
def test_7_a_cron_job_absent_from_docker_is_not_missing_and_an_exited_service_is_observed():
    cron_job = binding("job", "nightly-backup", [("cron", "root", "minimoi:backup-local")])
    rows = run([cron_job], [env("docker", "engine", [], plane="runtime")])
    assert result(rows, "job:nightly-backup")["result"] == "out_of_scope"               # docker says nothing of cron
    exited = env("docker", "engine", [{"native_id": "minimoi-portal", "state": "exited"}], plane="runtime")
    assert result(run([binding("service", "portal", [("docker", "engine", "minimoi-portal")])], [exited]),
                  "service:portal")["result"] == "registered_observed"


# 8 ---------------------------------------------------------------------------------------------------------------------
def test_8_an_unparseable_cron_entry_makes_the_collection_partial():
    e = env("cron", "root", [{"unparseable": True}])
    assert C.parse_envelope(e).status == "partial"
    assert result(run([CRON_B], [e]), "job:nightly-backup")["result"] == "observation_unknown"


# 9 ---------------------------------------------------------------------------------------------------------------------
def test_9_stale_future_and_changed_provenance():
    policy = {"max_age_s": 3600}
    stale = env("cron", "root", [], at=NOW - timedelta(days=2))
    assert result(run([CRON_B], [stale], policy=policy), "job:nightly-backup")["result"] == "observation_unknown"
    hist = run([CRON_B], [stale])                                                        # no policy: historical
    assert result(hist, "job:nightly-backup")["result"] == "registered_not_observed"
    assert "historical" in result(hist, "job:nightly-backup")["flags"]
    future = env("cron", "root", [], at=NOW + timedelta(days=1))
    assert result(run([CRON_B], [future]), "job:nightly-backup")["result"] == "observation_unknown"
    with pytest.raises(C.CoverageInputError) as exc:
        run([CRON_B], [env("cron", "root", []), env("cron", "root", [], sha="b" * 64)])
    assert str(exc.value) == "provenance_changed"


# 10 --------------------------------------------------------------------------------------------------------------------
def test_10_observed_but_uninstrumented_is_not_healthy():
    rows = run([binding("job", "loop-g", [("systemd", "system", "minimoi-loop-g.timer")])],
               [env("systemd", "system", [{"native_id": "minimoi-loop-g.timer"}])])
    r = result(rows, "job:loop-g")
    assert r["result"] == "registered_observed" and "uninstrumented" in r["flags"]


# 11 --------------------------------------------------------------------------------------------------------------------
def test_11_hosts_do_not_mask_each_other_and_all_vs_any_bindings():
    b1 = binding("job", "nightly-backup", [("cron", "root", "minimoi:backup-local")])
    b2 = binding("job", "mac-agent", [("launchd", "gui/501", "com.x.agent")], host="mac")
    rows = run([b1, b2], [env("cron", "root", [{"native_id": "minimoi:backup-local"}]),
                          env("launchd", "gui/501", [], host="mac", status="unavailable")])
    assert result(rows, "job:mac-agent")["result"] == "observation_unknown"
    both = [("cron", "root", "minimoi:backup-local"), ("systemd", "system", "minimoi-backup.timer")]
    envs = [env("cron", "root", [{"native_id": "minimoi:backup-local"}]), env("systemd", "system", [])]
    assert result(run([binding("job", "nightly-backup", both, mode="all")], envs),
                  "job:nightly-backup")["result"] == "registered_not_observed"
    assert result(run([binding("job", "nightly-backup", both, mode="any")], envs),
                  "job:nightly-backup")["result"] == "registered_observed"


# 12 --------------------------------------------------------------------------------------------------------------------
def test_12_private_values_never_reach_public_output(tmp_path):
    secret_items = [{"native_id": "acme-client-merger /home/robert/.ssh AKIAFAKEKEY123"},
                    {"native_id": "minimoi:backup-local"}]
    obs = tmp_path / "o.json"
    obs.write_text(json.dumps(env("cron", "root", secret_items)))
    b = tmp_path / "b.json"
    b.write_text(json.dumps(scope_doc([CRON_B])))
    s = tmp_path / "s.json"
    s.write_text(json.dumps({"schema_version": 1, "services": []}))
    regf = tmp_path / "reg.json"
    regf.write_text(json.dumps({"schema_version": 1, "jobs": ROWS}))
    spec = importlib.util.spec_from_file_location("cov_audit", REPO / "scripts/jobs/coverage_audit.py")
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    import io
    out, err = io.StringIO(), io.StringIO()
    code = audit.run(["--bindings", str(b), "--services", str(s), "--observations", str(obs), "--registry", str(regf),
                      "--private-report", str(tmp_path / "r.json"), "--public-metrics", str(tmp_path / "m.prom")],
                     now=NOW, out=out, err=err)
    public = (tmp_path / "m.prom").read_text() + out.getvalue() + err.getvalue()
    assert code == 0
    for private in ("acme", "merger", ".ssh", "AKIA", "robert", "backup-local", "root"):
        assert private not in public, private
    assert 'minimoi_registry_coverage{evidence="historical",host="ec2",result="registered_observed",source="cron"} 1' in public
    assert 'minimoi_registry_coverage{evidence="historical",host="ec2",result="identity_unresolved",source="cron"} 1' in public
    # a refused input prints a fixed code only
    obs.write_text(json.dumps(dict(env("cron", "root", secret_items), collector="AKIAFAKEKEY123")))
    err = io.StringIO()
    code = audit.run(["--bindings", str(b), "--services", str(s), "--observations", str(obs), "--registry", str(regf),
                      "--private-report", str(tmp_path / "r2.json")], now=NOW, out=io.StringIO(), err=err)
    assert code == 2 and "AKIA" not in err.getvalue() and "envelope_enum" in err.getvalue()


def test_public_counts_drop_unknown_aliases():
    aliases = json.loads((REPO / "config/metrics_public_aliases.json").read_text())
    counts, dropped = C.public_counts([{"host": "secret-box", "source": "cron", "result": "registered_observed",
                                        "evidence": "current"},
                                       {"host": "ec2", "source": "cron", "result": "registered_observed",
                                        "evidence": "current"}], aliases)
    assert dropped == 1 and counts == {("ec2", "cron", "registered_observed", "current"): 1}


def test_the_dated_inventory_import_keeps_its_original_limits(tmp_path):
    """One saved dated inventory (the SSM compact-inventory shape), imported as a partial runtime envelope."""
    sample = {"CommandId": "d9565ef2", "Status": "Success", "StandardOutputContent":
              "OBSERVED_UTC 2026-11-28T07:13:23.861487+00:00\n"
              '{"name": "/minimoi-portal", "state": "running"}\n'
              '{"name": "/epic_davinci", "state": "running"}\n'
              "FLAGS /minimoi-portal {}\n"}
    path = tmp_path / "production-compact-inventory.json"
    path.write_text(json.dumps(sample))
    doc = C.import_docker_compact(path, "ec2", "prod")
    e = C.parse_envelope(doc)
    assert e.status == "partial" and e.observed_at.isoformat().startswith("2026-11-28T07:13:23")
    assert set(e.items) == {"minimoi-portal", "epic_davinci"} and len(doc["provenance_sha256"]) == 64
    targets, scopes, _sel = C.parse_bindings(scope_doc([
        binding("service", "portal", [("docker", "engine", "minimoi-portal")]),
        binding("service", "vault-ask", [("docker", "engine", "minimoi-vault-ask")])]), REG, SERVICES)
    rows = C.compare(REG, SERVICES, targets, scopes, [e], NOW)
    assert result(rows, "service:portal")["result"] == "registered_observed"
    assert result(rows, "service:vault-ask")["result"] == "observation_unknown"          # partial: no absence claim


# ---- Codex C3.2 review (OPS_REGISTRY_COVERAGE_REVIEW_v0.1) -------------------------------------------------------------

def test_review_1_environment_and_plane_are_comparison_identities():
    staging = dict(env("cron", "root", [{"native_id": "minimoi:backup-local"}]), environment="staging", snapshot_id="st")
    source = dict(env("cron", "root", [{"native_id": "minimoi:backup-local"}], plane="source"), snapshot_id="src")
    prod_newer_staging = dict(staging, observed_at=(NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    rows = run([CRON_B], [staging, source, prod_newer_staging])
    r = result(rows, "job:nightly-backup")
    assert r["result"] == "out_of_scope" and (r["environment"], r["plane"]) == ("prod", "configured")
    prod = env("cron", "root", [{"native_id": "minimoi:backup-local"}], snap="p")
    rows = run([CRON_B], [prod, staging, source])                     # no replacement by the other identities
    assert result(rows, "job:nightly-backup")["result"] == "registered_observed"


@pytest.mark.parametrize("status_", ["invalid", "unavailable"])
def test_review_2_invalid_or_unavailable_evidence_establishes_no_positive(status_):
    e = env("cron", "root", [{"native_id": "minimoi:backup-local"}, {"native_id": "unbound"}], status=status_)
    rows = run([CRON_B], [e], complete_scopes=[("ec2", "cron", "root")])
    assert result(rows, "job:nightly-backup")["result"] == "observation_unknown"
    assert not any(r.get("native") == "unbound" for r in rows)


def test_review_2_future_and_stale_evidence_for_unbound_rows():
    future = env("cron", "root", [{"native_id": "unbound"}], at=NOW + timedelta(days=1))
    assert not any(r.get("native") == "unbound" for r in run([CRON_B], [future], complete_scopes=[("ec2", "cron", "root")]))
    stale = env("cron", "root", [{"native_id": "unbound"}], at=NOW - timedelta(days=2))
    rows = run([CRON_B], [stale], complete_scopes=[("ec2", "cron", "root")], policy={"max_age_s": 3600})
    r = next(x for x in rows if x.get("native") == "unbound")
    assert r["result"] == "observed_unregistered" and r["evidence"] == "stale" and "stale" in r["flags"]


def test_review_2_a_partial_positive_is_qualified_and_evidence_is_labelled():
    e = env("cron", "root", [{"native_id": "minimoi:backup-local"}], status="partial")
    r = result(run([CRON_B], [e], policy={"max_age_s": 7200}), "job:nightly-backup")
    assert r["result"] == "registered_observed" and r["evidence"] == "current" and "partial_collection" in r["flags"]
    r = result(run([CRON_B], [e]), "job:nightly-backup")
    assert r["evidence"] == "historical"


def test_review_3_unbound_expectations_in_scope_are_reported_not_hidden():
    rows = run([], [], selected=True, hosts=("ec2",), exclude=("loop-g",))
    by = {r["target"]: r for r in rows}
    assert by["job:nightly-backup"]["result"] == "identity_unresolved" and "unbound" in by["job:nightly-backup"]["flags"]
    assert by["service:portal"]["result"] == "identity_unresolved"
    assert by["job:loop-g"]["result"] == "out_of_scope" and "excluded" in by["job:loop-g"]["flags"]
    assert "retired" in by["job:old-sync"]["flags"]
    assert "job:mac-agent" not in by                                              # another host: not in scope
    partly = run([binding("service", "portal", [("docker", "engine", "minimoi-portal")])], [], selected=True, hosts=("ec2",))
    assert {r["target"] for r in partly if "unbound" in r["flags"]} >= {"service:vault-ask", "job:nightly-backup"}
    assert "service:portal" not in {r["target"] for r in partly if "unbound" in r["flags"]}


def test_review_4_the_saved_report_keeps_its_provenance(tmp_path):
    import io
    obs = tmp_path / "o.json"
    obs.write_text(json.dumps(env("cron", "root", [{"native_id": "minimoi:backup-local"}],
                                  at=datetime(2026, 11, 28, 7, 13, 23, tzinfo=timezone.utc), sha="c" * 64)))
    b = tmp_path / "b.json"
    b.write_text(json.dumps(scope_doc([CRON_B], hosts=("ec2",))))
    s = tmp_path / "s.json"
    s.write_text(json.dumps({"schema_version": 1, "services": []}))
    regf = tmp_path / "reg.json"
    regf.write_text(json.dumps({"schema_version": 1, "jobs": ROWS}))
    spec = importlib.util.spec_from_file_location("cov_audit4", REPO / "scripts/jobs/coverage_audit.py")
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    code = audit.run(["--bindings", str(b), "--services", str(s), "--observations", str(obs), "--registry", str(regf),
                      "--private-report", str(tmp_path / "r.json"), "--max-age-s", "86400"], now=NOW,
                     out=io.StringIO(), err=io.StringIO())
    assert code == 0
    report = json.loads((tmp_path / "r.json").read_text())
    import hashlib
    ev = report["evidence_index"][0]
    assert ev["observed_at"] == "2026-11-28T07:13:23Z" and ev["asserted_provenance_sha256"] == "c" * 64
    assert ev["input_sha256"] == hashlib.sha256(obs.read_bytes()).hexdigest()
    assert (ev["environment"], ev["plane"], ev["status"]) == ("prod", "configured", "complete")
    row = next(r for r in report["rows"] if r.get("target") == "job:nightly-backup")
    assert row["evidence_refs"] == [ev["ref"]]
    assert report["policy"] == {"max_age_s": 86400} and report["selected_scope"]["hosts"] == ["ec2"]
    assert set(report["input_sha256"]) == {"registry", "services", "bindings", "observation_0"}


def test_review_3_no_declared_scope_reports_every_expectation_rather_than_nothing():
    rows = C.compare(REG, SERVICES, [], set(), [], NOW)
    targets = {r["target"] for r in rows}
    assert {"job:nightly-backup", "job:mac-agent", "service:portal", "service:vault-ask"} <= targets
    assert all(r["result"] in ("identity_unresolved",) for r in rows)


def test_scope_a_staging_binding_does_not_cover_a_missing_production_expectation():
    """Codex C3.2 recheck: bound targets were keyed by (kind, id) only."""
    staging_only = binding("job", "nightly-backup", [("cron", "root", "minimoi:backup-local")], environment="staging")
    rows = run([staging_only], [], hosts=("ec2",))
    prod_rows = [r for r in rows if r.get("target") == "job:nightly-backup" and r["environment"] == "prod"]
    assert prod_rows and prod_rows[0]["result"] == "identity_unresolved" and "unbound" in prod_rows[0]["flags"]


def test_scope_an_excluded_bound_target_is_not_evaluated():
    rows = run([CRON_B], [env("cron", "root", [])], hosts=("ec2",), exclude=("nightly-backup",))
    mine = [r for r in rows if r.get("target") == "job:nightly-backup"]
    assert len(mine) == 1 and mine[0]["result"] == "out_of_scope" and "excluded" in mine[0]["flags"]


def test_scope_an_excluded_targets_observed_native_is_not_unregistered():
    """Codex C3.2 recheck v0.3: the excluded target's binding was dropped before the unbound loop."""
    e = env("cron", "root", [{"native_id": "minimoi:backup-local"}])
    rows = run([CRON_B], [e], complete_scopes=[("ec2", "cron", "root")], hosts=("ec2",), exclude=("nightly-backup",))
    assert not any(r.get("native") == "minimoi:backup-local" for r in rows)
    mine = [r for r in rows if r.get("target") == "job:nightly-backup"]
    assert len(mine) == 1 and mine[0]["result"] == "out_of_scope"
