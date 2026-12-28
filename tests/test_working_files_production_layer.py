"""Working files on production (issue 977; specs/working-files-read-977.md, section 21): the opt-in compose layer.

The layer is on the host only once working files is switched on. These cases hold what it may reach and that a
later release keeps it.
"""
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LAYER = "docker-compose.working-files.yml"
TOOL_SERVICES = {"portal", "cos-scheduler"}


def _compose(name):
    return yaml.safe_load((ROOT / name).read_text())


def test_only_the_two_tool_services_receive_the_copy_and_the_register_read_only():
    layer = _compose(LAYER)
    assert set(layer["services"]) == TOOL_SERVICES
    for name, service in layer["services"].items():
        mounts = {m["target"]: m for m in service["volumes"]}
        assert set(mounts) == {"/app/runtime/working-files", "/run/secrets/working-files/registry.json"}, name
        for mount in mounts.values():
            assert mount["type"] == "bind" and mount["read_only"] is True, name
            assert mount["bind"]["create_host_path"] is False, name            # a missing one stops the start
        assert mounts["/app/runtime/working-files"]["source"].endswith("/working-files/replica")
        assert mounts["/run/secrets/working-files/registry.json"]["source"].endswith("/working-files/secrets/registry.json")


def test_the_consent_and_the_secrets_folder_reach_no_service():
    text = (ROOT / LAYER).read_text()
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "oauth" not in body and "app_key" not in body
    for service in _compose(LAYER)["services"].values():
        for mount in service["volumes"]:
            assert not mount["source"].endswith("/secrets") and not mount["source"].endswith("/secrets/")


def test_the_switch_is_off_unless_the_host_sets_it_and_every_setting_the_lookup_reads_is_named():
    from core.shared_files import host_inject, host_working
    layer = _compose(LAYER)
    for name, service in layer["services"].items():
        env = service["environment"]
        assert env[host_working.FLAG] == "${MINIMOI_WORKING_VIEW:-0}", name
        assert env[host_working.ROOT_ENV] == "/app/runtime/working-files", name
        assert env[host_working.REGISTRY_ENV] == "/run/secrets/working-files/registry.json", name
        assert env[host_inject.JOURNAL_ENV].endswith("/working-files-journal/calls.sqlite"), name
        assert host_inject.FLAG not in env, name                              # the synthetic lookup stays staging's
    assert host_working.PRINCIPAL_ENV not in layer["services"]["portal"]["environment"]
    assert layer["services"]["cos-scheduler"]["environment"][host_working.PRINCIPAL_ENV] == "${MINIMOI_WORKING_VIEW_COS_PRINCIPAL:-}"


def test_each_journal_sits_in_a_folder_its_service_already_writes():
    base, layer = _compose("docker-compose.prod.yml"), _compose(LAYER)
    for name in TOOL_SERVICES:
        journal = layer["services"][name]["environment"]["MINIMOI_PLANNING_JOURNAL"]
        writable = []
        for volume in base["services"][name]["volumes"]:
            if isinstance(volume, str):
                parts = re.sub(r"\$\{[^}]*\}", "", volume).split(":")
                if len(parts) == 2 or parts[2] != "ro":
                    writable.append(parts[1])
        assert any(journal.startswith(target + "/") for target in writable), name


def test_production_s_own_file_is_unchanged_without_the_layer():
    text = (ROOT / "docker-compose.prod.yml").read_text()
    assert "WORKING_VIEW" not in text and "working-files" not in text


def test_a_switched_on_layer_survives_future_releases():
    for path in ("scripts/operations/deploy_scoped_release.sh", "scripts/deploy.sh"):
        script = (ROOT / path).read_text()
        inclusion = 'if [[ -f "$WORKING_FILES_LAYER" ]]; then\n  COMPOSE+=(-f "$WORKING_FILES_LAYER")\nfi'
        assert "WORKING_FILES_LAYER=/opt/minimoi/docker-compose.working-files.yml" in script and inclusion in script, path
        assert script.index(inclusion) < script.index('"${COMPOSE[@]}" config -q'), path
        assert script.index(inclusion) < script.index('"${COMPOSE[@]}" pull'), path


def test_operations_lists_the_production_copy_job():
    jobs = {job["id"]: job for job in json.loads((ROOT / "config/scheduled_jobs.json").read_text())["jobs"]}
    dev, prod = jobs["working-files-sync-dev"], jobs["working-files-sync"]
    assert prod["host"] == "ec2" and prod["evidence"]["path"] == "/opt/minimoi/working-files/replica/status.json"
    for key in ("schedule", "expected_every_s", "missed_after_s", "stuck_after_s", "defined_in", "runbook"):
        assert prod[key] == dev[key], key


def test_a_release_puts_the_worker_script_on_the_production_host():
    entries = {e["repo"]: e for e in json.loads((ROOT / "config/host_scripts.json").read_text())["entries"]}
    worker = entries["scripts/operations/working_files_worker.sh"]
    assert worker["ship"] is True and worker["mode"] == "0755"
    assert worker["host"] == "/opt/minimoi/scripts/working_files_worker.sh"        # where `install ec2` also puts it
    assert "scripts/operations/working_files_consent_put.sh" not in entries       # the owner's, on the workstation
