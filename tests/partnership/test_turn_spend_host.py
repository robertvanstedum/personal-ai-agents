"""Host dispatch for TurnSpend. Fake providers only. Flag off is a no-op."""
from pathlib import Path

import pytest
from services.helper_seats.turn_spend_host import SpendRefused, enabled, run_host_attempt, usage_from_response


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


def test_usage_from_response_takes_cost_usd_only():
    assert usage_from_response({"cost_usd": 0.12}) == 0.12
    assert usage_from_response({"usage": {"cost_usd": 0.05, "prompt_tokens": 9}}) == 0.05
    assert usage_from_response({"usage": {"prompt_tokens": 9, "completion_tokens": 3}}) is None
    assert usage_from_response({"ok": True}) is None
    assert usage_from_response({"cost_usd": -1}) is None
    assert usage_from_response({"cost_usd": False}) is None
    assert usage_from_response({"cost_usd": 0, "usage": {"cost_usd": 0.2}}) is None
    assert usage_from_response({"cost_usd": 0.02, "usage": {"cost_usd": 0.02}}) == 0.02


def test_usage_from_response_does_not_consume_a_stream():
    import io
    import requests
    body = b'data: {"delta":"first"}\n\ndata: [DONE]\n\n'
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "text/event-stream"
    response.raw = io.BytesIO(body)
    assert usage_from_response(response) is None
    assert response.raw.tell() == 0
    assert response.raw.read() == body


def test_usage_from_response_does_not_consume_the_relay_stream_of_master_craftsman():
    """The relay streams NDJSON, and its first line is the run id that tools bind to."""
    import io
    import requests
    body = b'{"t":"run","id":"chatcmpl_1"}\n{"t":"delta","text":"first"}\n'
    for ctype in ("application/x-ndjson; charset=utf-8", "application/json", ""):
        response = requests.Response()
        response.status_code = 200
        if ctype:
            response.headers["Content-Type"] = ctype
        response.raw = io.BytesIO(body)
        assert usage_from_response(response) is None, ctype
        assert response.raw.tell() == 0, ctype
        assert next(response.iter_lines()) == b'{"t":"run","id":"chatcmpl_1"}', ctype


def test_usage_from_response_reads_a_reply_that_was_already_read():
    import requests
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response._content, response._content_consumed = b'{"cost_usd": 0.02}', True
    assert usage_from_response(response) == 0.02


def test_flag_on_settles_when_the_receipt_has_cost_usd(tmp_path):
    reservation, result = run_host_attempt(
        caller="CoS", work_ref="w", attempt_ref="a0", route_ref="api",
        invoke=lambda: {"cost_usd": 0.11, "ok": True},
        environ=env(tmp_path))
    assert result["ok"] is True
    row = __import__("json").loads(reservation.path.read_text())
    assert row["actual_usd"] == 0.11
