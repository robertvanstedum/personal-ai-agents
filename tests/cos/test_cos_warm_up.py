"""#851: the platform gives the agent its first turn after a restart or a quiet spell, so the owner's message isn't it."""
import hashlib
import re
from pathlib import Path

import pytest
import requests
from flask import Flask

from domains.cos.backends.openclaw_backend import OpenClawBackend
from domains.cos.binding import BindingStore
from domains.cos.history import History
from domains.cos.history_api import create_blueprint
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app
from domains.cos.warm_up import MOST_AN_HOUR, PAUSE_AFTER_FAILURE_S, QUIET_S, START_LIMIT_S, WarmUp

ROOT = Path(__file__).resolve().parents[2]


class Agent:
    """A backend whose gateway answers from ``up_at``."""

    def __init__(self, clock):
        self.clock, self.last_used, self.up_at, self.sent, self.fails = clock, None, 0, 0, False
        self.during = lambda: None

    def healthy(self):
        return self.clock[0] >= self.up_at

    def warm_up(self):
        self.sent += 1
        self.during()
        if self.fails:
            raise RuntimeError("no")
        self.last_used = self.clock[0]


@pytest.fixture
def rig():
    clock, waiting = [1000.0], []
    agent = Agent(clock)

    def sleep(seconds):
        clock[0] += seconds
    warm = WarmUp(lambda: agent, clock=lambda: clock[0], sleep=sleep, background=waiting.append)

    def run():
        while waiting:
            waiting.pop(0)()
    return warm, agent, clock, run, waiting


def test_a_new_agent_process_gets_one_turn_once_it_answers(rig):
    warm, agent, clock, run, _ = rig
    agent.up_at = clock[0] + 60
    warm.restarted()
    assert agent.sent == 0          # the announcement itself waits for nothing
    run()
    assert agent.sent == 1 and clock[0] >= agent.up_at


def test_an_agent_that_never_answers_is_left_alone(rig):
    warm, agent, clock, run, _ = rig
    agent.up_at = float("inf")
    warm.restarted()
    run()
    assert agent.sent == 0 and clock[0] - 1000 < START_LIMIT_S + 10


def test_the_owners_own_message_after_a_restart_is_enough(rig):
    warm, agent, clock, run, _ = rig
    warm.restarted()
    agent.last_used = clock[0] + 1
    run()
    assert agent.sent == 0


def test_a_turn_before_the_restart_does_not_count(rig):
    warm, agent, clock, run, _ = rig
    agent.last_used = clock[0] - 1
    warm.restarted()
    run()
    assert agent.sent == 1


def test_opening_the_chat_after_a_quiet_spell_warms_the_agent_once(rig):
    warm, agent, clock, run, waiting = rig
    agent.last_used = clock[0]
    clock[0] += QUIET_S - 1
    warm.opened()
    assert not waiting              # used a moment ago: nothing to do
    clock[0] += 1
    warm.opened()
    warm.opened()
    assert len(waiting) == 1
    run()
    warm.opened()
    assert agent.sent == 1 and not waiting


def test_a_failed_warm_up_is_not_repeated_at_once(rig):
    warm, agent, clock, run, waiting = rig
    agent.fails = True
    warm.opened()
    run()
    warm.opened()
    assert agent.sent == 1 and not waiting
    clock[0] += PAUSE_AFTER_FAILURE_S
    warm.opened()
    assert len(waiting) == 1


def test_a_restart_during_a_warm_up_gets_its_own(rig):
    warm, agent, clock, run, waiting = rig

    def again():
        agent.during = lambda: None
        clock[0] += 1
        warm.restarted()
        agent.fails = True          # the old process went away under this turn
        agent.during = lambda: setattr(agent, "fails", False)
    agent.during = again
    warm.opened()
    run()
    assert agent.sent == 2 and not waiting
    clock[0] += QUIET_S
    warm.opened()
    assert len(waiting) == 1        # and the next quiet spell still works


def test_an_agent_that_keeps_restarting_does_not_keep_spending(rig):
    warm, agent, clock, run, _ = rig
    for _ in range(40):
        clock[0] += 60
        warm.restarted()
        run()
    assert agent.sent == MOST_AN_HOUR
    clock[0] += 3600
    warm.restarted()
    run()
    assert agent.sent == MOST_AN_HOUR + 1


