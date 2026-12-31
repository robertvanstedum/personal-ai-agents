"""MC meeting names: all three stays the current three; Grok Build is explicit."""
from flask import Flask, session
from types import SimpleNamespace
from minimoi_portal.guild_ui import meeting_action as M


def app_for(tmp_path, approved=("mc", "claude-code", "codex", "grok-build")):
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["rooms_who"] = lambda: (SimpleNamespace(ok=True, principal="robert"), None)
    app.extensions["rooms_access"] = SimpleNamespace(directory=str(tmp_path))
    calls = []

    def call(method, path, payload=None, operation_key=None):
        calls.append((method, path, payload))
        if path == "/api/v1/approved-agents":
            return 200, {"agents": [{"agent": a, "approved": a in approved} for a in approved]}
        if method == "GET" and path.endswith("/turns"):
            return 200, {"participants": []}
        if method == "GET":
            return 200, {"state": "active"}
        return 201, {"result": {"id": "room1", "seq": 1}}

    app.extensions["rooms_call"] = call
    return app, calls


def execute(app, proposal, owner):
    with app.test_request_context("/"):
        session["user"] = {"username": "robert", "tier": "owner"}
        return M.execute(proposal, {"text": owner}, "n", {"id": "c-test"})


def test_all_three_still_means_mc_claude_code_codex(tmp_path):
    app, calls = app_for(tmp_path)
    reply = execute(app, "MEETING mc,claude-code,codex: Plan", "Set up a meeting with all three")
    assert "room=room1" in reply
    invites = [c[2]["actor"] for c in calls if c[0] == "POST" and str(c[1]).endswith("/invite")]
    assert invites == ["mc", "claude-code", "codex"]


def test_four_explicit_names_are_allowed(tmp_path):
    app, calls = app_for(tmp_path)
    reply = execute(app, "MEETING mc,claude-code,codex,grok-build: Plan",
                    "Start a meeting with MC, Claude, Codex and Grok Build")
    assert "room=room1" in reply
    invites = [c[2]["actor"] for c in calls if c[0] == "POST" and str(c[1]).endswith("/invite")]
    assert invites == ["mc", "claude-code", "codex", "grok-build"]


def test_all_four_names_grok_build_when_approved(tmp_path):
    app, calls = app_for(tmp_path)
    reply = execute(app, "MEETING mc,claude-code,codex,grok-build: Plan", "Start a meeting with all four")
    assert "room=room1" in reply


def test_bare_grok_does_not_authorise_grok_build(tmp_path):
    app, calls = app_for(tmp_path)
    reply = execute(app, "MEETING grok-build: Plan", "Start a meeting with Grok")
    assert "No meeting was created" in reply and "Grok Build" in reply
    assert not any(c[0] == "POST" and c[1] == "/api/v1/rooms" for c in calls)


def test_all_does_not_silently_add_grok_build(tmp_path):
    app, calls = app_for(tmp_path)
    reply = execute(app, "MEETING mc,claude-code,codex,grok-build: Plan", "Start a meeting with everyone")
    assert "No meeting was created" in reply
    assert not any(c[0] == "POST" and c[1] == "/api/v1/rooms" for c in calls)


def test_duplicates_are_refused():
    try:
        M.parse("MEETING mc,mc: Plan")
        assert False
    except ValueError as exc:
        assert "Duplicate" in str(exc)


def test_work_thread_ask_names_grok_build_but_all_stays_the_three():
    from minimoi_portal.guild_ui import agent_ask
    assert agent_ask.NAMES["grok-build"] == "Grok Build"        # the owner's decision of 31 December 2026
    assert agent_ask.GROUPS["all"] == ["claude-code", "codex", "grok"]
