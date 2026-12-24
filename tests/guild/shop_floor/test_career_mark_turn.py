"""Both ways a message reaches Master Craftsman handle the career mark before he reads it (specs/mm13-path2.md section 12):
with the real portal mount and note store. No network, no model call."""
from __future__ import annotations

import pytest

from floor_helpers import write_headers
from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored  # noqa: F401  (pytest fixtures)
from test_mc_streaming import API, StreamRuntime, _fresh_dispatch_state  # noqa: F401  (pytest fixture)
from test_mc_turns import _keep, _openclaw, _turn_on
from test_mc_turn_ledger_routes import owner

from minimoi_portal.guild_ui import work_threads


@pytest.mark.parametrize("route", ["/mc/turns", "/mc/turns/stream"])
def test_the_kept_note_is_heard_before_the_model(floored, monkeypatch, tmp_path, route):
    runtime = StreamRuntime()
    (tmp_path / "usage").mkdir()
    monkeypatch.setenv("MINIMOI_USAGE_DIR", str(tmp_path / "usage"))
    _turn_on(floored, _openclaw(runtime)).mc_stream = True
    client, token = owner(floored)
    note = _keep(client, token, "Start a thread on career.")
    heard = []
    monkeypatch.setattr(work_threads, "enabled", lambda: True)
    monkeypatch.setattr(work_threads, "mirror", lambda *a, **k: None)
    monkeypatch.setattr(work_threads, "owner_marks",
                        lambda root, conv, principal, kept, note_id: heard.append(
                            (kept["text"], kept["author_kind"], kept["who"] == principal, kept["request_id"] == note_id,
                             len(runtime.posts))))
    answer = client.post(API + route, json={"note_request_id": note["request_id"], "request_id": "req-" + "c" * 20,
                                            "record_mode": "on_record"},
                         headers=write_headers(token))
    assert answer.status_code == 200, answer.get_data(as_text=True)
    answer.get_data()
    assert heard == [("Start a thread on career.", "owner", True, True, 0)]
    assert len(runtime.posts) == 1
