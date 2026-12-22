"""Owner brief, correct and cancel routes exist only while Spec 60 is on."""
from __future__ import annotations

import os

from flask import Flask

from minimoi_portal.guild_ui import agent_ask, work_delegation, work_threads_api, saved_handoff


def _call(path, body=None):
    app = Flask("spec60")
    app.secret_key = "synthetic"
    with app.test_request_context(path, method="POST", json=body or {"id": "cancel-000001"}):
        from flask import request
        request.view_args = {"cid": "c-spec60syn"}
        if path.endswith("/brief"):
            made = work_delegation.brief_route("c-spec60syn")
        elif path.endswith("/correct"):
            made = work_delegation.correct_route("c-spec60syn")
        else:
            made = work_delegation.cancel_route("c-spec60syn")
        return made if isinstance(made, tuple) else (made, made.status_code)


def test_routes_404_when_flag_off(monkeypatch):
    os.environ.pop("MINIMOI_THREAD_DELEGATION", None)
    for path in ("/x/thread/asks/brief", "/x/thread/asks/correct", "/x/thread/asks/cancel"):
        _resp, status = _call(path)
        assert status == 404


def teardown_function():
    os.environ.pop("MINIMOI_THREAD_DELEGATION", None)


def test_brief_and_correct_422_when_on_and_body_bad(monkeypatch):
    os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
    monkeypatch.setattr(work_threads_api, "_command", lambda: (
        None, {"id": "c-spec60syn"}, "cmd-00000001", None))
    _resp, status = _call("/x/thread/asks/brief", {"id": "cmd-00000001"})
    assert status == 422
    _resp, status = _call("/x/thread/asks/correct", {"id": "cmd-00000001", "no": "x"})
    assert status == 422
    os.environ.pop("MINIMOI_THREAD_DELEGATION", None)


def test_rule_names_are_registered():
    names = {name for _rule, name, _fn, _m in agent_ask.RULES}
    assert "api_work_thread_ask_brief" in names
    assert "api_work_thread_ask_correct" in names
    assert "api_work_thread_ask_cancel" in names
    assert saved_handoff  # imported for side-effect-free presence
