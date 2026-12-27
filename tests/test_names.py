"""The list of names: lookups refuse unknowns; host settings that disagree are refused."""
import pytest

from core import names


def test_listed_names_are_accepted():
    assert names.require_caller_kind("person") == "person"
    assert names.require_seat("grok") == "grok"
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


def test_difference_report_runs_and_does_not_raise():
    rows = names.differences()
    assert isinstance(rows, list)
    text = names.format_differences(rows)
    assert "core/agent_requests/connection.py" in text or "no differences" in text
