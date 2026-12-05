"""A task the managed helper cannot do is not sent to it.

A browser, a host, or a call. "Check the voice on Dev." is a host. "Call Codex."
is a message, and it is sent. The row stays waiting, and he is told.
"""
from __future__ import annotations

import re

MANAGED = "Claude Code, the managed helper"
DESKTOP = "Claude Code, the desktop session"

_BROWSER = re.compile(r"\bbrowser\b", re.I)
# A host or environment the task would run on, not the word alone (Grok's #780 review): "Check the voice on Dev." and
# "Restart the dev server." need a host; "Review the dev release notes." does not. A preposition before an environment's
# name (on Dev, to staging, in production, on EC2, on the host), an environment's host noun (dev server, staging box,
# production host), Dev's address, or a host named as one (the host, a host, host machine).
_ENV = r"(?:dev|staging|prod|production|ec2)"
_HOST = re.compile(
    r"\b(?:on|to|in|into|onto|from|at)\s+(?:the\s+)?(?:" + _ENV + r"|host)\b"
    r"|\b" + _ENV + r"\s+(?:host|server|box|machine|instance|environment|container)s?\b"
    r"|\bdev\.minimoi\.ai\b"
    r"|\b(?:the|a|this|that|our|its)\s+host\b|\bhost\s+(?:machine|shell|command)s?\b",
    re.I,
)
# A call he would have to place or join. "Call Codex." is a message to Codex.
_CALL = re.compile(
    r"\b(?:start|place|make|open|join|begin)\s+(?:(?:a|the|his|her)\s+)?call\b"
    r"|\bcall\s+(?:me|him|her|us|them|back)\b"
    r"|\b(?:on|in)\s+(?:a|the)\s+call\b"
    r"|\bvoice\s+call\b",
    re.I,
)


def needs_hands(text: str) -> str | None:
    """What the managed helper would need, or None when the text can be sent."""
    found = []
    if _BROWSER.search(text or ""):
        found.append("a browser")
    if _HOST.search(text or ""):
        found.append("a host")
    if _CALL.search(text or ""):
        found.append("a call")
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    if len(found) == 2:
        return f"{found[0]} and {found[1]}"
    return f"{found[0]}, {found[1]}, and {found[2]}"


def hands_line(what: str) -> str:
    return f"The managed helper cannot do that. It needs {what}. Nothing was sent."


def claude_code_name(root) -> str | None:
    """Which Claude Code holds the address. No root, or a read that fails, names neither."""
    if not root:
        return None
    try:
        from core.agent_requests.ledger import connection_owner
        owner = connection_owner(root, "claude-code")
    except Exception:
        return None
    if owner:
        return MANAGED
    return DESKTOP


def managed_helper(root) -> bool:
    """True only when the managed session holds Claude Code. A missing root does not block a send."""
    return claude_code_name(root) == MANAGED


def show_held(text: str, receiver: str | None) -> str | None:
    """The line on the saved row, before he approves, when the helper would be refused."""
    if receiver != MANAGED:
        return None
    what = needs_hands(text)
    if not what:
        return None
    return hands_line(what)


def refuse_managed(row, *, managed: bool) -> dict | None:
    """The refusal the approval speaks. None means this send may go on."""
    if not managed or not isinstance(row, dict):
        return None
    if row.get("addressee") != "Claude Code":
        return None
    what = needs_hands(row.get("text") or "")
    if not what:
        return None
    return {"refused": True, "spoken": hands_line(what)}


def guarded(row, *, ask, managed: bool):
    """ask is not called when the managed helper would only decline.

    ask None means this door does not deliver a platform message. The refusal
    is still returned, so the caller says why and does not mark the row sent.
    """
    if not isinstance(row, dict) or row.get("kind") != "send":
        return None
    refused = refuse_managed(row, managed=managed)
    if refused:
        return refused
    if ask is None:
        return None
    return ask(row)


def present_pending(rows, root) -> list[dict]:
    """The chat list. A Claude Code row names the managed helper or the desktop session."""
    from .store import present
    name = claude_code_name(root)
    items = []
    for row in rows:
        shown = present(row, full=False)
        if shown.get("addressee") == "Claude Code" and name:
            shown["receiver"] = name
            held = show_held(row.get("text") or "", name)
            if held:
                shown["held"] = held
        items.append(shown)
    return items
