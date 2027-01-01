"""Provider capabilities for the platform-owned voice layer.

Domains select an interaction mode and locale. They do not decide how a
provider transports audio or authenticates a browser connection. Keeping that
contract here prevents provider-specific branches from spreading into German,
Portuguese, or future domain pages.
"""
from dataclasses import asdict, dataclass
import os
import re

from core.realtime_voice.config import ALLOWED_PROVIDERS
from core.realtime_voice.providers import openai_realtime, xai_voice


MEMO_MODE = "memo"
AGENT_CONVERSATION_MODE = "agent_conversation"

# Spec 165 §5.1 and §7, as amended for Robert's C2 decision of 28 Oct 2026 ("A: tie by construction"), and by confirm by
# voice, v3 (V3_BUILD_BRIEF.md: "the app acts; the voice only talks"). Two values, each reviewed:
#
# MODEL_ACTIONS: the providers whose direct voice may act on the model's own call. Under v3 none: no provider's model is
# given an action tool, a call that arrives anyway does nothing, and the app acts only after Robert's spoken yes (or a tap
# on Check), the same on both providers. I6 ("no model action where the page cannot name the owner") now holds trivially.
MODEL_ACTIONS = {"openai": False, "xai": False}
# PAGE_RESPONSES: the providers whose direct page creates every response (A1's binding, kept: the provider names the
# committed item, input_audio_buffer.committed's item_id, and lets the page create responses, create_response false with
# barge-in still on). OpenAI only: xAI answers every utterance by itself whatever it is told (live probes, 28 Oct). On
# OpenAI each committed item's one response now waits for its server decision (at most 1.5 s on the page).
PAGE_RESPONSES = {"openai": True, "xai": False}


def model_actions(provider: str) -> bool:
    """Whether a direct voice session on ``provider`` may act on the model's own call (MODEL_ACTIONS): never, under v3."""
    return MODEL_ACTIONS.get(provider) is True


def page_responses(provider: str) -> bool:
    """Whether the direct page creates every response on ``provider`` (PAGE_RESPONSES)."""
    return PAGE_RESPONSES.get(provider) is True


@dataclass(frozen=True)
class ProviderCapability:
    provider: str
    label: str
    streaming_transcription: bool
    streaming_speech: bool
    browser_transport: str
    browser_direct_ephemeral_auth: bool
    server_proxy_required: bool
    supported_locales: tuple[str, ...]
    memo_available: bool
    agent_conversation_available: bool
    unavailable_reason: str | None = None

    def public_dict(self) -> dict:
        data = asdict(self)
        data["supported_locales"] = list(self.supported_locales)
        return data


_CAPABILITIES = {
    "openai": ProviderCapability(
        provider="openai",
        label="OpenAI",
        streaming_transcription=True,
        streaming_speech=True,
        browser_transport="webrtc",
        browser_direct_ephemeral_auth=True,
        server_proxy_required=False,
        supported_locales=("de-AT", "en-US", "pt-BR"),
        memo_available=True,
        agent_conversation_available=True,
    ),
    "xai": ProviderCapability(
        provider="xai",
        label="Grok",
        streaming_transcription=True,
        streaming_speech=True,
        browser_transport="websocket",
        browser_direct_ephemeral_auth=True,
        server_proxy_required=False,
        supported_locales=("de-AT", "en-US", "pt-BR"),
        memo_available=False,
        agent_conversation_available=True,
    ),
}


# The realtime models a lesson may run on (specs/realtime-model-switching-2026-12-30.md), one list for German and
# Portuguese. Only the two ids this repository has used are here. Another variant is not listed as "coming": a host adds
# one after checking it against the provider's current list and price, with
#   VOICE_REALTIME_MODELS_EXTRA=provider:model-id:Label[,provider:model-id:Label...]
# MC and CoS do not read this list; their calls keep the provider's default.
MODELS_EXTRA_SETTING = "VOICE_REALTIME_MODELS_EXTRA"
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_MAX_EXTRA_MODELS = 12


@dataclass(frozen=True)
class RealtimeModel:
    provider: str
    id: str
    label: str
    default: bool = False
    enabled: bool = True


_REALTIME_MODELS = (
    RealtimeModel("openai", openai_realtime._DEFAULT_MODEL, openai_realtime._DEFAULT_MODEL, default=True),
    RealtimeModel("xai", xai_voice._DEFAULT_MODEL, xai_voice._DEFAULT_MODEL, default=True),
)
_REALTIME_PROVIDER_LABELS = {"openai": "OpenAI Realtime", "xai": "Grok Voice"}


class RealtimeModelError(ValueError):
    """The model asked for is not on this host's list for that provider. The message is for the page."""


