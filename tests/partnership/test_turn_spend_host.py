"""Host dispatch for TurnSpend. Fake providers only. Flag off is a no-op."""
from pathlib import Path

import pytest
from services.helper_seats.turn_spend_host import SpendRefused, enabled, run_host_attempt


def env(tmp_path, **extra):
    values = {
        "MINIMOI_TURN_SPEND": "1",
        "MINIMOI_TURN_SPEND_ROOT": str(tmp_path / "spend"),
        "MINIMOI_TURN_SPEND_DAILY_CAP": "1",
        "MINIMOI_TURN_SPEND_BOUND_USD": "0.4",
        "MINIMOI_TURN_SPEND_TASK_CAP": "1",
    }
    values.update(extra)
    return values


def test_flag_off_invokes_without_a_ledger(tmp_path):
    calls = []
    reservation, result = run_host_attempt(
        caller="MC", work_ref="w", attempt_ref="a0", route_ref="api",
        invoke=lambda: calls.append("go") or "ok",
        environ={"MINIMOI_TURN_SPEND_ROOT": str(tmp_path)})
    assert reservation is None
    assert result == "ok"
    assert calls == ["go"]
    assert list(tmp_path.rglob("*.json")) == []
    assert enabled({}) is False


def test_flag_on_without_bounds_refuses_before_invoke():
    calls = []
    with pytest.raises(SpendRefused, match="not supplied"):
        run_host_attempt(
            caller="CoS", work_ref="w", attempt_ref="a0", route_ref="api",
            invoke=lambda: calls.append("go") or "ok",
            environ={"MINIMOI_TURN_SPEND": "1"})
    assert calls == []


def test_flag_on_reserves_then_invokes(tmp_path):
    reservation, result = run_host_attempt(
        caller="voice", work_ref="w", attempt_ref="a0", route_ref="api",
        invoke=lambda: {"ok": True},
        environ=env(tmp_path))
    assert result == {"ok": True}
    assert reservation is not None
    row = __import__("json").loads(reservation.path.read_text())
    assert row["actual_usd"] is None
    assert Path(env(tmp_path)["MINIMOI_TURN_SPEND_ROOT"]).exists()


def test_cap_blocks_a_second_caller(tmp_path):
    run_host_attempt(
        caller="MC", work_ref="w", attempt_ref="a0", route_ref="api",
        invoke=lambda: "first",
        environ=env(tmp_path, MINIMOI_TURN_SPEND_DAILY_CAP="0.5", MINIMOI_TURN_SPEND_BOUND_USD="0.4"))
    calls = []
    with pytest.raises(SpendRefused):
        run_host_attempt(
            caller="CoS", work_ref="other", attempt_ref="a1", route_ref="api",
            invoke=lambda: calls.append("go") or "second",
            task_id="other",
            environ=env(tmp_path, MINIMOI_TURN_SPEND_DAILY_CAP="0.5", MINIMOI_TURN_SPEND_BOUND_USD="0.4"))
    assert calls == []
