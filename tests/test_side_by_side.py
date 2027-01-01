"""Independent reads run at the same time, and change nothing about what a turn is told (core/side_by_side.py)."""
import contextvars
import threading

import pytest

from core import side_by_side
from core import owner_waiting as ow
from minimoi_portal.guild_ui import agent_ask, api, owner_waiting, work_changes

WAIT = 10                                  # a barrier that is never met fails the test instead of hanging it


def test_two_reads_run_at_the_same_time_and_each_gives_its_own_answer():
    both = threading.Barrier(2, timeout=WAIT)
    first = side_by_side.start(lambda: (both.wait(), "first")[1])
    second = side_by_side.start(lambda: (both.wait(), "second")[1])
    assert (first(), second(), first()) == ("first", "second", "first")


def test_a_failed_read_raises_where_it_is_collected():
    def broken():
        raise ValueError("no answer")
    got = side_by_side.start(broken)
    for _ in range(2):
        with pytest.raises(ValueError, match="no answer"):
            got()


def test_a_read_sees_the_callers_context():
    who = contextvars.ContextVar("who", default="nobody")
    who.set("the owner")
    assert side_by_side.start(who.get)() == "the owner"


def test_without_a_thread_the_read_still_happens_once(monkeypatch):
    calls = []

    def refuse(self):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading.Thread, "start", refuse)
    got = side_by_side.start(lambda: calls.append(1) or "read")
    assert (got(), got(), calls) == ("read", "read", [1])


SOURCES = ("read_mc_saved", "read_cos_saved", "read_mc_proposals", "read_task_approvals", "read_notices",
           "read_agent_requests", "read_send_cards")


@pytest.fixture
def sources(monkeypatch):
    from minimoi_portal.guild_ui import escalations
    monkeypatch.setattr(escalations, "on", lambda: False)
    monkeypatch.setattr(owner_waiting, "read_work", lambda: [])
    monkeypatch.setattr(owner_waiting.agent_work, "collect", lambda read: {"read": read()})
    for name in SOURCES:
        monkeypatch.setattr(owner_waiting, name, lambda *a, **k: [])
    return monkeypatch


def test_the_waiting_view_reads_every_source_at_the_same_time(sources):
    everyone = threading.Barrier(len(SOURCES) + 1, timeout=WAIT)
    for name in SOURCES:
        sources.setattr(owner_waiting, name, lambda *a, **k: everyone.wait() and [] or [])
    sources.setattr(owner_waiting, "read_work", lambda: everyone.wait() and [] or [])
    got = owner_waiting.view({})
    assert got["unreadable"] == [] and len(got["checked"]) == len(SOURCES) and got["work"] == {"read": []}


def test_a_source_that_fails_is_named_and_the_others_stay_in_order_of_age(sources):
    def down(*a, **k):
        raise ow.Unreadable("did not answer")

    def some(*a, **k):
        raise owner_waiting._Partial([ow.item("notices", "a notice", "x", 20, "here", "N-1")], "partly: mail")
    sources.setattr(owner_waiting, "read_cos_saved", down)
    sources.setattr(owner_waiting, "read_notices", some)
    sources.setattr(owner_waiting, "read_send_cards", lambda *a, **k: [ow.item("send_cards", "a card", "x", 30, "here", "S-1")])
    sources.setattr(owner_waiting, "read_mc_saved", lambda *a, **k: [ow.item("mc_saved", "saved", "x", 10, "here", "M-1")])
    got = owner_waiting.view({})
    assert [i["source"] for i in got["items"]] == ["mc_saved", "notices", "send_cards"]
    assert {u["source"]: u["reason"] for u in got["unreadable"]} == {"cos_saved": "did not answer", "notices": "partly: mail"}


def test_tracked_work_is_asked_for_before_the_requests_are_read(monkeypatch, tmp_path):
    asked = threading.Event()

    class Service:
        root = str(tmp_path)

        def status_block(self, cid, teach):
            assert asked.wait(WAIT), "the task service was not asked yet"
            return "", []
    monkeypatch.setattr(agent_ask, "service", Service)
    monkeypatch.setattr(agent_ask.ar, "valid_conversation", lambda cid: True)
    monkeypatch.setattr(api, "_tools_own_actions", lambda who: True)
    monkeypatch.setattr(work_changes, "client_from", lambda env: "client")
    monkeypatch.setattr(work_changes, "find", lambda client: asked.set() or {"work": []})
    seen = []
    monkeypatch.setattr(work_changes, "line", lambda root, client, found, **kw: seen.append((client, found)) or ("news", {"t": "x"}, {}))
    monkeypatch.setattr("minimoi_portal.guild_ui.feature_environ", lambda: {})
    state = agent_ask.turn_state({"id": "c-1", "principal": "owner"})
    assert seen == [("client", {"work": []})] and "news" in state.text


def test_what_happened_never_stops_a_turn(monkeypatch):
    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(agent_ask, "turn_state", lambda conv: "the requests")
    monkeypatch.setattr(api, "_what_happened", lambda *words: side_by_side.start(broken))
    assert api._agent_state({"id": "c-1"}) == "the requests"


def test_a_find_view_read_ahead_is_not_read_again(monkeypatch, tmp_path):
    monkeypatch.setattr(work_changes, "_find", lambda client: pytest.fail("read twice"))
    assert work_changes.line(str(tmp_path), object(), None) == ("", None, None)
    assert work_changes.line(str(tmp_path), object(), {"work": []}) == ("", None, None)
