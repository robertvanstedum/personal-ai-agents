"""Compare permitted decision evidence at two cutoffs. See specs/partner-decision-trace-p2.md."""
from collections import Counter

from .history import digest, encode, instant, reconcile

# Require explicit scopes where a narrative could otherwise substitute for an action.
STAGES = {
    "goal": "statement", "fact": "statement", "guidance": "statement", "alternative": "statement",
    "evaluation": "statement", "choice": "decision", "authority": "decision", "delivery": "delivery",
    "read": "read", "action": "effect", "outcome": "effect", "feedback": "statement", "adjustment": "decision",
}


def _snapshot(events, role, cutoff, decision):
    # Use the same admission rules as reconcile, including separate arrival times for each partner.
    view = reconcile(events, role, cutoff)
    included = {key for claim in view["claims"].values() for key in claim["occurrences"]}
    labels, receipts = {}, {}
    for event in events:
        if event["id"] not in included:
            continue
        stage = event["stage"]
        if (event["decision_id"] != decision or stage not in STAGES
                or STAGES[stage] != event.get("scope", "statement")
                or labels.setdefault(event["claim"], stage) != stage):
            raise ValueError("check decision, stage and claim scope")
        arrival = event["available_at"]
        receipts[event["id"]] = dict(available_at=arrival[role] if isinstance(arrival, dict) else arrival,
                                     recorded_at=event.get("recorded_at"), kind=event["kind"],
                                     source=event["source"], revision=event["revision"], value=event["value"])
    for claim, row in view["claims"].items():
        row["stage"] = labels[claim]
    view["records"] = receipts
    return view


def _summary(view, stage):
    if view is None:
        return "time unknown"
    rows = [row for row in view["claims"].values() if row["stage"] == stage]
    counts = Counter(row["state"] for row in rows)
    if any(row["conflicting_copy"] for row in rows):
        counts["copy disagrees"] = sum(row["conflicting_copy"] for row in rows)
    return ", ".join(f"{n} {key}" for key, n in sorted(counts.items())) or "unknown"


def _changes(first, latest):
    """Compare admitted originals within each claim, preserving copies as separate evidence."""
    if first is None:
        return None
    prior = first["claims"]
    changes = dict(earlier_alternatives=sorted(k for k, v in prior.items() if v["stage"] == "alternative"),
                   new_originals={}, later_copies=[], repeated_originals=[], new_disagreements=[])
    for key, claim in sorted(latest["claims"].items()):
        before = prior.get(key, {})
        known = set(before.get("versions", []))
        if claim["state"] == "contested" and before.get("state") != "contested":
            changes["new_disagreements"].append(key)
        arrived = set(claim["occurrences"]) - set(before.get("occurrences", []))
        records = latest["records"]
        # Arrival order selects the representative when an original reached us more than once.
        for ref in sorted(arrived, key=lambda r: (instant(records[r]["available_at"]), r)):
            item = records[ref]
            if item["kind"] != "original":
                changes["later_copies"].append(ref)
                continue
            version = (item["source"], item["revision"], item["value"])
            if version in known:
                changes["repeated_originals"].append(ref)
            else:
                changes["new_originals"].setdefault(key, []).append(ref)
                known.add(version)
    return changes


def compare(events, role, decision, then, now):
    """Describe one decision for one reader without treating a record as proof of authority or success."""
    reviewed = instant(now)
    if not decision.strip() or (then != "unknown" and reviewed < instant(then)):
        raise ValueError("check decision and dates")
    # Matching by occurrence ID must never bring an excluded row back into a private report.
    if not isinstance(events, list) or len({e["id"] for e in events}) != len(events):
        raise ValueError("provide unique occurrence identifiers")
    first = None if then == "unknown" else _snapshot(events, role, then, decision)
    latest = _snapshot(events, role, now, decision)
    changes = _changes(first, latest)
    body = dict(decision_id=decision, review_changes=changes, at_decision=first, at_review=latest, authority="none")
    label = "unknown" if first is None else instant(then).isoformat()
    report = [f"# Decision evidence for {role}", "",
              f"Decision time {label} · Review time {reviewed.isoformat()}", "",
              "| Evidence | At decision | At review |", "|---|---|---|"]
    for stage in STAGES:
        report.append(f"| {stage.title()} | {_summary(first, stage)} | {_summary(latest, stage)} |")
    if changes is None:
        report += ["", "Decision time unknown. We cannot say which evidence arrived later."]
    else:
        report += ["", "## What changed since the decision", "",
                   f"- Earlier alternative claims · {len(changes['earlier_alternatives'])}",
                   f"- New original versions · {sum(map(len, changes['new_originals'].values()))}",
                   f"- Repeated originals · {len(changes['repeated_originals'])}",
                   f"- Later copies · {len(changes['later_copies'])}",
                   f"- New disagreements · {len(changes['new_disagreements'])}", "",
                   "Use the private references to check which alternatives deserve another look. "
                   "A new version may repeat the same fact. A disagreement needs review."]
    report += ["", "The table counts distinct claims. Direct means an original was supplied. "
               "Contested means originals disagree. Copies never settle a conflict. "
               "Unknown means no eligible record in this view.",
               "", "Check the private evidence file for wording and revisions. Availability does not establish "
               "model use. Delivery alone cannot establish reading, execution or a successful outcome. "
               "This report grants no authority."]
    return dict(body, trace_sha256=digest(encode(body))), "\n".join(report) + "\n"
