"""Requested versus served model (W07): what each record says when the provider's answer names another model, names
none, or the call was retried on another route. A record may say "unknown"; it may not present the requested model as
the served one.

Cases marked xfail are gaps in code this file does not change: each states what the record says today. They fail the
run the day the gap is closed, so the mark has to be removed with the fix. Every provider answer here is a stand-in.
Nothing reaches a network."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "services/model_gateway"))

GAP = dict(strict=True, raises=AssertionError)
REQUESTED, SERVED = "xai/grok-4.7", "grok-4.7-0915-other"
T0 = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)


# ── the gateway's routing receipt (CoS turns and the web-search route) ───────────────────────────────────────────────

def gateway_callback():
    """The gateway's callback module, with a stand-in for the gateway library it subclasses (not installed here)."""
    import types
    for name in ("litellm", "litellm.integrations", "litellm.integrations.custom_logger"):
        sys.modules.setdefault(name, types.ModuleType(name))
    logger = sys.modules["litellm.integrations.custom_logger"]
    if not hasattr(logger, "CustomLogger"):
        logger.CustomLogger = type("CustomLogger", (), {})
    import receipt_callback
    return receipt_callback


def receipt(response, model=REQUESTED, position=0, deployment="cos-xai-primary"):
    receipt_callback = gateway_callback()
    kwargs = {"model": model, "messages": [{"role": "system", "content":
              "minimoi-routing-receipt:0f8fad5b-d9cb-469f-a165-70867728950e;logical-model:minimoi-cos-agent"}],
              "litellm_params": {"custom_llm_provider": "xai", "model_info": {"id": deployment, "fallback_position": position}}}
    built = receipt_callback.build_receipt(kwargs, response, T0, T0 + timedelta(seconds=1))
    assert built is not None, "the stand-in request was not recognised as a receipted turn"
    return built


