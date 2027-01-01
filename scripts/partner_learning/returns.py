"""Check authorised first replies and compare source exposure. See specs/partner-answer-evidence-p2.md."""
import json
import re
from collections import Counter

from .history import digest
from .opening import _timestamp

ROUTES = ("briefing", "search", "colleague", "owner")
KEY = ("installation", "environment", "role", "conversation", "turn", "request_sha256")


def _require(condition):
    if not condition:
        raise ValueError("check the authorised return evidence")


def _object(pairs):
    value = dict(pairs)
    _require(len(value) == len(pairs))
    return value


def _token(value):
    _require(isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and value == value.strip())
    return value


def _hash(value):
    _require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def _key(row):
    _require(row["role"] in ("MC", "CoS") and row["environment"] in ("staging", "production"))
    _hash(row["request_sha256"])
    return tuple(_token(row[k]) for k in KEY)


def _reply(turn, receipts, cutoff):
    key = _key(turn)
    started = _timestamp(turn["started"])
    deadline = _timestamp(turn["deadline"])
    _require(started <= cutoff and started <= deadline)
    # Never infer a match from the question alone or prefer a convenient later answer.
    matches = []
    for r in receipts:
        if _key(r) != key:
            continue
        at = _timestamp(r["at"])
        _require(at >= started)
        if at <= cutoff:
            matches.append((at, r))
    out = dict(role=turn["role"], completion="unknown", delivery="unknown", retry_authorised=False)
    answers = []
    for at, item in matches:
        _require(item["kind"] in ("working", "failed", "completed", "delivered"))
        if item["kind"] in ("completed", "delivered"):
            _hash(item["answer_sha256"])
        if item["kind"] == "completed":
            answers.append((at, item["answer_sha256"]))
    deliveries = [(at, r["answer_sha256"]) for at, r in matches if r["kind"] == "delivered"]
    failures = [t for t, r in matches if r["kind"] == "failed"]
    resumed = failures and any(t >= min(failures) and r["kind"] == "working" for t, r in matches)
    if not answers:
        if deliveries:
            out["completion"] = "ambiguous" if failures else "unresolved delivery"
            if len(deliveries) > 1 or failures:
                out["delivery"] = "ambiguous"
        elif resumed:
            out["completion"] = "ambiguous"
        elif failures:
            out["completion"] = "failure reported"
        elif matches:
            out["completion"] = "last seen working"
        return out, None
    if (len(answers) != 1 or failures
            or any(t > answers[0][0] and r["kind"] == "working" for t, r in matches)):
        out["completion"] = "ambiguous"
        if deliveries:
            out["delivery"] = "ambiguous"
        return out, None
    at, fingerprint = answers[0]
    out.update(completion="late" if at > deadline else "within window",
               answer_sha256=fingerprint, completed_at=at.isoformat(),
               elapsed_seconds=(at-started).total_seconds())
    if deliveries:
        out["delivery"] = ("matched" if len(deliveries) == 1 and deliveries[0][1] == fingerprint
                           and deliveries[0][0] >= at else "ambiguous")
    return out, at


def _sources(turn, completed, evidence, times):
    # The evidence is selected privately for this exact turn. Neither availability nor exposure proves comprehension.
    seen, origins, channels, revisions = {}, set(), Counter(), set()
    partial = 0
    for e in evidence:
        if _key(e) != _key(turn):
            continue
        _require(e["route"] in ROUTES and type(e["complete"]) is bool)
        observed, reached = _timestamp(e["observed"]), _timestamp(e["reached"])
        _require(observed <= reached and _timestamp(turn["started"]) <= reached)
        if reached > completed:
            continue
        original = _hash(e["origin_sha256"])
        revision = _hash(e["revision_sha256"])
        _require(times.setdefault((original, revision), observed) == observed)
        # One underlying observation may be quoted via several routes. Keep routes without adding votes.
        identity = (original, revision, e["route"])
        if identity in seen:
            _require(seen[identity] == (observed, e["complete"]))
            continue
        seen[identity] = observed, e["complete"]
        origins.add(original)
        revisions.add((original, revision))
        channels[e["route"]] += 1
        partial += not e["complete"]
    return dict(distinct_observations=len(origins), editions=len(revisions), routes=dict(channels),
                incomplete=partial, newest_observation=max((t for t, _ in seen.values()), default=None)), origins


def review(raw):
    """Return no prose from the private input and never grant a retry or a qualification."""
    data = json.loads(raw, object_pairs_hook=_object)
    _require(data["schema"] == "partner-returns/1" and data["assessment_permitted"] is True)
    _require(all(data.get(k, False) is False for k in ("private", "revoked", "off_record", "withdrawn")))
    _require(data.get("access_current", True) is True and data.get("evaluation_allowed", True) is True)
    cutoff = _timestamp(data["cutoff"])
    turns, receipts, evidence = data["turns"], data["receipts"], data["evidence"]
    _require(all(isinstance(batch, list) for batch in (turns, receipts, evidence)) and 1 <= len(turns) <= 2)
    for row in turns + receipts + evidence:
        _require(row["access_current"] is True and row["evaluation_allowed"] is True)
        _require(all(row.get(k, False) is False for k in ("private", "revoked", "off_record", "withdrawn")))
        _require(_key(row)[:2] == _key(turns[0])[:2])
    _require(len({turn["request_sha256"] for turn in turns}) == 1)
    roles, by_role, times = {}, {}, {}
    for turn in turns:
        role = turn["role"]
        _require(role not in roles)
        answer, completed = _reply(turn, receipts, cutoff)
        roles[role] = answer
        if completed is not None:
            sources, by_role[role] = _sources(turn, completed, evidence, times)
            newest = sources.pop("newest_observation")
            sources["newest_observation"] = newest.isoformat() if newest else None
            answer["evidence"] = sources
    shared = None
    if len(by_role) == 2 and all(by_role.values()):
        shared = len(by_role["MC"] & by_role["CoS"])
    result = dict(input_sha256=digest(raw), roles=roles, shared_observations=shared, authority="none")
    lines = ["# Partner returns", ""]
    for role, item in roles.items():
        lines.append(f"## {role}")
        lines.append(f"Completion {item['completion']}. Delivery {item['delivery']}.")
        if "evidence" in item:
            src = item["evidence"]
            lines.append(f"Elapsed {item['elapsed_seconds']:g} seconds. Source observations supplied "
                         f"{src['distinct_observations']}. Incomplete views {src['incomplete']}.")
            lines.append("Routes recorded " + (", ".join(f"{k} {v}" for k, v in sorted(src["routes"].items()))
                                                or "unknown") + ".")
            if src["newest_observation"]:
                lines.append("Newest observation " + src["newest_observation"] + ".")
        lines.append("")
    lines.append("Shared observations " + (str(shared) if shared is not None else "unknown") + ".")
    lines.append("Compare the original evidence and preserve material disagreement. Exposure cannot establish "
                 "understanding. Completion cannot establish delivery or a successful action. Check the original "
                 "turn and destination before any retry. No new authority.")
    return result, "\n".join(lines) + "\n"
