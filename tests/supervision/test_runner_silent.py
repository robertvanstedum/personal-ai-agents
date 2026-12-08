"""The owner hears when the runner on the Mac stops (8 Dec 2026: "no one knows about it but when it doesn't run, the system
breaks"), once per silence, and not because the Mac sleeps."""
from datetime import timedelta

import pytest

from core.supervision import watch
from test_checkin_unchanged import NOW, GitHub, Store


class Runtime:
    def check_in(self):
        return [], [], [], []


def check_in(silent, sync=None, should_report=True, contacts=None, runtime=None):
    store = Store(runners=[{"runner_id": "mac-prod-1", "state": "idle", "seen_at": NOW - silent, "now": NOW,
                            "should_report": should_report}])
    store.contacts = contacts or (lambda: {} if sync is None else {"worker": {"last_at": NOW - sync, "now": NOW}})
    return watch.check_in(store, GitHub(), now=NOW, runtime=runtime)


MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


@pytest.mark.parametrize("silent, sync, words", [
    (14 * MINUTE, MINUTE, None),                                     # a restart or a short break
    (16 * MINUTE, MINUTE, "16 min, though the Mac is on."),
    (16 * MINUTE, 10 * MINUTE, None),                                # the Mac is asleep or offline
    (16 * MINUTE, None, None),                                       # nothing says the Mac is on
    (25 * HOUR, None, "25 hours. "),
    (8 * 24 * HOUR, MINUTE, None),                                   # no longer in use
])
def test_a_silent_runner_is_told_only_when_it_is_a_fault(silent, sync, words):
    _, items = check_in(silent, sync)
    assert len(items) == (words is not None)
    if words:
        assert items[0]["kind"] == "error" and "mac-prod-1 has not reported for " + words in items[0]["text"]
        assert items[0]["key"] == f"runner-silent:mac-prod-1:{(NOW - silent).isoformat()}"      # the same key until it reports


def test_the_runner_on_the_mac_is_watched_with_the_runtime_link_on_too():
    assert [i["key"].split(":")[0] for i in check_in(HOUR, MINUTE, runtime=Runtime())[1]] == ["runner-silent"]


def test_a_busy_runner_or_a_background_service_is_never_called_silent():
    assert check_in(HOUR, MINUTE, should_report=False)[1] == []


def test_an_unreadable_contact_is_said_and_never_costs_the_check_in():
    def down():
        raise OSError("down")
    summary, items = check_in(HOUR, contacts=down)
    assert summary["errors"] == ["runner contact unreadable (OSError)"] and summary["runners"][0]["id"] == "mac-prod-1"
