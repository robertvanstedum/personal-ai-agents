"""Keep test replies out of normal MC briefing receipts. See specs/partner-uat-position-p2.md."""
from types import SimpleNamespace

import pytest

from core import occurrences
from core.occurrences import told
from minimoi_portal.guild_ui import agent_ask, api, handoff_status, work_changes


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("mode", ["off", "present", "unavailable", "only"])
def test_completed_turn_settles_only_its_own_positions(monkeypatch, marked, mode):
    calls = []
    conv = {"id": "c-aaaaaaaaaaaa"}
    if marked:
        conv["uat"] = True
    svc = SimpleNamespace(root="unused", status_block=lambda *a, **kw: ("local", [1]),
                          mark_told=lambda *a: calls.append("local"))
    monkeypatch.setattr(agent_ask, "service", lambda: None if mode == "only" else svc)
    monkeypatch.setattr(api, "_tools_own_actions", lambda p: False)
    monkeypatch.setattr(api, "cfg", lambda: {})
    monkeypatch.setattr(handoff_status, "line", lambda *a, **kw: ("finished", ["id"]))
    monkeypatch.setattr(handoff_status, "mark_seen", lambda *a: calls.append("finished"))
    monkeypatch.setattr(work_changes, "client_from", lambda *a: None)
    monkeypatch.setattr(work_changes, "line", lambda *a, **kw: ("tracked", {"one": "sig"}, {}))
    monkeypatch.setattr(work_changes, "save", lambda *a: calls.append("tracked"))
    monkeypatch.setattr(occurrences, "enabled", lambda: mode != "off")
    from minimoi_portal import guild_ui
    monkeypatch.setattr(guild_ui, "feature_environ", lambda: {})
    from core.mc_notes import mirror
    monkeypatch.setattr(mirror, "folder", lambda *a: None)

    def briefing(*a, **kw):
        if mode == "unavailable":
            return None
        return SimpleNamespace(text="exchange", mark=lambda: calls.append("exchange"))

    monkeypatch.setattr(told, "turn", briefing)
    state = api._agent_state(conv)
    expected = [] if mode == "only" else ["local", "finished", "tracked"]
    if mode in ("present", "only"):
        expected.append("exchange")
    assert state.text.split("\n\n") == expected
    assert not calls
    state.mark()
    assert calls == ([name for name in expected if name == "local"] if marked else expected)


def test_first_test_turn_never_establishes_a_work_baseline(monkeypatch, tmp_path):
    from minimoi_portal import guild_ui
    svc = SimpleNamespace(root=str(tmp_path), status_block=lambda *a, **kw: ("local", [1]))
    monkeypatch.setattr(agent_ask, "service", lambda: svc)
    monkeypatch.setattr(api, "_tools_own_actions", lambda p: False)
    monkeypatch.setattr(handoff_status, "line", lambda *a, **kw: ("", []))
    monkeypatch.setattr(guild_ui, "feature_environ", lambda: {})
    monkeypatch.setattr(work_changes, "client_from", lambda *a: object())
    monkeypatch.setattr(work_changes, "_find", lambda *a: {"work": []})
    cid = "c-aaaaaaaaaaaa"
    assert agent_ask.turn_state({"id": cid, "uat": True})
    assert work_changes._read(str(tmp_path)) is None
    assert agent_ask.turn_state({"id": cid})
    assert work_changes._read(str(tmp_path)) == {}


@pytest.mark.parametrize("ordinary", [True, False, None])
def test_direct_unshown_checks_server_conversation_on_both_tools(ordinary, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from core.mc_tools.service import ToolService
    from core.mc_tools.readings import Readings
    from tests.cos.test_working_files_tool import setup, call

    handed = []
    now = datetime.now(timezone.utc)

    class Record:
        def waiting(self, role, limit):
            return {"total": 1, "rows": [dict(no=18, source="note", source_id="n-id", relations={},
                                              happened_at=now, arrived_at=now, author="mc", excerpt="marker",
                                              whole=True, body_chars=6)]}

        def hand(self, reader, numbers):
            handed.append((reader, numbers))

    def allowed(cid):
        assert cid == "chat"
        if ordinary is None:
            raise LookupError
        return ordinary

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    client, _, _ = setup(tmp_path, monkeypatch, history_reader=lambda cid: {"conversation_id": cid, "uat": not allowed(cid)})
    assert call(client, {"open": "o-unshown"})["status"] == "done"
    readings = SimpleNamespace(notes=object())
    readings.agent_notes = lambda **kw: Readings.agent_notes(readings, **kw)
    tools = SimpleNamespace(readings=readings, shared_briefing_allowed=allowed,
                            _reading=lambda caller, fn, with_conversation: fn("chat"))
    msg, data = ToolService._agent_notes(tools, {"note": "o-unshown"}, None, None)
    assert "marker" in msg
    assert handed == ([("cos", [18]), ("mc", [18])] if ordinary else [])
    handed.clear()
    for i, wrong in enumerate(({}, {"conversation_id": "another"})):
        other, _, _ = setup(tmp_path / str(i), monkeypatch, history_reader=lambda cid: wrong)
        assert call(other, {"open": "o-unshown"})["status"] == "done"
        assert not handed
