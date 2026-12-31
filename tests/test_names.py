"""The list of names: lookups refuse unknowns; host settings that disagree are refused."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import names

REPO = Path(__file__).resolve().parents[1]


def test_listed_names_are_accepted():
    assert names.require_caller_kind("person") == "person"
    assert names.require_seat("grok") == "grok"
    assert names.require_seat("grok-build") == "grok-build"
    assert names.require_seat("apprentice") == "apprentice"
    assert names.require_seat("ea") == "ea"
    assert names.require_principal("robert") == "robert"
    assert names.require_environment("staging") == "staging"
    assert names.require_installation("production") == "production"
    assert names.require_domain("german") == "german"
    assert names.require_kind("act")["code"] == "act-"
    assert names.require_kind("act-")["code"] == "act-"


def test_unknown_names_are_refused():
    with pytest.raises(names.UnknownName) as e:
        names.require_seat("not-a-seat")
    assert e.value.code == "unknown_seat"
    with pytest.raises(names.UnknownName):
        names.require_environment("live")
    with pytest.raises(names.UnknownName):
        names.require_kind("src")


def test_old_spelling_is_read_and_not_a_seat():
    assert names.read_old_spelling("owner:robert") == {"seat": "owner", "principal": "robert"}
    with pytest.raises(names.UnknownName):
        names.require_seat("owner:robert")
    with pytest.raises(names.UnknownName):
        names.read_old_spelling("owner")


def test_dev_has_no_invented_thread_name():
    assert names.thread_name("production", "prod") == "production"
    assert names.thread_name("production", "staging") == "staging"
    assert names.thread_name("production", "dev") is None


def test_installation_settings_that_agree_are_accepted():
    assert names.check_installation_settings(
        minimoi_installation="production",
        minimoi_installation_id="production",
        seats_installation="production",
        environment="prod",
        work_threads="production",
    ) == "production"
    # The three settings need not be the same word: seats hold the thread namespace.
    assert names.check_installation_settings(
        minimoi_installation="production",
        seats_installation="staging",
        environment="staging",
    ) == "production"


def test_installation_settings_that_disagree_are_refused():
    with pytest.raises(names.SettingsDisagree) as e:
        names.check_installation_settings(
            minimoi_installation="production",
            minimoi_installation_id="other-place",
            seats_installation="production",
        )
    assert e.value.code == "settings_disagree"
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings(
            minimoi_installation="not-listed",
            seats_installation="not-listed",
        )
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings(
            minimoi_installation="production",
            seats_installation="production",
            environment="staging",
            work_threads="production",
        )
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings()
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings(
            minimoi_installation="production",
            environment="dev",
            work_threads="production",
        )


@pytest.mark.parametrize("installation", ["production", None])
def test_conflicting_thread_namespaces_are_refused(installation):
    kwargs = {}
    if installation is not None:
        kwargs["minimoi_installation"] = installation
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings(
            seats_installation="staging", work_threads="production", **kwargs
        )
    with pytest.raises(names.SettingsDisagree):
        names.check_installation_settings(
            seats_installation="production", work_threads="staging", **kwargs
        )


@pytest.mark.parametrize("installation", ["production", None])
def test_consistent_thread_namespaces_without_environment_are_accepted(installation):
    kwargs = {}
    if installation is not None:
        kwargs["minimoi_installation"] = installation
    assert names.check_installation_settings(
        seats_installation="staging", work_threads="staging", **kwargs
    ) == "production"


def test_difference_report_reads_real_declarations():
    rows = names.differences()
    text = names.format_differences(rows)
    connection = [r for r in rows if r["path"] == "core/agent_requests/connection.py" and r.get("declaration") == "AGENT_NAMES"]
    assert connection and connection[0]["extra"] == []
    assert "owner" in connection[0]["missing"]
    assert "grok" in connection[0]["missing"]
    service_env = [r for r in rows if r["path"] == "core/mc_tools/service.py" and r["category"] == "environments"]
    assert not service_env or "staging" not in service_env[0]["missing"]
    service_agents = [r for r in rows if r["path"] == "core/mc_tools/service.py" and r.get("declaration") == "allowed_agents"]
    assert service_agents and "mc-chat" in service_agents[0]["extra"]
    auth_env = [r for r in rows if r["path"] == "core/domain_api/auth.py" and r["category"] == "environments"]
    assert not auth_env or "staging" not in auth_env[0]["missing"]
    envelope_env = [r for r in rows if r["path"] == "core/mc_delegation_runner/envelope.py" and r["category"] == "environments"]
    assert envelope_env and "staging" in envelope_env[0]["missing"]
    store_env = [r for r in rows if r["path"] == "core/mc_delegation_dispatcher/store.py" and r["category"] == "environments"]
    assert store_env and "staging" in store_env[0]["missing"]
    proposals = [r for r in rows if r["path"] == "core/mc_tools/proposals.py" and r.get("declaration") == "AGENT_NAMES"]
    assert proposals and "mc-chat" in proposals[0]["extra"] and "cos-agent-a" in proposals[0]["extra"]
    host_env = [r for r in rows if r["path"] == "core/mc_delegation_runner/host.py" and r["category"] == "environments"]
    assert host_env and "staging" in host_env[0]["missing"]
    binding_env = [r for r in rows if r["path"] == "core/mc_tools/binding.py" and r["category"] == "environments"]
    assert not binding_env or "staging" not in binding_env[0]["missing"]
    publisher_env = [r for r in rows if r["path"] == "core/agent_publisher/contracts.py" and r["category"] == "environments"]
    assert publisher_env and "staging" in publisher_env[0]["missing"]
    assert "core/agent_requests/connection.py" in text
    assert any(r.get("kind") == "summary" and "skipped" in (r.get("note") or "") for r in rows)


def test_difference_report_fixture_finds_unfamiliar_seat_and_missing_environment(tmp_path):
    conn = tmp_path / "core/agent_requests"
    conn.mkdir(parents=True)
    (conn / "connection.py").write_text(
        'AGENT_NAMES = {"claude-code": "Claude Code", "future-seat": "Future"}\n'
        'note = "owner"\n',
        encoding="utf-8",
    )
    tools = tmp_path / "core/mc_tools"
    tools.mkdir(parents=True)
    (tools / "service.py").write_text(
        "class ToolService:\n"
        "    def __init__(self, *, environment, allowed_agents=('mc-chat',)):\n"
        "        if environment not in ('dev', 'prod'):\n"
        "            raise ValueError('tool_service_config_invalid')\n",
        encoding="utf-8",
    )
    rows = names.differences(root=tmp_path)
    text = names.format_differences(rows)
    connection = next(r for r in rows if r["path"] == "core/agent_requests/connection.py" and r.get("declaration") == "AGENT_NAMES")
    assert "future-seat" in connection["extra"]
    assert "owner" in connection["missing"]
    assert "owner" not in connection["extra"]
    service_env = next(r for r in rows if r["path"] == "core/mc_tools/service.py" and r["category"] == "environments")
    assert "staging" in service_env["missing"]
    service_agents = next(r for r in rows if r["path"] == "core/mc_tools/service.py" and r.get("declaration") == "allowed_agents")
    assert "mc-chat" in service_agents["extra"]
    missing = [r for r in rows if r["kind"] == "missing_path"]
    assert missing
    assert "missing: path not in this tree" in text


def test_difference_report_get_form_out_of_list_and_malformed_sibling(tmp_path):
    store = tmp_path / "core/mc_delegation_dispatcher"
    store.mkdir(parents=True)
    (store / "store.py").write_text(
        "def parse(doc):\n"
        "    _need(doc.get('environment') in ('dev', 'prod'), 'authority_environment_invalid')\n",
        encoding="utf-8",
    )
    tools = tmp_path / "core/mc_tools"
    tools.mkdir(parents=True)
    (tools / "proposals.py").write_text(
        'AGENT_NAMES = {"mc-chat": "Master Craftsman", "cos-agent-a": "Chief of Staff"}\n',
        encoding="utf-8",
    )
    contracts = tmp_path / "contracts/partnership/v1"
    contracts.mkdir(parents=True)
    (contracts / "ok.json").write_text(
        '{"environment": {"enum": ["dev", "prod"]}}\n',
        encoding="utf-8",
    )
    (contracts / "bad.json").write_text("{", encoding="utf-8")
    rows = names.differences(root=tmp_path)
    text = names.format_differences(rows)
    store_env = next(
        r for r in rows
        if r["path"] == "core/mc_delegation_dispatcher/store.py" and r["category"] == "environments"
    )
    assert "staging" in store_env["missing"]
    extra = next(
        r for r in rows
        if r["path"] == "core/mc_tools/proposals.py" and r.get("declaration") == "AGENT_NAMES"
    )
    assert "mc-chat" in extra["extra"] and "cos-agent-a" in extra["extra"]
    ok = next(
        r for r in rows
        if r["path"] == "contracts/partnership/v1/ok.json" and r["category"] == "environments"
    )
    assert "staging" in ok["missing"]
    bad = next(r for r in rows if r["path"] == "contracts/partnership/v1/bad.json")
    assert bad["kind"] == "unreadable"
    assert "unreadable: could not read a declaration" in text


def test_difference_report_omits_scalar_settings_and_keeps_new_keys(tmp_path):
    tools = tmp_path / "core/mc_tools"
    tools.mkdir(parents=True)
    (tools / "proposals.py").write_text(
        'AGENT_LOGIN_SETTING = "unrelated-config-value"\n'
        "def connect(*, login='also-unrelated'):\n"
        "    return login\n"
        'AGENT_NAMES = {"claude-code": "Claude Code", "future-seat": "Future"}\n',
        encoding="utf-8",
    )
    rows = names.differences(root=tmp_path)
    text = names.format_differences(rows)
    extra = next(
        r for r in rows
        if r["path"] == "core/mc_tools/proposals.py" and r.get("declaration") == "AGENT_NAMES"
    )
    assert "future-seat" in extra["extra"]
    assert extra.get("declaration") != "AGENT_LOGIN_SETTING"
    assert not any(r.get("declaration") == "AGENT_LOGIN_SETTING" for r in rows)
    assert not any(r.get("declaration") == "login" for r in rows)
    assert "unrelated-config-value" not in extra["extra"]
    assert "unrelated-config-value" not in text
    assert "also-unrelated" not in text


def test_difference_report_invalid_utf8_is_unreadable_and_sibling_continues(tmp_path):
    contracts = tmp_path / "contracts/partnership/v1"
    contracts.mkdir(parents=True)
    (contracts / "ok.json").write_text(
        '{"environment": {"enum": ["dev", "prod"]}}\n',
        encoding="utf-8",
    )
    (contracts / "bad.json").write_bytes(b"\xff")
    rows = names.differences(root=tmp_path)
    text = names.format_differences(rows)
    ok = next(
        r for r in rows
        if r["path"] == "contracts/partnership/v1/ok.json" and r["category"] == "environments"
    )
    assert "staging" in ok["missing"]
    bad = next(r for r in rows if r["path"] == "contracts/partnership/v1/bad.json")
    assert bad["kind"] == "unreadable"
    assert "unreadable: could not read a declaration" in text
    assert "\xff" not in text


def test_difference_module_entry_point_runs():
    result = subprocess.run(
        [sys.executable, "-m", "core.names", "differences"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "name differences" in result.stdout


def test_difference_script_runs_without_pythonpath():
    result = subprocess.run(
        [sys.executable, str(REPO / "scripts/report_name_differences.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        check=False,
    )
    assert result.returncode == 0
    assert "name differences" in result.stdout
