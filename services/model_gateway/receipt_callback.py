"""LiteLLM callback that emits sanitized, correlation-safe routing receipts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
import re
import urllib.request
from uuid import NAMESPACE_URL, uuid4, uuid5

from litellm.integrations.custom_logger import CustomLogger


_RECEIPT_PATTERN = re.compile(
    r"minimoi-routing-receipt:([0-9a-fA-F-]{36});"
    r"logical-model:([a-z0-9._-]+)"
)

# Gateway-owned capabilities do not share the conversational turn marker, but
# their successful serving costs still belong in the same sanitized ledger.
_OPERATIONAL_ROUTES = {
    "cos-xai-bounded-web-search": "minimoi-cos-web-search",
}


def _model_dump(value) -> dict:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    return {}


def _first(*values):
    return next((value for value in values if value is not None), None)


def _message_text(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    return ""


def _receipt_identity(kwargs: dict) -> tuple[str, str] | None:
    candidates = [kwargs.get("messages")]
    litellm_params = kwargs.get("litellm_params") or {}
    proxy_request = litellm_params.get("proxy_server_request") or {}
    candidates.append((proxy_request.get("body") or {}).get("messages"))
    for messages in candidates:
        if not isinstance(messages, list):
            continue
        for message in messages:
            match = _RECEIPT_PATTERN.search(_message_text(message))
            if match:
                return match.group(1).lower(), match.group(2)
    return None


UNKNOWN = "unknown"
_SAFE_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def served_from(value) -> str:
    if not isinstance(value, str):
        return UNKNOWN
    text = value.strip()
    if not text or "\n" in text or "\r" in text or len(text) > 128:
        return UNKNOWN
    if not _SAFE_MODEL.fullmatch(text):
        return UNKNOWN
    return text


def served_from_object(obj, attr="model") -> str:
    if obj is None:
        return UNKNOWN
    if isinstance(obj, dict):
        return served_from(obj.get(attr))
    return served_from(getattr(obj, attr, None))


def _requested_model(kwargs: dict) -> str:
    return served_from(kwargs.get("model"))


def _served_from_response(response: dict, response_obj) -> str:
    if isinstance(response, dict) and "model" in response:
        return served_from(response.get("model"))
    if response_obj is not None and response_obj is not response:
        return served_from_object(response_obj, "model")
    return UNKNOWN


def _provider(kwargs: dict) -> str:
    requested = str(kwargs.get("model") or "").strip()
    litellm_params = kwargs.get("litellm_params") or {}
    provider = str(litellm_params.get("custom_llm_provider") or "").strip()
    model_info = litellm_params.get("model_info") or {}
    base_model = str(model_info.get("base_model") or "").strip()
    if not provider:
        # The /v1/responses path (the web-search route) leaves litellm_params
        # without custom_llm_provider; LiteLLM still passes it at the top level.
        provider = str(kwargs.get("custom_llm_provider") or "").strip()
    if not provider and "/" in requested:
        provider = requested.split("/", 1)[0]
    if not provider and "/" in base_model:
        provider = base_model.split("/", 1)[0]
    return provider or UNKNOWN


def _operational_identity(kwargs: dict, response: dict) -> tuple[str, str] | None:
    litellm_params = kwargs.get("litellm_params") or {}
    model_info = litellm_params.get("model_info") or {}
    deployment_id = str(model_info.get("id") or "")
    logical_model = _OPERATIONAL_ROUTES.get(deployment_id)
    if logical_model is None:
        return None

    # Responses API ids are provider-generated and stable. Use one only as an
    # opaque deduplication seed; never include request or response content.
    response_id = str(response.get("id") or "").strip()
    receipt_id = (
        uuid5(NAMESPACE_URL, f"minimoi:{deployment_id}:{response_id}")
        if response_id
        else uuid4()
    )
    return str(receipt_id), logical_model


def build_receipt(kwargs: dict, response_obj, start_time, end_time) -> dict | None:
    """Build a strict receipt without retaining messages or response content."""
    response = _model_dump(response_obj)
    identity = _receipt_identity(kwargs) or _operational_identity(kwargs, response)
    if identity is None:
        return None
    receipt_id, logical_model = identity
    litellm_params = kwargs.get("litellm_params") or {}
    metadata = litellm_params.get("metadata") or {}
    model_info = litellm_params.get("model_info") or {}
    provider = _provider(kwargs)
    served_model = _served_from_response(response, response_obj)
    usage = _model_dump(response.get("usage") or getattr(response_obj, "usage", {}))
    # The /v1/responses path can arrive without a usage block LiteLLM has
    # normalized; its standard logging object carries the counted tokens.
    logged = kwargs.get("standard_logging_object") or {}
    latency_ms = max(0.0, (end_time - start_time).total_seconds() * 1000)
    return {
        "receipt_id": receipt_id,
        "occurred_at": end_time.astimezone(timezone.utc).isoformat(),
        "logical_model": logical_model,
        "deployment_id": (
            str(model_info.get("id")) if model_info.get("id") is not None else None
        ),
        "served_provider": provider,
        "requested_model": _requested_model(kwargs),
        "served_model": served_model,
        "latency_ms": round(latency_ms, 3),
        "input_tokens": _first(usage.get("prompt_tokens"), usage.get("input_tokens"), logged.get("prompt_tokens")),
        "output_tokens": _first(
            usage.get("completion_tokens"), usage.get("output_tokens"), logged.get("completion_tokens")
        ),
        "total_tokens": _first(usage.get("total_tokens"), logged.get("total_tokens")),
        "cost_usd": kwargs.get("response_cost"),
        "fallback_position": model_info.get("fallback_position"),
        "fallback_reason": (
            "prior route failed"
            if isinstance(model_info.get("fallback_position"), int)
            and model_info["fallback_position"] > 0
            else None
        ),
    }


class MinimoIRoutingReceiptCallback(CustomLogger):
    """Send one authenticated receipt after the serving route succeeds."""

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        receipt = build_receipt(kwargs, response_obj, start_time, end_time)
        endpoint = os.environ.get("MINIMOI_RECEIPT_ENDPOINT", "")
        token = os.environ.get("MINIMOI_RECEIPT_KEY", "")
        if receipt is None or not endpoint or not token:
            return

        def _post() -> None:
            body = json.dumps(receipt, separators=(",", ":")).encode("utf-8")
            request = urllib.request.Request(
                endpoint,
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                response.read(256)

        await asyncio.to_thread(_post)


receipt_callback = MinimoIRoutingReceiptCallback()
