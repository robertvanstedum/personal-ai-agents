"""MC chat completions go through TurnSpend when the flag is on."""
from minimoi_portal.guild_ui.mc.openclaw import OpenClawMasterCraftsman, classify_failure, _SpendBlocked


class Req:
    conversation_id = "conv"
    correlation_id = "corr"
    text = "hello"
    context = None
    route = None


class Ok:
    status_code = 200
    text = '{"choices":[{"message":{"content":"hi"},"finish_reason":"stop"}]}'
    headers = {}


def test_spend_blocked_classifies_as_cap():
    assert classify_failure(_SpendBlocked.status_code, _SpendBlocked.text) == ("unavailable", "cap_reached")


def test_flag_on_without_bounds_does_not_post(monkeypatch):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.delenv("MINIMOI_TURN_SPEND_ROOT", raising=False)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        return Ok()

    mc = OpenClawMasterCraftsman("http://mc-relay:8790/v1", "token", http_get=lambda *a, **k: None, http_post=post)
    result = mc._attempt(Req(), None, {})
    assert result.failure_class == "cap_reached"
    assert calls == []
