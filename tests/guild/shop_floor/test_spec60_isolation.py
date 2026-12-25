"""Spec 60: with a start time set, an ask from before it that was never a brief is not adopted. One from after it is."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

from minimoi_portal.guild_ui import work_delegation as d


class Store:
    def __init__(self):
        self.tracked = 0
        self.followed = []
        self.waiting_rows = [
            {"work": "legacy", "no": 1, "target": "codex", "cancel": False, "resume": None, "brief": None},
            {"work": "t16", "no": 2, "target": "codex", "cancel": False, "resume": None, "brief": "brief-1"},
            {"work": "legacy", "no": 3, "target": "codex", "cancel": False, "resume": None, "brief": None},
        ]
        self.overdue_rows = [
            {"work": "legacy", "no": 1, "due": True, "follow_ups": 0},
            {"work": "t16", "no": 2, "due": True, "follow_ups": 0},
            {"work": "legacy", "no": 3, "due": True, "follow_ups": 0},
        ]

    def asks(self, _work, _reader):
        return [{"no": 1, "brief": None, "sent_at": "2026-12-20T10:00:00+00:00"},
                {"no": 3, "brief": None, "sent_at": "2026-12-23T10:00:00.5+00:00"}]

    def waiting(self, _lead):
        return list(self.waiting_rows)

    def track(self, _lead, _s, since=None):
        self.tracked += 1
        self.since = since
        return 2

    def overdue(self, _lead):
        return list(self.overdue_rows)

    def follow_up(self, work, _lead, _cmd, no):
        self.followed.append((work, no))
        return {"created": True, "needs_owner": False}

    def pickup(self, *a, **k):
        return {"first": False}


def teardown_function():
    os.environ.pop("MINIMOI_THREAD_DELEGATION", None)
    os.environ.pop("MINIMOI_THREAD_DELEGATION_SINCE", None)


def test_without_since_track_adopts_and_follows_all(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ.pop("MINIMOI_THREAD_DELEGATION_SINCE", None)
    store = Store()
    monkeypatch.setattr("minimoi_portal.guild_ui.work_threads._current", lambda *a, **k: (None, None))
    d.follow("/tmp", svc=SimpleNamespace(), store=store)
    assert store.tracked == 1
    assert store.followed == [("legacy", 1), ("t16", 2), ("legacy", 3)]
    assert store.since is None


def test_to_send_skips_only_the_older_unbriefed_one():
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "2026-12-22T21:15:00Z"
    store = Store()
    sent = d.to_send(store)
    assert [(a["work"], a["no"]) for a in sent] == [("t16", 2), ("legacy", 3)]


def test_with_since_the_older_one_is_neither_tracked_nor_followed(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "2026-12-22T21:15:00Z"
    store = Store()
    monkeypatch.setattr("minimoi_portal.guild_ui.work_threads._current", lambda *a, **k: (None, None))
    d.follow("/tmp", svc=SimpleNamespace(), store=store)
    assert store.since.isoformat() == "2026-12-22T21:15:00+00:00"
    assert store.followed == [("t16", 2), ("legacy", 3)]


def test_a_time_that_cannot_be_read_sends_no_older_ask_and_stops_new_ones(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "yesterday"
    assert [a["no"] for a in d.to_send(Store())] == [2]
    assert "Nothing was recorded" in d.refusal()


def test_one_thread_that_cannot_be_read_does_not_hold_the_briefs(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "2026-12-22T21:15:00Z"
    store = Store()
    monkeypatch.setattr(store, "asks", mock.Mock(side_effect=OSError))
    assert [a["no"] for a in d.to_send(store)] == [2]
