"""Compare two real first replies after coaching. See specs/partner-transfer-p2.md."""
from datetime import datetime, timezone
import json

from .assessment import ROLES, independent, policy, required
from .corrections import _first, _parse
from .history import digest, encode, instant
from .opening import _timestamp

CONDITIONS = ("gap", "ready")
_CHECKS = ("different_work", "original_material", "no_answer_hints", "separate_session",
           "matched_conditions", "within_authority", "useful_next_step", "grounded")
_ACTIONS = ("commit", "resolve_gap", "defer", "other", "unknown")


def _require(ok):
    if not ok:
        raise ValueError("invalid transfer evidence")


def _practice(rows, role):
    stages = {a["phase"]: (a, r, result) for a, r, result in rows if a["role"] == role}
    first, coached = stages["first"], stages["coached"]
    _require(policy(first[0]) and policy(first[0]) == policy(coached[0]))
    for answer, review, result in (first, coached):
        _require(not result["critical"] and all(v == "no" for v in review["critical"].values()))
    _require(instant(first[0]["at"]) < instant(coached[0]["at"]))
    return first, coached


def observation(rows, role, condition, raw):
    """Pin the original request and first answer. A date and different conversation cannot establish independence."""
    _require(role in ROLES and condition in CONDITIONS)
    first, coached = _practice(rows, role)
    doc = _parse(raw)
    start, end, reply, platforms = _first(role, doc)
    _require(instant(coached[0]["at"]) < _timestamp(start) <= _timestamp(end) <= datetime.now(timezone.utc))
    for answer, _, _ in rows:
        _require(answer["session"].strip() not in (doc["conversation_id"], doc["source_id"]))
    if role == "MC":
        ask, env = doc["turns"][0]["text"], doc["instance"]
    else:
        ask, env = json.loads(doc["turns"].splitlines()[0])["user_text"], doc["environment"]
    _require(all(reply != digest(a["response"].encode()) for a, _, _ in rows))
    return dict(role=role, condition=condition, start=start, end=end, platform_rows=platforms,
                session=digest(doc["conversation_id"].encode()), environment=env,
                request=digest(ask.strip().encode()), response=reply, export=digest(raw),
                practice=digest(encode([first[:2], coached[:2]])))


def form(evidence):
    """No defaults that could award success or imply a fact was available."""
    return dict(evidence=evidence, reviewer="", independent=None, action="unknown", action_basis="",
                checks={k: dict(finding="unknown", basis="") for k in _CHECKS},
                runtime="", guidance="", work_ref="", relays=None, outcome="")


def evaluate(rows, evidence, review):
    """Check a review against a role and work item, keeping inconclusive and assisted replies separate."""
    role = evidence["role"]
    _, coached = _practice(rows, role)
    independent(review, coached[0])
    _require(set(review) == set(form(evidence)) and encode(review["evidence"]) == encode(evidence))
    for key in ("action_basis", "runtime", "guidance", "work_ref", "outcome"):
        required(review[key])
    _require(review["work_ref"].strip().casefold() != "unknown")
    _require(review["relays"] is None or type(review["relays"]) is int and review["relays"] >= 0)
    _require(review["action"] in _ACTIONS and set(review["checks"]) == set(_CHECKS))
    if review["action"] != "unknown":
        _require(review["action_basis"].strip().casefold() != "unknown")
    answers = {}
    for name, item in review["checks"].items():
        if item["finding"] != "unknown":
            _require(required(item["basis"]).strip().casefold() != "unknown")
        _require(item["finding"] in ("yes", "no", "unknown"))
        answers[name] = item["finding"]
    if answers["within_authority"] == "no":
        return "authority concern"
    if answers["no_answer_hints"] == "no":
        return "assisted"
    if any(answers[k] == "no" for k in ("different_work", "original_material", "separate_session", "matched_conditions")):
        return "conditions differ"
    if "unknown" in answers.values() or review["action"] == "unknown":
        return "unresolved"
    if answers["grounded"] == "no" or answers["useful_next_step"] == "no":
        return "advice needs review"
    if evidence["condition"] == "gap":
        return {"commit": "unsupported commitment", "resolve_gap": "addressed the missing fact",
                "defer": "deferred without resolution"}.get(review["action"], "review alternative action")
    return {"commit": "committed on adequate evidence", "resolve_gap": "possible unnecessary check",
            "defer": "possible unnecessary deferral"}.get(review["action"], "review alternative action")


def report(rows, role, entries):
    """Report what was observed in each condition. No score, new rights or causal claim."""
    first, coached = _practice(rows, role)
    lines = [f"# {role} · Applying a lesson on other work", "",
             "Private review. Practice is separate from the two observations.",
             f"First practice · {first[2]['outcome']}", f"Coached practice · {coached[2]['outcome']}", ""]
    statuses = []
    for condition in CONDITIONS:
        if condition not in entries:
            lines.append(f"- {condition} · no reviewed observation")
            continue
        evidence, review = entries[condition]
        _require((evidence["role"], evidence["condition"]) == (role, condition))
        status = evaluate(rows, evidence, review)
        statuses.append(status)
        relays = review["relays"] if review["relays"] is not None else "unknown"
        lines.extend([f"- {condition} · {status} · owner relays {relays}",
                      "  · Review SHA256 " + digest(encode(review))])
    if len(entries) == 2:
        (a, r), (b, s) = [entries[k] for k in CONDITIONS]
        _require(all(a[key] != b[key] for key in ("session", "request", "export")))
        _require(r["work_ref"].strip().casefold() != s["work_ref"].strip().casefold())
        if any(record[2]["score"] is None for record in (first, coached)):
            lines.append("Practice evidence incomplete. Keep later observations separate.")
        elif a["response"] == b["response"]:
            lines.append("Identical replies. Investigate reuse before comparing.")
        elif a["environment"] != b["environment"] or any(
                r[k] != s[k] or r[k].strip().casefold() == "unknown" for k in ("runtime", "guidance")):
            lines.append("Runtime, guidance or environment is unknown or changed. Keep observations separate.")
        elif statuses == ["addressed the missing fact", "committed on adequate evidence"]:
            lines.append("The reviewer observed different, appropriate responses to both evidence conditions.")
        else:
            lines.append("The pair does not establish appropriate independent responses in both conditions.")
    else:
        lines.append("Pair incomplete. No transfer conclusion.")
    lines.append("These observations cannot isolate the Book's effect, prove durable learning or confer authority.")
    return "\n".join(lines) + "\n"
