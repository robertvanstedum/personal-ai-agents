"""#799: the quiet check's two times, the same for every voice path that asks for it.

The owner's design (5 Dec 2026): "if I don't speak for a long time it asks me if I'm there. waits some more, then stops".
After ``ask_seconds`` with nobody speaking the voice asks whether he is still there; with no word ``end_seconds`` after that
the call ends, visibly, and what was said is kept. The shared controller runs it (quietCheck); the server only says the
times, from the environment, bounded as the controller bounds them. ``MINIMOI_VOICE_QUIET_ASK_SECONDS=0`` turns it off.
"""
from __future__ import annotations

ASK_ENV = "MINIMOI_VOICE_QUIET_ASK_SECONDS"
END_ENV = "MINIMOI_VOICE_QUIET_END_SECONDS"
ASK_DEFAULT, ASK_MIN, ASK_MAX = 120, 20, 600     # the owner, 5 Dec 2026: two minutes, then two more
END_DEFAULT, END_MIN, END_MAX = 120, 10, 300


def _seconds(raw, default, low, high):
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return min(high, max(low, value))


def quiet_check(environ) -> dict | None:
    """{"ask_seconds", "end_seconds"}, or None when the check is off (ask set to 0)."""
    raw_ask = (environ or {}).get(ASK_ENV)
    if raw_ask is not None and str(raw_ask).strip() == "0":
        return None
    return {"ask_seconds": _seconds(raw_ask, ASK_DEFAULT, ASK_MIN, ASK_MAX) if raw_ask is not None else ASK_DEFAULT,
            "end_seconds": _seconds((environ or {}).get(END_ENV), END_DEFAULT, END_MIN, END_MAX)
            if (environ or {}).get(END_ENV) is not None else END_DEFAULT}