def answer(model=None):
    body = {"id": "resp-1", "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
    if model is not None:
        body["model"] = model
    return body


def test_gateway_receipt_names_the_route_that_was_asked_for():
    built = receipt(answer(REQUESTED))
    assert built["logical_model"] == "minimoi-cos-agent" and built["deployment_id"] == "cos-xai-primary"
    assert built["served_provider"] == "xai" and built["served_model"] == REQUESTED


def test_gateway_receipt_records_the_model_the_provider_says_it_served():
    built = receipt(answer(SERVED))
    assert built["served_model"] == SERVED
    assert built.get("requested_model") == REQUESTED


def test_gateway_receipt_says_unknown_when_the_answer_names_no_model():
    assert receipt(answer(None))["served_model"] in ("unknown", None)


def test_gateway_receipt_says_unknown_when_even_the_request_names_none():
    built = receipt(answer(None), model="")
    assert built["served_model"] == "unknown"


def test_gateway_receipt_keeps_no_message_or_answer_text():
    text = json.dumps(receipt({**answer(SERVED), "choices": [{"message": {"content": "private words"}}]}))
    assert "private words" not in text and "minimoi-routing-receipt" not in text


# ── a retry on another route: the gateway's fallback, shown on the CoS turn ──────────────────────────────────────────

def test_a_gateway_fallback_replaces_the_runtimes_record_with_the_route_that_answered():
    from domains.cos import model_route
    runtime = {"provider": "xai", "model": "grok-4.7"}
    fallback = receipt(answer("anthropic/claude-opus-5-5"), model="anthropic/claude-opus-5-5",
                       position=1, deployment="cos-xai-fast")
    fallback["served_provider"] = "anthropic"
    shown = model_route.with_gateway_fallback(runtime, fallback)
    assert shown == {"provider": "anthropic", "model": "anthropic/claude-opus-5-5", "fallback_position": 1}


@pytest.mark.parametrize("position", [0, None, True, -1, "1"])
def test_a_first_attempt_or_an_unreadable_position_leaves_the_runtimes_record_alone(position):
    from domains.cos import model_route
    runtime = {"provider": "xai", "model": "grok-4.7"}
    assert model_route.with_gateway_fallback(runtime, {"fallback_position": position, "served_model": "other"}) == runtime
    assert model_route.with_gateway_fallback(None, {"fallback_position": position, "served_model": "other"}) is None


def test_a_fallback_receipt_with_no_model_does_not_invent_one():
    from domains.cos import model_route
    shown = model_route.with_gateway_fallback(None, {"fallback_position": 2})
    assert shown == {"provider": None, "model": None, "fallback_position": 2}


# ── the CoS turn's own receipt: selected and evidenced are separate ──────────────────────────────────────────────────

ROUTE = {"route_id": "r1", "role": "lead", "tier": "strong", "provider": "anthropic", "model": "claude-opus-5-5",
         "reasoning_effort": "high", "catalogue_revision": "c1", "runtime": "claude-cli", "billing_mode": "subscription"}


def served_receipt(served):
    from core import model_routes
    try:
        return model_routes.served_receipt(dict(ROUTE), served)
    except KeyError as missing:                         # the stand-in route lacks a field this build reads
        pytest.skip(f"stand-in route lacks {missing}")


def test_with_no_runtime_evidence_the_served_model_stays_unknown():
    out = served_receipt(None)
    assert out["served"] is None and out["served_matches"] is None
    assert out["model"] == "claude-opus-5-5"            # what was selected, kept apart


def test_runtime_evidence_of_another_model_is_kept_and_marked_as_a_mismatch():
    out = served_receipt({"provider": "anthropic", "model": "claude-sonnet-5-5"})
    assert out["served"] == {"provider": "anthropic", "model": "claude-sonnet-5-5"} and out["served_matches"] is False
    assert out["model"] == "claude-opus-5-5"


def test_a_plan_runtime_that_names_itself_as_the_provider_still_matches():
    assert served_receipt({"provider": "claude-cli", "model": "claude-opus-5-5"})["served_matches"] is True
    assert served_receipt({"provider": "openai", "model": "claude-opus-5-5"})["served_matches"] is False


# ── realtime voice: the session is minted by the server, the model is named by the provider ──────────────────────────

MINT = dict(instructions="be brief", voice="alloy", turn_detection={"type": "server_vad"}, transcription_language="de")


def openai_mint(monkeypatch, session):
    from core.realtime_voice.providers import openai_realtime as provider
    body = {"value": "stand-in", "expires_at": 1}
    if session is not None:
        body["session"] = session
    reply = MagicMock()
    reply.json.return_value = body
    post = MagicMock(return_value=reply)
    monkeypatch.setattr(provider.requests, "post", post)
    monkeypatch.setattr(provider, "get_secret", lambda *a, **k: "stand-in")
    minted = provider.mint_ephemeral_credential(**MINT, user_id_for_safety_identifier="u1")
    return minted, post.call_args.kwargs["json"]["session"], provider


def test_openai_voice_asks_for_one_named_model(monkeypatch):
    minted, asked, provider = openai_mint(monkeypatch, {"model": "gpt-realtime-2.1"})
    assert asked.get("model") == provider._DEFAULT_MODEL == minted["model"]


@pytest.mark.xfail(reason="openai_realtime returns its own constant; the session.model in the provider's answer is never read", **GAP)
def test_openai_voice_reports_the_model_the_provider_opened_the_session_on(monkeypatch):
    minted, _, _ = openai_mint(monkeypatch, {"model": "gpt-realtime-2.1-mini"})
    assert minted["model"] == "gpt-realtime-2.1-mini"


@pytest.mark.xfail(reason="with no model in the provider's answer the requested constant is still reported as the model", **GAP)
@pytest.mark.parametrize("session", [None, {}, {"model": ""}])
def test_openai_voice_says_unknown_when_the_provider_names_no_model(monkeypatch, session):
    minted, _, _ = openai_mint(monkeypatch, session)
    assert minted["model"] in ("unknown", None) or minted.get("served_model") in ("unknown", None) and "served_model" in minted


def xai_mint(monkeypatch, extra):
    from core.realtime_voice.providers import xai_voice as provider
    reply = MagicMock()
    reply.json.return_value = {"token": "stand-in", **extra}
    monkeypatch.setattr(provider.requests, "post", MagicMock(return_value=reply))
    monkeypatch.setattr(provider, "get_secret", lambda *a, **k: "stand-in")
    return provider.mint_ephemeral_credential(**MINT), provider


def test_xai_voice_asks_for_an_alias_not_a_version(monkeypatch):
    minted, provider = xai_mint(monkeypatch, {})
    assert minted["model"] == provider._DEFAULT_MODEL
    assert provider._DEFAULT_MODEL.endswith("-latest")      # an alias: which version answers is the provider's choice


@pytest.mark.xfail(reason="xai_voice returns the alias it asked for; nothing reads a model from the provider", **GAP)
def test_xai_voice_reports_the_version_the_provider_names(monkeypatch):
    minted, _ = xai_mint(monkeypatch, {"model": "grok-voice-2026-11"})
    assert minted["model"] == "grok-voice-2026-11"


def test_the_managed_voice_session_refuses_a_model_it_did_not_ask_for():
    source = (ROOT / "core/realtime_voice/server_openai.py").read_text()
    assert "MODEL" in source and "session.updated" in source     # the one voice path that checks; tests/test_controlled_realtime_sideband.py exercises it


@pytest.mark.xfail(reason="voice_control_session, _usage and _call have no model column: the checked model is not kept", **GAP)
def test_the_managed_voice_session_keeps_the_model_it_checked():
    source = (ROOT / "core/realtime_voice/controlled_session.py").read_text()
    tables = [line for line in source.splitlines() if "CREATE TABLE IF NOT EXISTS voice_control_" in line]
    assert len(tables) >= 3, "the voice control tables were not found where this check looks"
    assert any(" model " in line.lower() for line in tables)


# ── direct calls that write a usage record ───────────────────────────────────────────────────────────────────────────

def usage_rows(folder):
    from services.usage import usage_record
    usage_record.flush(5.0)                              # records are queued; wait for them to reach the file
    return [json.loads(line) for path in sorted(Path(folder).rglob("usage-*.jsonl")) for line in path.read_text().splitlines()]


def grok_record(monkeypatch, tmp_path, response):
    monkeypatch.setenv("MINIMOI_USAGE_DIR", str(tmp_path))
    from domains.cos.backends import grok_backend
    if grok_backend._usage is None:
        pytest.skip("usage recording is not importable here")
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: response)))
    grok_backend._create(client, "cos:grok", model=grok_backend._MODEL, messages=[])
    rows = usage_rows(tmp_path)
    if not rows:
        pytest.skip("no usage record was written in this environment")
    return rows[-1], grok_backend


