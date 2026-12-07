from unittest.mock import Mock, patch

import pytest

from core.realtime_voice.providers import openai_realtime, xai_voice


def _response(payload):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


def test_openai_ephemeral_session_requests_input_transcription():
    with (
        patch("core.realtime_voice.providers.openai_realtime.get_secret", return_value="secret"),
        patch(
            "core.realtime_voice.providers.openai_realtime.requests.post",
            return_value=_response({"value": "ephemeral", "expires_at": 123}),
        ) as post,
    ):
        openai_realtime.mint_ephemeral_credential(
            instructions="instructions",
            voice="cedar",
            turn_detection={"type": "server_vad"},
            transcription_language="de",
            user_id_for_safety_identifier="3",
        )

    session = post.call_args.kwargs["json"]["session"]
    transcription = session["audio"]["input"]["transcription"]
    assert transcription == {"model": "gpt-4o-transcribe", "language": "de"}
    assert session["include"] == ["item.input_audio_transcription.logprobs"]


def test_openai_memo_uses_transcription_only_session_without_turn_detection():
    with (
        patch("core.realtime_voice.providers.openai_realtime.get_secret", return_value="secret"),
        patch(
            "core.realtime_voice.providers.openai_realtime.requests.post",
            return_value=_response({"value": "ephemeral", "expires_at": 123}),
        ) as post,
    ):
        result = openai_realtime.mint_transcription_credential(
            transcription_language="pt",
            user_id_for_safety_identifier="42",
            transcription_prompt="Portuguese journal dictation.",
            transcription_keywords=["Meu Português", "Escrita"],
        )

    session = post.call_args.kwargs["json"]["session"]
    assert session["type"] == "transcription"
    assert session["audio"]["input"]["turn_detection"] is None
    assert session["audio"]["input"]["transcription"] == {
        "model": "gpt-live-transcribe",
        "languages": ["pt"],
        "delay": "medium",
        "prompt": "Portuguese journal dictation.",
        "keywords": ["Meu Português", "Escrita"],
    }
    assert result == {
        "provider": "openai",
        "client_secret": "ephemeral",
        "expires_at": 123,
        "model": "gpt-live-transcribe",
        "transport": "webrtc",
    }


def test_openai_confer_is_transcription_only_with_browser_turn_commits():
    with (
        patch("core.realtime_voice.providers.openai_realtime.get_secret", return_value="secret"),
        patch("core.realtime_voice.providers.openai_realtime.requests.post", return_value=_response({"value":"ephemeral","expires_at":123})) as post,
    ):
        result=openai_realtime.mint_confer_transcription_credential(transcription_language="en",user_id_for_safety_identifier="42")
    # Access the requests mock explicitly; the credential has no speech model,
    # output or tools and cannot produce an alternate assistant answer.
    session=post.call_args.kwargs["json"]["session"]
    assert session=={"type":"transcription","audio":{"input":{"turn_detection":None,"transcription":{"model":"gpt-live-transcribe","languages":["en"],"delay":"low"}}}}
    assert result["model"]=="gpt-live-transcribe"


def test_openai_confer_translates_secret_store_failure():
    with patch(
        "core.realtime_voice.providers.openai_realtime.get_secret",
        side_effect=RuntimeError("secret backend unavailable"),
    ):
        with pytest.raises(
            openai_realtime.OpenAIRealtimeError,
            match="OpenAI API key not configured",
        ):
            openai_realtime.mint_confer_transcription_credential(
                transcription_language="en",
                user_id_for_safety_identifier="42",
            )


def test_xai_session_config_requests_input_transcription():
    with (
        patch("core.realtime_voice.providers.xai_voice.get_secret", return_value="secret"),
        patch(
            "core.realtime_voice.providers.xai_voice.requests.post",
            return_value=_response({"token": "ephemeral"}),
        ),
    ):
        result = xai_voice.mint_ephemeral_credential(
            instructions="instructions",
            voice="rex",
            turn_detection={"type": "server_vad"},
            transcription_language="pt-BR",
        )

    transcription = result["session_config"]["audio"]["input"]["transcription"]
    assert transcription == {"model": "grok-transcribe", "language_hint": "pt-BR"}


# Spec 165 §7, D19 (a): a bilingual card's session names no single language. German and Portuguese pass one, and their
# session is as before (the two tests above).
def test_openai_bilingual_session_names_no_language_and_carries_the_faithful_hint():
    from core.realtime_voice.standards import BILINGUAL_TRANSCRIPTION_HINT
    with (
        patch("core.realtime_voice.providers.openai_realtime.get_secret", return_value="secret"),
        patch("core.realtime_voice.providers.openai_realtime.requests.post",
              return_value=_response({"value": "ephemeral", "expires_at": 123})) as post,
    ):
        openai_realtime.mint_ephemeral_credential(instructions="i", voice="cedar", turn_detection={"type": "server_vad"},
                                                  transcription_language=None, user_id_for_safety_identifier="3",
                                                  transcription_prompt=BILINGUAL_TRANSCRIPTION_HINT)
    transcription = post.call_args.kwargs["json"]["session"]["audio"]["input"]["transcription"]
    assert transcription == {"model": "gpt-4o-transcribe", "prompt": BILINGUAL_TRANSCRIPTION_HINT}


def test_xai_bilingual_session_sends_no_language_hint():
    with (
        patch("core.realtime_voice.providers.xai_voice.get_secret", return_value="secret"),
        patch("core.realtime_voice.providers.xai_voice.requests.post", return_value=_response({"token": "t"})),
    ):
        got = xai_voice.mint_ephemeral_credential(instructions="i", voice="eve", turn_detection={"type": "server_vad"},
                                                  transcription_language=None)
    assert got["session_config"]["audio"]["input"]["transcription"] == {"model": "grok-transcribe"}


def test_the_managed_voice_and_the_direct_path_share_one_hint():
    from core.realtime_voice import controlled_config
    from core.realtime_voice.standards import BILINGUAL_TRANSCRIPTION_HINT
    assert controlled_config.TRANSCRIPTION_HINT is BILINGUAL_TRANSCRIPTION_HINT
