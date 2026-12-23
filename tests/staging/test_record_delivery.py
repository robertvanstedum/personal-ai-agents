"""Issue 952: the record a hand promotion leaves, and its trip to production. Fake docker output; no host, no network."""
import ast
import importlib.util
import io
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.jobs import health
from tests.jobs.test_health import job, registry_file, wd

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/staging/record_delivery.py"
spec = importlib.util.spec_from_file_location("record_delivery_t", SCRIPT)
rd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rd)

NEW, OLD = "d" * 40, "b" * 40
SECRET = "never-print-this-value"


def container(name, commit=None, *, env=(), labels=None):
    return {"Name": "/" + name, "Id": "c" * 64, "Image": "sha256:" + "1" * 64,
            "State": {"StartedAt": "2026-12-23T19:29:00.123456789Z"},
            "Config": {"Labels": labels, "Env": [f"SOME_TOKEN={SECRET}", *env,
                                                 *([f"MINIMOI_BUILD_COMMIT={commit}"] if commit else [])]}}


def portal(commit=NEW, url="https://dev.minimoi.ai"):
    return container("minimoi-portal", commit, env=["MINIMOI_ENV=staging", f"BASE_URL={url}"])


@pytest.fixture
def host(tmp_path):
    (tmp_path / "release-status").mkdir()

    def go(rows, *promoted, status="deployed", root=tmp_path):
        def read(*args):
            return "id1\n" if args[0] == "ps" else json.dumps(rows)
        args = [x for n in promoted for x in ("--container", n)]
        return rd.main(["--release", "mm13", "--commit", NEW, "--branch", "claude/mm13-candidate-1223", "--by", "claude-code",
                        "--status", status, "--root", str(root), *args], read=read)
    go.root = tmp_path
    return go


def saved(host):
    return json.loads((host.root / "release-status/staging-delivery.json").read_text())


def test_a_confirmed_promotion_is_written_where_both_readers_look(host, capsys):
    before = os.umask(0o077)
    try:
        code = host([portal(), container("minimoi-curator", labels={"minimoi.staging.release": OLD}), container("other")],
                    "minimoi-portal")
    finally:
        os.umask(before)
    assert code == 0
    doc, folder = saved(host), host.root / "docs/delivery"
    assert doc["confirmed"] is True and doc["commit"] == NEW and doc == json.loads((folder / "DEV.json").read_text())
    assert [(c["name"], c["commit"], c["promoted"]) for c in doc["containers"]] == [
        ("minimoi-portal", NEW, True), ("minimoi-curator", OLD, False)]
    text = (folder / "DEV.md").read_text()
    assert "claude/mm13-candidate-1223" in text and "**Confirmed:**" in text
    assert len((folder / "history.jsonl").read_text().splitlines()) == 1
    for path in (folder / "DEV.md", folder / "history.jsonl", host.root / "release-status/staging-delivery.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err + "".join(p.read_text() for p in host.root.rglob("*") if p.is_file())


@pytest.mark.parametrize("recorded", [OLD, None])
def test_an_image_that_records_another_commit_or_none_leaves_it_the_promoters_statement(host, recorded):
    assert host([portal(), container("minimoi-cos-scheduler", recorded)], "minimoi-portal", "minimoi-cos-scheduler") == 0
    assert saved(host)["confirmed"] is False
    assert "**Not confirmed:**" in (host.root / "docs/delivery/DEV.md").read_text()


def test_a_rollback_is_confirmed_only_when_the_withdrawn_commit_is_gone(host):
    assert host([portal(OLD)], "minimoi-portal", status="rolled_back") == 0 and saved(host)["confirmed"] is True
    assert "rolled back" in (host.root / "docs/delivery/DEV.md").read_text()
    assert host([portal(NEW)], "minimoi-portal", status="rolled_back") == 0 and saved(host)["confirmed"] is False


@pytest.mark.parametrize("rows, promoted", [
    ([portal(url="https://minimoi.ai")], "minimoi-portal"),            # production's portal
    ([], "minimoi-portal"),
    ([portal()], "minimoi-curator")])                                  # named, but not running
def test_the_wrong_host_or_a_container_that_is_not_running_writes_nothing(host, rows, promoted):
    assert host(rows, promoted) == 1
    assert not (host.root / "docs").exists() and not list((host.root / "release-status").iterdir())


def test_productions_folder_is_refused(host):
    assert host([portal()], "minimoi-portal", root="/opt/minimoi") == 1


def test_the_record_travels_in_stagings_health_report_and_nothing_else_does(host, tmp_path):
    host([portal()], "minimoi-portal")
    path = host.root / "release-status/staging-delivery.json"
    path.write_text(json.dumps({**saved(host), "extra": "words that must not travel"}))
    now = datetime(2026, 12, 23, 20, 7, tzinfo=timezone.utc)
    registry = registry_file(tmp_path, job(id="a", host="dev", status_file="a.json"))

    def watch(folder, **kw):
        wd.run(jobs_root=tmp_path / "jobs", host="dev", registry_path=registry, sender=lambda t: "sent", now=lambda: now,
               out=io.StringIO(), err=io.StringIO(), alerts=False, health_dir=folder, **kw)
        return health.read_report(folder, "dev")
    got = watch(tmp_path / "one", delivery=str(path))["delivery"]
    assert got["commit"] == NEW and got["containers"][0]["name"] == "minimoi-portal" and "extra" not in got
    assert "delivery" not in watch(tmp_path / "two")
    path.write_text("not json")
    assert "delivery" not in watch(tmp_path / "three", delivery=str(path))      # a damaged record never stops the report


def test_only_stagings_watchdog_is_given_the_record():
    text = (ROOT / "scripts/jobs/host_watchdog.sh").read_text()
    line = "export MINIMOI_JOBS_DELIVERY=/opt/minimoi-staging/release-status/staging-delivery.json"
    assert text.count(line) == 1
    assert "else" in text.split("MINIMOI_JOBS_HEALTH_PULL=")[1].split(line)[0]


def test_it_runs_on_the_hosts_own_python():
    ast.parse(SCRIPT.read_text(), feature_version=(3, 9))
