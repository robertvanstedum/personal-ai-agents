"""Spec 60 follow() does not adopt unanswered asks that were never a brief."""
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
        ]
        self.overdue_rows = [
            {"work": "legacy", "no": 1, "due": True, "follow_ups": 0},
            {"work": "t16", "no": 2, "due": True, "follow_ups": 0},
        ]

    def waiting(self, _lead):
        return list(self.waiting_rows)

    def track(self, _lead, _s):
        self.tracked += 1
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
    assert store.followed == [("legacy", 1), ("t16", 2)]


def test_to_send_skips_unbriefed_when_isolated():
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "2026-12-22T21:15:00Z"
    store = Store()
    sent = d.to_send(store)
    assert [a["work"] for a in sent] == ["t16"]


def test_with_since_skips_legacy_and_does_not_track(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    os.environ["MINIMOI_THREAD_DELEGATION_SINCE"] = "2026-12-22T21:15:00Z"
    store = Store()
    monkeypatch.setattr("minimoi_portal.guild_ui.work_threads._current", lambda *a, **k: (None, None))
    d.follow("/tmp", svc=SimpleNamespace(), store=store)
    assert store.tracked == 0
    assert store.followed == [("t16", 2)]
