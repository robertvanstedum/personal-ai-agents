"""The owner hears when the runner on the Mac stops (8 Dec 2026: "no one knows about it but when it doesn't run, the system
breaks"), once per silence and once on its return, and not because the Mac sleeps overnight. 11 Dec: a Wi-Fi that reset
connections to the site silenced the runner and the Mac's sync together, so nothing was said."""
from datetime import timedelta

import pytest

from core.supervision import watch
from test_checkin_unchanged import NOW, GitHub, Store       # NOW is 15:00 on the owner's clock


class Runtime:
    def check_in(self):
        return [], [], [], []


class Outbox(Store):
    """The same store with the supervisor's outbox, which queues a key once."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.queued = {}

    def queue_notices(self, channel, items):
        new = [i for i in items if i["key"] not in self.queued]
        self.queued.update({i["key"]: (channel, i["text"]) for i in new})
        return [i["key"] for i in new]

    def last_notice_key(self, prefix):
        return next((key for key in reversed(list(self.queued)) if key.startswith(prefix)), None)


def quiet(silent, *, should_report=True, now=NOW, rid="mac-prod-1"):
    return {"runner_id": rid, "state": "idle", "seen_at": now - silent, "now": now, "should_report": should_report}


def job(state="queued", actor="claude-code", deadline=NOW + timedelta(minutes=20)):
    return {"request_id": "r", "job_id": "j", "state": state, "actor": actor, "deadline": deadline, "now": NOW,
            "created_at": NOW, "started_at": None, "finished_at": None, "heartbeat_at": None, "scope": "research",
            "brief": "b", "code": None}


def synced(ago):
    return lambda: {} if ago is None else {"worker": {"last_at": NOW - ago, "now": NOW}}


def check_in(silent, sync=None, should_report=True, contacts=None, runtime=None, jobs=(), store=Store, now=NOW):
    store = store(runners=[quiet(silent, should_report=should_report, now=now)], jobs=jobs)
    store.contacts = contacts or synced(sync)
    return watch.check_in(store, GitHub(), now=now, runtime=runtime)


def runner_items(items):
    return [i for i in items if i["key"].startswith("runner-")]


MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


@pytest.mark.parametrize("silent, sync, told", [
    (14 * MINUTE, MINUTE, False),                                     # a restart or a short break
    (16 * MINUTE, MINUTE, True),                                      # the Mac is on
    (16 * MINUTE, 10 * MINUTE, False),                                # the Mac is asleep, or the site is cut off from it
    (119 * MINUTE, None, False),
    (121 * MINUTE, None, True),                                       # two hours of the day, sync silent too
    (25 * HOUR, None, True),
    (8 * 24 * HOUR, MINUTE, False),                                   # no longer in use
])
def test_a_silent_runner_is_told_only_when_it_is_a_fault(silent, sync, told):
    items = runner_items(check_in(silent, sync)[1])
    assert len(items) == told
    if told:
        assert items[0]["kind"] == "error"
        assert items[0]["key"] == f"runner-silent:mac-prod-1:{(NOW - silent).isoformat()}"      # the same until it reports
        assert items[0]["text"].startswith("Your Mac's job runner has not been heard from since ")
        assert "A job that was running may have been stopped." in items[0]["text"] and "hotspot" in items[0]["text"]


def test_a_waiting_job_is_told_at_fifteen_minutes_with_the_sync_silent_too():
    def told(**kwargs):
        return len(runner_items(check_in(16 * MINUTE, 10 * MINUTE, jobs=[job(**kwargs)])[1]))

    assert told() == 1
    assert told(state="completed") == 0
    assert told(actor="fakework") == 0
    assert told(deadline=NOW - MINUTE) == 0                          # already past its limit: nothing is waiting
    assert runner_items(check_in(14 * MINUTE, 10 * MINUTE, jobs=[job()])[1]) == []


def test_a_night_asleep_is_not_a_fault_until_two_hours_of_the_day_have_passed():
    morning = NOW.replace(hour=13)                                   # 08:00 on the owner's clock
    since_evening = timedelta(hours=9, minutes=59)                   # silent from 22:01 the night before
    assert runner_items(check_in(since_evening, now=morning)[1]) == []
    assert runner_items(check_in(since_evening + HOUR, now=morning + HOUR)[1]) == []
    assert len(runner_items(check_in(since_evening + 2 * HOUR, now=morning + 2 * HOUR)[1])) == 1
    night = NOW.replace(hour=5)                                      # midnight: two evening hours gone, nobody is woken
    assert runner_items(check_in(4 * HOUR, now=night)[1]) == []


def test_told_once_per_silence_and_once_when_it_is_back():
    store = Outbox(runners=[quiet(3 * HOUR)])
    store.contacts = synced(None)
    first = runner_items(watch.check_in(store, GitHub(), now=NOW)[1])
    assert [i["drained"] for i in first] == [True]                   # the outbox tells it, not the check-in's message
    watch.runner_watch(store)
    assert len(store.queued) == 1
    (key, (channel, text)), = store.queued.items()
    assert channel == "connection" and "has not been heard from since 12:00 " in text

    store.runners = [quiet(20 * timedelta(seconds=1))]
    watch.runner_watch(store)
    watch.runner_watch(store)
    assert len(store.queued) == 2
    back = list(store.queued)[1]
    assert back == key.replace("runner-silent", "runner-back")
    assert store.queued[back][1].startswith("Your Mac's job runner is back (14:59 ")
    assert store.queued[back][1].endswith("Jobs still waiting can start.")

    store.runners = [quiet(16 * MINUTE)]                             # a new silence is a new notice
    store.contacts = synced(MINUTE)
    watch.runner_watch(store)
    assert len(store.queued) == 3


def test_a_return_is_said_only_after_a_silence_that_was_told():
    store = Outbox(runners=[quiet(20 * timedelta(seconds=1))])
    watch.runner_watch(store)
    assert store.queued == {}


def test_without_an_outbox_the_check_in_tells_the_silence_itself():
    class Broken(Outbox):
        def queue_notices(self, channel, items):
            raise OSError("no table")

    for store in (Store, Broken):
        items = runner_items(check_in(16 * MINUTE, MINUTE, store=store)[1])
        assert len(items) == 1 and "drained" not in items[0]


def test_the_runner_on_the_mac_is_watched_with_the_runtime_link_on_too():
    assert [i["key"].split(":")[0] for i in runner_items(check_in(HOUR, MINUTE, runtime=Runtime())[1])] == ["runner-silent"]


def test_a_busy_runner_or_a_background_service_is_never_called_silent():
    assert runner_items(check_in(HOUR, MINUTE, should_report=False)[1]) == []


def test_an_unreadable_contact_is_said_and_never_costs_the_check_in():
    def down():
        raise OSError("down")
    summary, items = check_in(HOUR, contacts=down)
    assert summary["errors"] == ["runner contact unreadable (OSError)"] and summary["runners"][0]["id"] == "mac-prod-1"


def test_a_missing_outbox_table_still_tells_the_silence_and_never_errors():
    class NoTable(Outbox):
        def queue_notices(self, channel, items):
            raise OSError("no table")

        def last_notice_key(self, prefix):
            raise OSError("no table")

    fresh = {"runner_id": "sweeper", "state": "idle", "seen_at": NOW - MINUTE, "now": NOW, "should_report": False}
    store = NoTable(runners=[quiet(3 * HOUR), fresh])
    store.contacts = synced(None)
    summary, items = watch.check_in(store, GitHub(), now=NOW)
    assert [i["key"].split(":")[0] for i in runner_items(items)] == ["runner-silent"] and not summary["errors"]


def test_a_gap_on_an_on_and_off_network_is_not_a_new_pair_of_messages():
    store = Outbox(runners=[quiet(30 * MINUTE)])
    store.contacts = synced(MINUTE)
    watch.runner_watch(store)
    store.runners = [quiet(timedelta(seconds=20), now=NOW + MINUTE)]            # one contact got through
    watch.runner_watch(store)
    later = NOW + 25 * MINUTE
    store.runners = [quiet(20 * MINUTE, now=later)]
    watch.runner_watch(store)
    assert len(store.queued) == 2
    store.jobs = [job(deadline=later + HOUR) | {"now": later}]                  # a waiting job is still told
    watch.runner_watch(store)
    assert len(store.queued) == 3
    store.queued.popitem()
    store.jobs, store.runners = [], [quiet(100 * MINUTE, now=NOW + 110 * MINUTE)]   # still down, two hours on
    watch.runner_watch(store)
    assert len(store.queued) == 3


def test_an_old_name_or_a_spare_is_not_called_silent_while_another_does_its_work():
    def row(rid, age, actors):
        return quiet(age, rid=rid) | {"capabilities": {"cost_enforced_actors": actors}}

    def told(*rows):
        store = Store(runners=list(rows))
        store.contacts = synced(MINUTE)
        return [i["key"].split(":")[1] for i in runner_items(watch.check_in(store, GitHub(), now=NOW)[1])]

    both = ["claude-code", "codex"]
    assert told(row("mac-old", HOUR, both), row("mac-new", MINUTE, both)) == []
    assert told(row("mac-1", HOUR, both), row("vps", MINUTE, ["fakework"])) == ["mac-1"]
