"""Project one already authorized history. No implicit access to other records."""


def explain(view, labels):
    if not view or not view.get("history"):
        raise PermissionError("History unavailable")
    evidence = []
    performer = decision = "unknown"
    for revision, e in enumerate(view["history"], 1):
        if revision != e["revision"]:
            raise ValueError("Incomplete history")
        actor = labels.get(e["actor"], "unknown")
        reason = e.get("reason") or "unknown"
        recipient = labels.get(e["recipient"], "unknown") if e["action"] == "offer" else None
        evidence.append(dict(revision=revision, action=e["action"], actor=actor, reason=reason,
                             at=e["at"], recipient=recipient, reference=f"{view['id']}#{revision}"))
        if e["action"] == "offer":
            decision = reason
        if e["action"] == "return":
            performer = actor
    if view["revision"] != len(evidence) or view["history"][-1]["phase"] != view["phase"]:
        raise ValueError("Inconsistent history")
    return dict(id=view["id"], revision=view["revision"], phase=view["phase"],
                lead=labels.get(view["lead"], "unknown"), performer=performer,
                decision=decision, evidence=evidence)
