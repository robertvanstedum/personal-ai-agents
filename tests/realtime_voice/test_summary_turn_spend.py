"""Voice summary and intent refuse before the gateway when TurnSpend is on without bounds."""
from core.realtime_voice.intent_gateway import GatewayIntent
from core.realtime_voice.summary_gateway import GatewaySummary


def test_summary_flag_on_without_bounds_does_not_post(monkeypatch):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.delenv("MINIMOI_TURN_SPEND_ROOT", raising=False)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise AssertionError("gateway must not be reached")

    client = GatewaySummary("voice-summary-mc", environ={"MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC": "k"}, http_post=post)
    text, error = client("sys", "prompt")
    assert text is None
    assert error == "cap_reached"
    assert calls == []


def test_intent_flag_on_without_bounds_stays_chat(monkeypatch):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.delenv("MINIMOI_TURN_SPEND_ROOT", raising=False)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise AssertionError("gateway must not be reached")

    client = GatewayIntent(
        "voice-summary-mc", {"name": "MC", "short": "MC"},
        environ={"MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC": "k"}, http_post=post)
    assert client("please note this") == "chat"
    assert calls == []