def test_a_new_process_that_could_not_be_warmed_is_when_the_owner_comes(rig):
    warm, agent, clock, run, waiting = rig
    agent.last_used = clock[0] - 1                  # the old process was used a moment ago
    agent.up_at = clock[0] + START_LIMIT_S + 60
    warm.restarted()
    run()
    assert agent.sent == 0
    clock[0] = agent.last_used = agent.up_at + PAUSE_AFTER_FAILURE_S
    warm.opened()
    run()
    assert agent.sent == 1
    warm.opened()
    assert not waiting


def test_another_backend_or_none_is_never_warmed():
    for backend in (None, object()):
        warm = WarmUp(lambda: backend, background=lambda work: pytest.fail("started"))
        warm.restarted()
        warm.opened()


def test_no_thread_is_not_an_error(rig):
    _, agent, clock, _, _ = rig

    def refuse(_):
        raise RuntimeError("can't start new thread")
    warm = WarmUp(lambda: agent, clock=lambda: clock[0], background=refuse)
    warm.restarted()
    warm.opened()


class Reply:
    def __init__(self, status=200):
        self.status_code, self.text = status, ""

    def json(self):
        return {"choices": []}


def _backend(post, get=None):
    return OpenClawBackend(write_memory=None, dispatch_tool=None, gateway_url="http://cos-agent-a:18789/v1",
                           gateway_token="t", agent_id="cos-agent-a", model_label="m", http_post=post, http_get=get)


def test_the_warm_up_turn_carries_nothing_of_the_owners():
    sent = []
    backend = _backend(lambda url, **kw: sent.append(kw) or Reply())
    assert backend.last_used is None
    backend.warm_up()
    body = sent[0]["json"]
    assert body["model"] == "openclaw/cos-closed" and "x-openclaw-model" not in sent[0]["headers"]
    assert body["messages"] == [{"role": "user", "content": "Reply with one word: ready."}]
    assert body["user"] not in {backend._session_user("owner"), backend._session_user("owner", "cos-closed")}
    assert backend.last_used is not None


def test_healthy_asks_the_gateway_and_survives_no_answer():
    asked = []
    assert _backend(None, lambda url, **kw: asked.append(url) or Reply()).healthy()
    assert asked == ["http://cos-agent-a:18789/healthz"]
    assert not _backend(None, lambda url, **kw: Reply(503)).healthy()

    def down(url, **kw):
        raise requests.exceptions.ConnectionError()
    assert not _backend(None, down).healthy()


def test_only_a_new_process_is_a_restart(tmp_path):
    heard, token = [], "t" * 40
    bindings = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
    bindings.start_epoch("e1")
    client = create_app(bindings=bindings, writer=StoreWriter(tmp_path / "store", "dev"), wait_s=0,
                        token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                        restarted=lambda: heard.append(1)).test_client()

    def announce(instance, key=token):
        return client.post("/internal/cos/v1/instance", json={"instance": instance},
                           headers={"Authorization": "Bearer " + key}).status_code
    assert announce("a" * 32, "x" * 40) != 200 and heard == []
    assert announce("a" * 32) == announce("a" * 32) == 200 and heard == [1]
    assert announce("b" * 32) == 200 and heard == [1, 1]
    assert announce("a" * 32) == 409 and heard == [1, 1]


def test_reading_the_chat_list_is_opening_the_chat(tmp_path):
    heard, who = [], ["robert"]
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(History(tmp_path / "history", "dev"), resolve_owner=lambda _: who[0],
                                            opened=lambda: heard.append(1)))
    client = app.test_client()
    assert client.get("/ui/history/conversations").status_code == 200 and heard == [1]
    client.get("/ui/history/selection?device=d")
    assert heard == [1]
    who[0] = None
    assert client.get("/ui/history/conversations").status_code == 200 and heard == [1]


def test_the_page_reads_the_list_on_return_and_never_on_a_timer():
    page = (ROOT / "domains/cos/static/cos-history-ui.js").read_text()
    assert "addEventListener('visibilitychange', () => { if (!document.hidden) refreshList(); })" in page
    assert not re.search(r"setInterval\([^\n]*refreshList", page)


def test_the_scheduler_connects_both_signals():
    source = (ROOT / "domains/cos/chief_of_staff.py").read_text()
    assert "restarted=_warm_up.restarted" in source and "opened=_warm_up.opened" in source
