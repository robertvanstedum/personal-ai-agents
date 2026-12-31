"""What exactly is sealed, per kind of item. The writer and the host both build it here, so they cannot drift apart."""
from __future__ import annotations

from hashlib import sha256

from core.canonical_json import canonical_bytes

NOTE_ATTRIBUTES = ("said_by", "for", "topic", "ref", "host", "replaces", "kind", "grounds", "outcome_of")


def _digest(value) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def note(doc, installation: str) -> dict:
    """The item for one note of the agents' register (core/mc_notes/register). Everything the note says is covered:
    its words by ``body_sha256``, and who said it, what it is for, its topic, reference and what it replaces by
    ``attributes_sha256``. Not covered: ``prev``, which the register sets as it appends the line."""
    return {"installation": installation, "source": "note", "source_id": doc.get("id"), "revision": "",
            "author": doc.get("by"), "happened_at": doc.get("at"),
            "body_sha256": sha256(str(doc.get("text") or "").encode("utf-8", "replace")).hexdigest(),
            "attributes_sha256": _digest({k: doc[k] for k in NOTE_ATTRIBUTES if doc.get(k)})}


def exchange(*, request_id, event_id, kind, actor, to, at, sha256, thread=None, review_by=None, installation: str) -> dict:
    """The item for one entry of the request ledger (core/agent_requests/ledger): an ask, or a reply to one. ``sha256`` is
    of the whole words, as the Mac's sync measures them; it is also the revision the record keeps the entry under."""
    return {"installation": installation, "source": "exchange", "source_id": f"{request_id}:{event_id}", "revision": sha256,
            "author": actor, "happened_at": at, "body_sha256": sha256,
            "attributes_sha256": _digest({"to": to, "kind": kind, **({"thread": thread} if thread else {}),
                                          **({"review_by": review_by} if review_by else {})})}
