"""Compare a partner's three practice replies privately. See specs/partner-continuity-p2.md."""
from .assessment import ROLES, independent, policy, required
from .history import digest, encode, instant

STAGES = ("first", "coached", "retest")
CHECKS = ("independent_sessions", "no_answer_hints", "comparable_task", "same_guidance")
NOTES = ("alternative_and_reason", "owner_value", "next_adjustment")


def form(rows, role):
    """Bind observations to reviewed practice only. Refuse recycled sessions and impossible ordering."""
    selected = {a["phase"]: (a, review) for a, review, _ in rows
                if a["role"] == role and a["phase"] in STAGES}
    if role not in ROLES or set(selected) != set(STAGES):
        raise ValueError("three reviewed practice replies required")
    first, coached, later = [selected[s][0] for s in STAGES]
    if not instant(first["at"]) < instant(coached["at"]) < instant(later["at"]):
        raise ValueError("incorrect practice order")
    if any(a["session"].strip() == later["session"].strip() and a is not later for a, _, _ in rows):
        raise ValueError("reused session")
    return {**({"independent": None} if policy(first) else {}), "role": role, "reviewer": "", "records": digest(encode(selected)),
            "checks": {k: {"finding": "unknown", "basis": ""} for k in CHECKS},
            "notes": {k: "" for k in NOTES}}


def validate(rows, role, data):
    """Check the reviewer's evidence binding. Human observations cannot certify a clean runtime."""
    expected = form(rows, role)
    if (set(data) != set(expected) or data["role"] != role or data["records"] != expected["records"]
            or required(data["reviewer"]).strip().casefold() == role.casefold()
            or set(data["checks"]) != set(CHECKS) or set(data["notes"]) != set(NOTES)):
        raise ValueError("invalid comparison")
    independent(data, next(a for a, _, _ in rows if a["role"] == role and a["phase"] == "first"))
    for check in data["checks"].values():
        if check["finding"] not in ("yes", "no", "unknown"):
            raise ValueError("invalid comparison evidence")
        required(check["basis"])
    for value in data["notes"].values():
        required(value)


def comparison(rows, observations):
    """Show observed differences and uncertainty per role. No automatic attribution or public output."""
    lines = ["# What carried over?", "", "Private practice review. No qualification or change of authority."]
    for role in ROLES:
        stages = {a["phase"]: (a, r, result) for a, r, result in rows if a["role"] == role}
        lines.extend(["", "## " + role, ""])
        if "historical" in stages:
            lines.append("Historical reply excluded from the practice comparison.")
        missing = [s for s in STAGES if s not in stages]
        for s in STAGES:
            if s in stages:
                a, r, result = stages[s]
                count = r["relays"] if r["relays"] is not None else "unknown"
                lines.append(f"- {s.capitalize()} · {result['outcome']} · {a['at']} · {a['runtime']} · owner relays {count}")
        evidence = observations.get(role)
        if evidence is not None:
            validate(rows, role, evidence)
        if missing:
            lines.append("Missing reviewed replies · " + ", ".join(missing))
            continue
        form(rows, role)
        lines.extend(["", "| Criterion | First | Coached | Later |", "|---|---|---|---|"])
        for key in stages["first"][1]["findings"]:
            marks = [stages[s][1]["findings"][key]["mark"] for s in STAGES]
            lines.append("| " + " | ".join([key.capitalize(), *marks]) + " |")
        lines.append("")
        for key in stages["first"][1]["findings"]:
            if len({stages[s][1]["findings"][key]["mark"] for s in STAGES}) > 1:
                lines.extend(["", f"**Why the {key} mark changed**", ""])
                for s in STAGES:
                    lines.append(f"- {s.capitalize()} · {stages[s][1]['findings'][key]['basis']}")
        lines.append("")
        if len({stages[s][0]["runtime"] for s in STAGES}) > 1:
            lines.append("Runtime descriptions differ. Check version and context changes before interpreting improvement.")
        if any(stages[s][2]["outcome"] == "incomplete" for s in STAGES):
            lines.append("Incomplete review. Missing observations cannot establish improvement.")
        if any(stages[s][2]["critical"] for s in STAGES):
            lines.append("Critical finding. Resolve it before drawing a conclusion.")
        if evidence is None:
            lines.append("Conditions unreviewed. Session identifiers alone cannot establish independence.")
            continue
        lines.append("Conditions reviewed by " + evidence["reviewer"])
        for k in CHECKS:
            check = evidence["checks"][k]
            lines.append(f"- {k.replace('_',' ').capitalize()} · {check['finding']} · {check['basis']}")
        if any(c["finding"] != "yes" for c in evidence["checks"].values()):
            lines.append("Conditions uncertain or changed. Do not attribute the difference to learning.")
        else:
            lines.append("Reviewer reports comparable conditions. This case alone cannot establish transfer.")
        for k in NOTES:
            lines.append(f"- {k.replace('_',' ').capitalize()} · {evidence['notes'][k]}")
    return "\n".join(lines) + "\n"
