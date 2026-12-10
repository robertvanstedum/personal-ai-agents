"""Which agents cannot take work now, and until when (chain break 16, 9 Dec 2026).

In the first real run Master Craftsman sent a review to Codex twice while Codex was at its usage limit until 11 December;
it learned only afterwards that no Codex session was listening. Nothing reports a provider's usage limit automatically,
so the owner or an operator records it in one file beside the request ledger (file first):

    <ledger>/availability.json   {"agents": {"codex": {"until": "2026-12-11T08:17:00Z", "why": "usage limit"}}}

An entry counts until its time has passed; then it is ignored, so a forgotten entry never blocks an agent for good. A
missing or broken file means every agent is available, exactly as before.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

FILE = "availability.json"


def _when(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def unavailable(root: str, now: datetime | None = None) -> dict:
    """{agent: (until as words, why)} for agents recorded as unable to take work at this moment."""
    now = now or datetime.now(timezone.utc)
    try:
        with open(os.path.join(root, FILE), "rb") as fh:
            doc = json.loads(fh.read(64 * 1024).decode("utf-8"))
        agents = doc.get("agents") if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return {}
    out = {}
    for agent, entry in (agents or {}).items():
        if not isinstance(entry, dict) or not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", str(agent)):
            continue
        until = _when(entry.get("until"))
        if until is None or until <= now:
            continue
        why = re.sub(r"[^\w .,;:/\-]", "", str(entry.get("why") or "not available"))[:80]
        out[agent] = (until.astimezone(timezone.utc).strftime("%d %b %H:%M UTC"), why)
    return out


def refusal(agent: str, root: str, names: dict, now: datetime | None = None) -> str:
    """The words for a request to an agent that cannot take work, or "" when it can."""
    gone = unavailable(root, now)
    if agent not in gone:
        return ""
    until, why = gone[agent]
    free = [names.get(a, a) for a in names if a not in gone and a != agent]
    return (f"{names.get(agent, agent)} cannot take work until {until} ({why}), so nothing was sent to it. "
            + (f"Agents that can take it now: {', '.join(free)}. Tell the owner and offer one of them." if free
               else "No other agent can take it now; tell the owner."))


def status_line(root: str, names: dict, now: datetime | None = None) -> tuple[str, str]:
    """(text, identity) for the turn's status: who cannot take work now. The identity changes when the record does."""
    gone = unavailable(root, now)
    if not gone:
        return "", ""
    parts = [f"{names.get(a, a)} until {u} ({w})" for a, (u, w) in sorted(gone.items())]
    text = ("[Agents that cannot take work now, as recorded by the owner or an operator: " + "; ".join(parts)
            + ". Do not send them requests; choose an available agent and say so.]")
    return text, "availability:" + "|".join(f"{a}={u}" for a, (u, _) in sorted(gone.items()))
