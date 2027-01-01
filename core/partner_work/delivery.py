"""Staging delivery comparison for visible partner evidence. See specs/partner-handoff-recall-p2.md."""
import os
import re
from datetime import datetime, timezone
from pathlib import Path

_SERVICES = {
    "minimoi-portal": re.compile(r"\bportal\b", re.I),
    "minimoi-cos-scheduler": re.compile(r"\bcos[ -]scheduler\b", re.I),
    "minimoi-cos-agent-a": re.compile(r"\bcos[ -]agent[ -]a\b", re.I),
    "minimoi-mc-relay": re.compile(r"\bmc[ -]relay\b", re.I),
    "minimoi-partnership-tasks": re.compile(r"\bpartnership[ -]tasks\b", re.I),
}
_REV = re.compile(r"(?<![\w-])[a-f0-9]{9,40}(?![\w-])", re.I)
_FILE = Path("/app/runtime/release/staging-delivery.json")


def delivery_check(reader, visible, now=None, *, claim_at=None):
    """Read the existing staging record once for named services in admitted text. No authority or live health inference."""
    if (reader not in ("mc", "cos") or os.getenv("MINIMOI_ENV") != "staging"
            or os.getenv("MINIMOI_ROLE") != "standby" or not re.search(r"\bstaging\b", visible, re.I)):
        return []
    services = [key for key, pattern in _SERVICES.items() if pattern.search(visible)]
    if not services:
        return []
    # Match only a single unambiguous revision. Excerpts and neighboring requests cannot supply a missing target.
    revisions = set(_REV.findall(visible.lower()))
    target = next(iter(revisions)) if len(revisions) == 1 else None
    if re.search(r"\b(?:prod|production)\b", visible, re.I) or (target and target.isdigit()):
        target = None
    from core.jobs.health import read_delivery
    unknown = ["Staging delivery unavailable. Verify each running service before relying on a handoff."]
    try:
        doc = read_delivery(_FILE)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return unknown
    if not doc:
        return unknown
    at = datetime.fromisoformat(doc["recorded_at"].replace("Z", "+00:00"))
    if not at.tzinfo or at > (now or datetime.now(timezone.utc)):
        return unknown
    event = "rollback of" if doc["status"] == "rolled_back" else "deployment of"
    confirmation = "confirmed" if doc["confirmed"] else "unconfirmed"
    lines = [f"Staging record at {doc['recorded_at']}: {event} {doc['commit'][:9]}, {confirmation}. "
             "Historical image evidence only. Check current runtime, scope and authority separately."]
    earlier = bool(claim_at and claim_at.tzinfo and at < claim_at)
    if earlier:
        lines.append("The record predates this report and cannot verify a later change.")
    for service in services:
        rows = [r for r in doc["containers"] if r["name"] == service]
        if len(rows) != 1 or not rows[0]["commit"]:
            lines.append(f"{service}: revision unknown.")
            continue
        actual = rows[0]["commit"]
        if not rows[0]["promoted"]:
            # An interrupted later rollout can already have replaced this unrelated image.
            lines.append(f"{service}: outside this change, no delivery conclusion. Check the service itself.")
            continue
        if earlier or not doc["confirmed"]:
            comparison = "no delivery conclusion"
        elif doc["status"] == "rolled_back":
            # The top-level revision names what was removed, never what was restored.
            comparison = "rollback conflicts with observation" if actual == doc["commit"] else "rollback recorded"
        elif actual != doc["commit"]:
            comparison = "record conflicts with observation"
        elif not target:
            comparison = "no single revision to compare"
        elif actual == target:
            comparison = "exact revision match"
        elif actual.startswith(target):
            comparison = "prefix only, verify full revision"
        else:
            comparison = "different revision, change inclusion unknown"
        lines.append(f"{service}: {actual[:9]}, selected, {comparison}.")
    return lines