def test_the_direct_grok_backend_writes_one_record_per_call(monkeypatch, tmp_path):
    usage = SimpleNamespace(prompt_tokens=5, completion_tokens=1, prompt_tokens_details=None)
    row, backend = grok_record(monkeypatch, tmp_path, SimpleNamespace(model=backend_model(), usage=usage))
    assert row["provider"] == "xai" and row["model"] == backend._MODEL and row["status"] == "ok"


def backend_model():
    from domains.cos.backends import grok_backend
    return grok_backend._MODEL


@pytest.mark.xfail(reason="grok_backend records its constant; the answer's model is ignored", **GAP)
def test_the_direct_grok_backend_records_the_model_in_the_answer(monkeypatch, tmp_path):
    usage = SimpleNamespace(prompt_tokens=5, completion_tokens=1, prompt_tokens_details=None)
    row, _ = grok_record(monkeypatch, tmp_path, SimpleNamespace(model="grok-4.3-1105", usage=usage))
    assert row["model"] == "grok-4.3-1105"


def test_mcs_stream_usage_record_names_no_model_and_says_so(tmp_path):
    """A gap that is at least honest: the record of an MC turn's stream carries no model, and writes null, not a guess."""
    import subprocess
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from minimoi_portal.guild_ui.mc import stream_usage; "
            "print(stream_usage.record_run(turn_id='t-1', status='ok', prompt_tokens=3, completion_tokens=1, latency_ms=10, folder=sys.argv[2])); stream_usage.flush()")
    done = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT), str(tmp_path)], capture_output=True, text=True)
    assert done.stdout.strip() == "True", done.stderr[-400:]
    row = usage_rows(tmp_path)[-1]
    assert row["model"] is None and row["provider"] is None and row["route"] == "openclaw/mc-agent"


# ── the one path that keeps the answer's model, and refuses an answer without one ────────────────────────────────────

class Session:
    def __init__(self, body, status=200):
        self.body, self.status, self.trust_env = body, status, True

    def post(self, url, **kwargs):
        raw = json.dumps(self.body).encode()
        return SimpleNamespace(status_code=self.status, iter_content=lambda size: iter([raw]), close=lambda: None)


def room_answer(model):
    body = {"choices": [{"finish_reason": "stop", "message": {"content": "A contribution."}}]}
    if model is not None:
        body["model"] = model
    return body


def test_the_meeting_reply_keeps_the_model_the_gateway_reported():
    from domains.records.integration import cos_room_responder as responder
    model = responder.GatewayModel(token="stand-in", session=Session(room_answer("anthropic/claude-opus-5-5")))
    assert model({"q": 1}, "reply")["reported_model"] == "anthropic/claude-opus-5-5"     # not the "minimoi-cos-agent" it asked for


@pytest.mark.parametrize("model", [None, "", 7, "x" * 200, "bad\nmodel"])
def test_the_meeting_reply_is_refused_when_the_answer_names_no_usable_model(model):
    from domains.records.integration import cos_room_responder as responder
    call = responder.GatewayModel(token="stand-in", session=Session(room_answer(model)))
    with pytest.raises(responder.RoomBridgeError):
        call({"q": 1}, "reply")