def _extra_models(environ) -> list[RealtimeModel]:
    """The host's additions. An entry that does not hold its shape is left out and named in the log by position, so one
    slip in the setting never takes the working models away."""
    found = []
    raw = str(environ.get(MODELS_EXTRA_SETTING, "") or "")
    for number, entry in enumerate((part.strip() for part in raw.split(",") if part.strip()), start=1):
        provider, _, rest = entry.partition(":")
        model, _, label = rest.partition(":")
        provider, model, label = provider.strip(), model.strip(), " ".join(label.split())[:60]
        if provider not in ALLOWED_PROVIDERS or not _MODEL_ID.fullmatch(model) or len(found) >= _MAX_EXTRA_MODELS:
            print(f"[realtime_voice] {MODELS_EXTRA_SETTING}: entry {number} is not provider:model-id:Label and is ignored", flush=True)
            continue
        found.append(RealtimeModel(provider, model, label or model))
    return found


def realtime_models(provider: str, environ=None) -> list[RealtimeModel]:
    """The provider's enabled realtime models on this host, its default first. A repeated id is listed once."""
    listed, seen = [], set()
    for model in (*_REALTIME_MODELS, *_extra_models(os.environ if environ is None else environ)):
        if model.provider == provider and model.enabled and model.id not in seen:
            seen.add(model.id)
            listed.append(model)
    return listed


def resolve_realtime_model(provider: str, requested, environ=None) -> str:
    """The id to start ``provider`` with. Raises RealtimeModelError for a model that is not enabled for it."""
    if not isinstance(requested, str) or requested not in {model.id for model in realtime_models(provider, environ)}:
        raise RealtimeModelError("this realtime model is not available for this provider; choose another one")
    return requested


def realtime_choices(locale: str, environ=None) -> list[dict]:
    """What a lesson page offers, provider by provider: {provider, model, label, default}. The label always names the exact
    id, also where the host gave the model a name of its own."""
    choices = []
    for capability in providers_for_mode(AGENT_CONVERSATION_MODE, locale):
        for model in realtime_models(capability.provider, environ):
            name = model.id if model.label == model.id else f"{model.label} ({model.id})"
            choices.append({"provider": capability.provider, "model": model.id, "default": model.default,
                            "label": f"{_REALTIME_PROVIDER_LABELS[capability.provider]} · {name}"})
    return choices


def get_provider_capability(provider: str) -> ProviderCapability:
    if provider not in ALLOWED_PROVIDERS:
        raise ValueError(f"Unknown voice provider: {provider!r}")
    return _CAPABILITIES[provider]


def providers_for_mode(mode: str, locale: str, *, available_only: bool = True) -> list[ProviderCapability]:
    if mode not in {MEMO_MODE, AGENT_CONVERSATION_MODE}:
        raise ValueError(f"Unknown voice mode: {mode!r}")

    availability_field = (
        "memo_available" if mode == MEMO_MODE else "agent_conversation_available"
    )
    providers = [
        capability
        for capability in _CAPABILITIES.values()
        if capability.streaming_transcription
        and (mode != AGENT_CONVERSATION_MODE or capability.streaming_speech)
        and locale in capability.supported_locales
        and (getattr(capability, availability_field) or not available_only)
    ]
    return sorted(providers, key=lambda item: item.provider)


def resolve_memo_provider(requested: str | None, locale: str) -> ProviderCapability:
    available = providers_for_mode(MEMO_MODE, locale)
    available_by_name = {capability.provider: capability for capability in available}

    if requested:
        if requested not in ALLOWED_PROVIDERS:
            raise ValueError(f"Unknown voice provider: {requested!r}")
        if requested not in available_by_name:
            capability = get_provider_capability(requested)
            raise ProviderUnavailableError(
                capability.unavailable_reason or f"{requested} is unavailable for memo mode"
            )
        return available_by_name[requested]

    configured = os.environ.get("VOICE_MEMO_PROVIDER_DEFAULT", "openai")
    if configured in available_by_name:
        return available_by_name[configured]
    if not available:
        raise ProviderUnavailableError("No voice provider is available for memo mode")
    return available[0]


def resolve_agent_conversation_provider(
    requested: str | None,
    locale: str,
) -> ProviderCapability:
    available = providers_for_mode(AGENT_CONVERSATION_MODE, locale)
    available_by_name = {capability.provider: capability for capability in available}

    if requested:
        if requested not in ALLOWED_PROVIDERS:
            raise ValueError(f"Unknown voice provider: {requested!r}")
        if requested not in available_by_name:
            capability = get_provider_capability(requested)
            raise ProviderUnavailableError(
                capability.unavailable_reason
                or f"{requested} is unavailable for agent conversation mode"
            )
        return available_by_name[requested]

    configured = os.environ.get("VOICE_CONFER_PROVIDER_DEFAULT", "openai")
    if configured in available_by_name:
        return available_by_name[configured]
    if not available:
        raise ProviderUnavailableError(
            "No voice provider is available for agent conversation mode"
        )
    return available[0]


class ProviderUnavailableError(RuntimeError):
    pass
