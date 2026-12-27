"""scripts/operations/action_log_seats.py: the production step that gives and takes the Action Log's permissions."""
import hashlib
import json
import os

import pytest

from scripts.operations import action_log_seats as S
from services.partnership_tasks.auth import Bindings


def _record(seat, origin, **more):
    return {"binding_id": f"bind-{seat}", "token_sha256": hashlib.sha256(seat.encode()).hexdigest(), "seat": seat, "principal": "owner", "environment": "prod",
            "origin": origin, "scopes": ["personal"], "read_scopes": ["personal"], "operations": ["outbox.record"],
            "expires_at": None, "revoked_at": None, **more}


@pytest.fixture
def path(tmp_path):
    file = tmp_path / "bindings.json"
    file.write_text(json.dumps([_record("mc", "agent", work_artifacts=["read"]), _record("cos", "agent"),
                                _record("outbox-drainer", "platform"), _record("platform", "platform")]))
    os.chmod(file, 0o600)
    return file


def run(path, mode):
    return S.main([mode, "--bindings", str(path), "--environment", "prod"])


def test_on_gives_exactly_the_three_seats_and_off_puts_the_file_back(path, capsys):
    before = json.loads(path.read_text())
    assert run(path, "on") == 0 and run(path, "on") == 0                     # a second run changes nothing more
    after = {r["seat"]: r for r in json.loads(path.read_text())}
    assert {s: r.get("action_log") for s, r in after.items()} == {
        "mc": ["read", "write"], "cos": ["read", "write"], "outbox-drainer": ["deliver"], "platform": None}
    assert after["mc"]["work_artifacts"] == ["read"] and path.stat().st_mode & 0o777 == 0o600
    assert Bindings.load(str(path))                                           # the service accepts these records
    assert "token" not in capsys.readouterr().out
    assert run(path, "off") == 0 and json.loads(path.read_text()) == before


@pytest.mark.parametrize("broken", [[], [_record("mc", "agent"), _record("mc", "agent")],
                                    [_record("mc", "agent", revoked_at="2026-12-01T00:00:00Z")],
                                    [_record("mc", "agent", environment="dev")]])
def test_an_unexpected_file_is_left_alone(tmp_path, broken):
    file = tmp_path / "bindings.json"
    file.write_text(json.dumps([*broken, _record("cos", "agent"), _record("outbox-drainer", "platform")]))
    before = file.read_bytes()
    with pytest.raises(SystemExit, match="Nothing was changed"):
        run(file, "on")
    assert file.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["bindings.json"]
