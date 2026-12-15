"""Restrict a staged draft's live ledger generation for its entire portal epoch."""
import os
import threading

TOOLS = frozenset(("minimoi_live_status", "minimoi_open_card", "minimoi_agent_status"))
_guard = threading.Lock()
_claims = set()
_CAP = 4096


def enabled():
    return (os.getenv("MINIMOI_CARD_READS") == "1" and os.getenv("MINIMOI_ENV") == "staging"
            and os.getenv("MINIMOI_ROLE") == "standby" and os.getenv("MINIMOI_MC_TOOLS_ENV") == "dev"
            and os.getenv("BASE_URL") == "https://dev.minimoi.ai")


def restrict(turn, note, outcome):
    if not enabled() or not turn or not isinstance(note, dict):
        return None
    op = outcome.result.get("operation") or {}
    if (op.get("type") != "send_card" or op.get("state") != "proposed" or not op.get("cards")
            or note.get("author_kind") != "owner" or note.get("page") == "voice"
            or (note.get("context") or {}).get("page") == "voice"):
        return None
    claim = getattr(turn, "claim", None)
    if not claim or not all(type(x) is int and x > 0 for x in (claim.ledger_id, claim.generation)):
        return None
    key = (claim.ledger_id, claim.generation)
    with _guard:
        # Never evict live restrictions. Restart invalidates old bindings by portal epoch.
        if len(_claims) >= _CAP:
            return None
        _claims.add(key)
    return key


def allowed(binding, tool):
    with _guard:
        if not _claims:
            return True
        return (binding.ledger_id, binding.generation) not in _claims or tool in TOOLS
