"""
core/realtime_voice/providers/openai_realtime.py — server-side ephemeral
client secret minting for OpenAI's Realtime API (WebRTC).

Per the approved architecture (Section 2): browser connects to OpenAI
directly via WebRTC using this ephemeral secret. minimoi's backend never
proxies audio -- its only job is minting the short-lived credential with
the session's instructions baked in server-side.

Endpoint/request/response shape verified 2026-07-24 against
https://developers.openai.com/api/docs/guides/realtime-webrtc.
"""
import os
import requests

from core.get_secret import get_secret
from core.realtime_voice.standards import conversation_turn_detection, vocabulary_hint

_CLIENT_SECRETS_URL = "https://api.openai.com/v1/realtime/client_secrets"
_DEFAULT_MODEL = "gpt-realtime-2.1"
_DEFAULT_TRANSCRIPTION_MODEL = "gpt-live-transcribe"
_REQUEST_TIMEOUT_SECONDS = 10


class OpenAIRealtimeError(Exception):
    """``status_code`` is the provider's HTTP status when it answered (None for a timeout or dropped connection); the voice budget releases an allowance only for a 4xx."""

    def __init__(self, message: str = "", status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _require_api_key() -> str:
    """Translate secret-store failures into the provider's public error type."""
    try:
        api_key = get_secret("OPENAI_API_KEY", "openai", "api_key")
    except RuntimeError as error:
        raise OpenAIRealtimeError("OpenAI API key not configured") from error
    if not api_key:
        raise OpenAIRealtimeError("OpenAI API key not configured")
    return api_key


def mint_transcription_credential(
    *,
    transcription_language: str,
    user_id_for_safety_identifier: str,
    transcription_prompt: str | None = None,
    transcription_keywords: list[str] | None = None,
) -> dict:
    """Mint a browser-safe credential for a transcription-only session.

    Memo mode deliberately uses ``type=transcription`` rather than a muted
    voice-agent session. Automatic turn detection is disabled so silence does
    not close or commit the memo; the browser explicitly commits when Robert
    taps stop.
    """
    return _mint_transcription_credential(
        transcription_language=transcription_language,
        user_id_for_safety_identifier=user_id_for_safety_identifier,
        turn_detection=None,
        transcription_delay="medium",
        transcription_prompt=transcription_prompt,
        transcription_keywords=transcription_keywords,
    )


def mint_confer_transcription_credential(
    *,
    transcription_language: str,
    user_id_for_safety_identifier: str,
    transcription_prompt: str | None = None,
    transcription_keywords: list[str] | None = None,
) -> dict:
    """Mint a transcription-only connection for a chained conversation.

    gpt-live-transcribe does not support server/semanticVAD. The browser uses
    its existing local detector and explicitly commits each completed turn.
    No realtime reasoning model, output audio or tools are present.
    """
    return _mint_transcription_credential(
        transcription_language=transcription_language,
        user_id_for_safety_identifier=user_id_for_safety_identifier,
        turn_detection=None,
        transcription_delay="low",
        transcription_prompt=transcription_prompt,
        transcription_keywords=transcription_keywords,
    )


def _mint_transcription_credential(
    *,
    transcription_language: str,
    user_id_for_safety_identifier: str,
    turn_detection: dict | None,
    transcription_delay: str,
    transcription_prompt: str | None,
    transcription_keywords: list[str] | None,
) -> dict:
    api_key = _require_api_key()

    transcription = {
        "model": _DEFAULT_TRANSCRIPTION_MODEL,
        "languages": [transcription_language],
        "delay": transcription_delay,
    }
    if transcription_prompt:
        transcription["prompt"] = transcription_prompt
    if transcription_keywords:
        transcription["keywords"] = transcription_keywords

    payload = {
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    "transcription": transcription,
                    "turn_detection": turn_detection,
                },
            },
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "OpenAI-Safety-Identifier": _hash_user_id(user_id_for_safety_identifier),
    }

    try:
        resp = requests.post(
            _CLIENT_SECRETS_URL,
            json=payload,
            headers=headers,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        raise OpenAIRealtimeError(f"OpenAI transcription credential request failed: {e}", getattr(getattr(e, "response", None), "status_code", None))

    data = resp.json()
    client_secret = data.get("value")
    if not client_secret:
        raise OpenAIRealtimeError("OpenAI response missing client secret value")

    return {
        "provider": "openai",
        "client_secret": client_secret,
        "expires_at": data.get("expires_at"),
        "model": _DEFAULT_TRANSCRIPTION_MODEL,
        "transport": "webrtc",
    }


def noise_reduction(environ=None) -> dict:
    """#651: the provider's input noise reduction, before turn detection and transcription, for every voice host (German,
    Portuguese, CoS, MC). On 16 Nov phone calls in all three apps showed lines nobody said ("Rauchentwicklung.",
    "goodbye") and agent turns cut off mid-sentence; room noise passing server VAD is the hypothesis. Near field is a
    phone or headset held close. It runs on the provider before the model hears the audio, so nothing waits here.
    ``MINIMOI_VOICE_NOISE_REDUCTION``: near_field (default), far_field, or off."""
    env = os.environ if environ is None else environ
    kind = str(env.get("MINIMOI_VOICE_NOISE_REDUCTION", "near_field") or "near_field").strip().lower()
    if kind in ("off", "0", "none", "false"):
        return {}
    return {"noise_reduction": {"type": kind if kind in ("near_field", "far_field") else "near_field"}}


def mint_ephemeral_credential(
    *,
    instructions: str,
    voice: str,
    turn_detection: dict,
    transcription_language: str | None,
    user_id_for_safety_identifier: str,
    tools: list[dict] | None = None,
    tool_choice: str | None = None,
    transcription_prompt: str | None = None,
    transcription_vocabulary: tuple[str, ...] | None = None,
    model: str | None = None,
) -> dict:
    """Requests a short-lived client secret from OpenAI, with the session's
    instructions and turn-detection config already attached server-side --
    the browser never sends or sees raw instructions.

    ``transcription_language`` None (a bilingual card, Spec 165 D19): the
    transcription names no single language; ``transcription_prompt`` is the
    faithful-transcription hint. ``transcription_vocabulary`` (a direct-path
    host only, A4-2): MiniMoi's names and command words, added to that prompt
    as one sentence (standards.vocabulary_hint), the transcription's only
    hint field. German and Portuguese pass a language and neither, and their
    session is as before.

    ``model`` None: this module's default. The caller has checked any other
    value against capabilities.realtime_models; it is not checked here.

    Returns the minimum connection material the browser adapter needs:
    {"client_secret": ..., "expires_at": ..., "model": ...}. Never returns
    the long-lived OPENAI_API_KEY.
    """
    api_key = _require_api_key()
    prompt = " ".join(part for part in (transcription_prompt,
                                        vocabulary_hint(transcription_vocabulary) if transcription_vocabulary else None)
                      if part)

    session = {
            "type": "realtime",
            "model": model or _DEFAULT_MODEL,
            # The completed transcription event then carries token logprobs. The page
            # turns those into a confidence score. No logprobs means no score.
            "include": ["item.input_audio_transcription.logprobs"],
            "instructions": instructions,
            "audio": {
                "output": {"voice": voice},
                "input": {
                    **noise_reduction(),
                    "turn_detection": turn_detection,
                    "transcription": {
                        "model": "gpt-4o-transcribe",
                        **({"language": transcription_language} if transcription_language is not None else {}),
                        **({"prompt": prompt} if prompt else {}),
                    },
                },
            },
    }
    if tools:
        session["tools"] = tools
        session["tool_choice"] = tool_choice or "auto"
    payload = {"session": session}
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        # Hashed, not the raw user id -- OpenAI's own recommended pattern
        # for the safety-identifier header, avoids sending an internal ID
        # verbatim to a third party.
        "OpenAI-Safety-Identifier": _hash_user_id(user_id_for_safety_identifier),
    }

    try:
        resp = requests.post(
            _CLIENT_SECRETS_URL, json=payload, headers=headers,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        raise OpenAIRealtimeError(f"OpenAI ephemeral credential request failed: {e}", getattr(getattr(e, "response", None), "status_code", None))

    data = resp.json()
    client_secret = data.get("value")
    if not client_secret:
        raise OpenAIRealtimeError("OpenAI response missing client secret value")
    session = data.get("session") if isinstance(data, dict) else None
    named = session.get("model") if isinstance(session, dict) else None
    served = named.strip() if isinstance(named, str) and named.strip() and "\n" not in named else "unknown"

    return {
        "provider": "openai",
        "client_secret": client_secret,
        "expires_at": data.get("expires_at"),
        "requested_model": model or _DEFAULT_MODEL,     # what the secret was minted for
        "served_model": served,                # what the answer names, or "unknown": for the record
    }


def _hash_user_id(user_id: str) -> str:
    import hashlib
    return hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()
