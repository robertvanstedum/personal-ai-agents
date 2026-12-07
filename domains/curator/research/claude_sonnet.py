"""Curator's Claude Sonnet: its name, price and request settings, in one place.

Anthropic retired claude-sonnet-4-5 on 30 Nov 2026 (requests answer 404); claude-sonnet-5-5 is its named replacement.
"""

SONNET_MODEL = "claude-sonnet-5-5"
# Standard USD per token, reviewed 2026-12-06: $2/M input, $10/M output.
SONNET_USD_IN = 2.00 / 1_000_000
SONNET_USD_OUT = 10.00 / 1_000_000

_RETIRED = {"claude-sonnet-4-5", "claude-sonnet-4-5-20250929"}


def current_model(name: str) -> str:
    """``name``, or Sonnet's replacement when a saved config still names the retired one."""
    return SONNET_MODEL if name in _RETIRED else name


def request_options(model: str = SONNET_MODEL) -> dict:
    """Extra ``messages.create`` arguments for ``model``. Sonnet 5.5 thinks unless told not to, and thinking is paid from
    max_tokens, which these callers size for the answer alone. Only Sonnet 5.5 accepts this value."""
    return {"thinking": {"type": "between_tools"}} if model == SONNET_MODEL else {}


def reply_text(response) -> str:
    """The text of a reply. Other blocks may come first. No text (a declined request, say) is an error, never an empty
    analysis saved as a good one."""
    text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text").strip()
    if not text:
        raise ValueError(f"Claude returned no text (stop_reason: {getattr(response, 'stop_reason', None)})")
    return text


def sonnet_cost(input_tokens: int, output_tokens: int) -> float:
    return input_tokens * SONNET_USD_IN + output_tokens * SONNET_USD_OUT
