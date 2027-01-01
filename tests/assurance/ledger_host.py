"""SA-001 scripted ledger exercises for a test checkout. No standing worker inclusion."""
import secrets

from services.assurance.application import APPROVED_PROFILES, prove_isolation
from services.assurance.errors import IsolationError, RejectedInput


def _hex_id(prefix, n):
    return prefix + secrets.token_hex(n)


def submit_second_opinion(root, text, profile="isolated_ledger", conversation_id=None):
    """Create a synthetic MC request only on an isolated test ledger."""
    if profile not in APPROVED_PROFILES:
        raise RejectedInput("unknown_profile", "operator must choose an approved target profile")
    if isinstance(text, str) and (text.startswith("http://") or text.startswith("https://") or text.startswith("/")):
        raise RejectedInput("client_authority_refused", "caller-provided URLs and paths are not a profile")
    prove_isolation(root)
    try:
        from core import agent_requests as ar
    except ImportError as exc:
        raise IsolationError("isolation_unproven", "application ledger is not importable") from exc
    rid = _hex_id("r-", 12)
    cid = conversation_id or _hex_id("c-", 8)
    doc, created = ar.create_request(
        str(root),
        request_id=rid,
        frm="mc",
        to="codex",
        action=text,
        conversation_id=cid,
        origin="owner_message_via_mc",
    )
    return {
        "evidence_kind": "isolated_application_scripted",
        "application_revision": getattr(ar, "__file__", None),
        "request_id": rid,
        "conversation_id": cid,
        "created": created,
        "stage": doc.get("stage") if isinstance(doc, dict) else None,
        "profile": profile,
        "ui_claimed": False,
        "partner_claimed": False,
    }


def scripted_return(root, request_id, body, session_ref="thread-assurance"):
    """Use only the disposable SA-001 ledger, refusing a shared root."""
    prove_isolation(root)
    from core import agent_requests as ar

    event, created = ar.result(str(root), request_id, "codex", body, session_ref=session_ref)
    return {"event": event, "created": created, "evidence_kind": "isolated_application_scripted"}


def observe(root, request_id):
    """Use only the disposable SA-001 ledger, refusing a shared root."""
    prove_isolation(root)
    from core import agent_requests as ar

    doc = ar.load(str(root), request_id)
    if doc is None:
        raise RejectedInput("unknown_request", "application ledger has no such request")
    events = doc.get("events") or []
    results = [e for e in events if e.get("kind") == "result"]
    return {
        "evidence_kind": "isolated_application_scripted",
        "request_id": request_id,
        "conversation_id": (doc.get("request") or {}).get("conversation_id"),
        "action": (doc.get("request") or {}).get("action"),
        "to": (doc.get("request") or {}).get("to"),
        "stage": doc.get("stage"),
        "event_kinds": [e.get("kind") for e in events],
        "result_count": len(results),
        "result_text": results[0].get("text") if results else None,
        "result_actor": results[0].get("actor") if results else None,
        "ui_claimed": False,
    }
