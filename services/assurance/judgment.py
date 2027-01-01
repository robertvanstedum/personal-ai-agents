"""Optional judgment through an injected gateway double. Role is unregistered.

Requested role and served receipt stay distinct. The mapping lives on the double,
never in this module. Missing, malformed or unavailable evaluation leaves judgment
pending. Idle workers do not assess.
"""

from .constants import JUDGE_DEADLINE_S, JUDGE_ROLE, WORKER_VERSION
from .durable import read_doc, write_doc
from pathlib import Path


class OfflineGateway:
    """Test double that owns central role mappings. No network, no credentials."""

    def __init__(self, mappings, active_revision):
        # mappings: revision -> {role: {available, route_id, model, provider, tier}}
        self.mappings = dict(mappings)
        self.active_revision = active_revision
        self.invocations = 0

    def set_revision(self, revision):
        self.active_revision = revision

    def invoke(self, role, payload, deadline_s=JUDGE_DEADLINE_S):
        self.invocations += 1
        table = self.mappings.get(self.active_revision) or {}
        route = table.get(role)
        if route is None or not route.get("available"):
            return {
                "ok": False,
                "error": "unavailable",
                "requested_role": role,
                "served": None,
                "catalogue_revision": self.active_revision,
            }
        text = route.get("text")
        if not isinstance(text, str) or not text.strip():
            return {
                "ok": False,
                "error": "malformed",
                "requested_role": role,
                "served": {
                    "route_id": route.get("route_id"),
                    "model": route.get("model"),
                    "provider": route.get("provider"),
                    "tier": route.get("tier"),
                    "catalogue_revision": self.active_revision,
                },
                "catalogue_revision": self.active_revision,
            }
        return {
            "ok": True,
            "requested_role": role,
            "served": {
                "route_id": route.get("route_id"),
                "model": route.get("model"),
                "provider": route.get("provider"),
                "tier": route.get("tier"),
                "catalogue_revision": self.active_revision,
            },
            "text": text,
            "catalogue_revision": self.active_revision,
            "deadline_s": deadline_s,
            "tools": False,
        }


def history_path(state_dir, revision, route_id):
    safe_rev = str(revision).replace("/", "_")
    safe_route = str(route_id).replace("/", "_")
    return Path(state_dir) / "assessments" / (safe_rev + "__" + safe_route + ".json")


def assess(state_dir, run_record, gateway):
    """Run only when a completed check is in hand. Never while idle."""
    if gateway is None:
        return {
            "grade": "pending_review",
            "reason": "no_gateway",
            "requested_role": JUDGE_ROLE,
            "served": None,
        }
    payload = {
        "schema": "assurance.judgment_input/1",
        "cutoff": (run_record or {}).get("cutoff"),
        "frozen": (run_record or {}).get("frozen_assessment"),
        "service_version": WORKER_VERSION,
    }
    raw = gateway.invoke(JUDGE_ROLE, payload, deadline_s=JUDGE_DEADLINE_S)
    if not raw.get("ok"):
        return {
            "grade": "pending_review",
            "reason": raw.get("error") or "unavailable",
            "requested_role": raw.get("requested_role") or JUDGE_ROLE,
            "served": raw.get("served"),
            "catalogue_revision": raw.get("catalogue_revision"),
            "fabricated": False,
        }
    served = raw.get("served") or {}
    text = raw.get("text")
    grade = None
    if isinstance(text, str) and text.strip() in ("pass", "fail", "insufficient_evidence", "pending_review"):
        grade = text.strip()
    if grade is None:
        return {
            "grade": "pending_review",
            "reason": "unverified_evaluation",
            "requested_role": raw.get("requested_role"),
            "served": served,
            "catalogue_revision": raw.get("catalogue_revision"),
            "fabricated": False,
        }
    revision = served.get("catalogue_revision") or raw.get("catalogue_revision")
    route_id = served.get("route_id") or "unknown"
    path = history_path(state_dir, revision, route_id)
    history = read_doc(path) or {
        "requested_role": JUDGE_ROLE,
        "route_id": route_id,
        "catalogue_revision": revision,
        "entries": [],
    }
    entry = {
        "run_id": (run_record or {}).get("run_id"),
        "grade": grade,
        "requested_role": raw.get("requested_role"),
        "served": served,
    }
    history["entries"].append(entry)
    write_doc(path, history)
    return {
        "grade": grade,
        "reason": "gateway_text",
        "requested_role": raw.get("requested_role"),
        "served": served,
        "catalogue_revision": revision,
        "history_length": len(history["entries"]),
        "history_key": str(path.name),
    }
