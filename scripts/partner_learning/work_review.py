"""Review one partner's permitted work evidence. See specs/partner-work-review-p2.md."""
import json
from . import trace
from .history import digest, encode, instant
from .returns import _hash, _object, _token


def require(ok):
    """Stop on incomplete evidence without printing private fields."""
    if not ok:
        raise ValueError("check the scope, identity and evidence for this review")


def permitted(row):
    """Require explicit current grants and no supplied exclusions. Cannot refresh permissions."""
    return (row.get("evaluation_allowed") is True and row.get("access_current") is True
            and all(row.get(k, False) is False for k in ("private", "withdrawn", "off_record", "uat", "revoked"))
            and all(row.get(k, "on_record") == "on_record" for k in ("privacy_mode", "record_mode")))


def _guidance(rows, scope, now):
    # A dated exception expires at its end. Never infer precedence from ingestion order.
    active = []
    for row in rows:
        if row["stage"] != "guidance" or row.get("applies_to") not in (scope, "*"):
            continue
        start = instant(row["effective"])
        stop = instant(row["expires"]) if row.get("expires") is not None else None
        require(stop is None or start < stop)
        if start <= now and (stop is None or now < stop):
            active.append(row)
    if not active:
        return {"state": "unknown"}
    # A local rule overrides a broader one only for an explicit exception.
    replaced = set()
    for r in active:
        prior = r.get("supersedes", [])
        require(isinstance(prior, list))
        for old in active:
            if old["id"] in prior:
                require(old["applies_to"] == r["applies_to"] and instant(old["effective"]) < instant(r["effective"]))
                replaced.add(old["id"])
    selected = [r for r in active if r["id"] not in replaced]
    if any(r.get("exception") is True and r["applies_to"] == scope for r in selected):
        selected = [r for r in selected if r["applies_to"] == scope]
    if len({r["value"] for r in selected}) != 1:
        return {"state": "conflict", "references": sorted(r["id"] for r in selected)}
    return {"state": "applicable", "references": sorted(r["id"] for r in selected)}


def _effect(rows, now):
    # One instruction per work packet. Only an explicit complete observation can show absence.
    intents = [r for r in rows if r["stage"] == "choice" and r.get("filing_requested") is True]
    inspections = [r for r in rows if r["stage"] == "outcome" and "records" in r]
    if not intents:
        return {"state": "no visible instruction"}
    if len(intents) > 1 or any(r["stage"] == "choice" and r.get("filing_requested") is False for r in rows):
        return {"state": "ambiguous intent"}
    intent = intents[0]
    dest, value = _token(intent["destination"]), _hash(intent["content_sha256"])
    scans = [r for r in inspections if r["instruction"] == intent["id"]
             and instant(intent["recorded_at"]) <= instant(r["observed_at"]) <= instant(r["recorded_at"]) <= now]
    if not scans:
        return {"state": "unverified"}
    last = max(instant(r["observed_at"]) for r in scans)
    latest = [r for r in scans if instant(r["observed_at"]) == last]
    if len(latest) != 1:
        return {"state": "conflicting observations"}
    scan = latest[0]
    require(isinstance(scan["records"], list))
    if scan["destination"] != dest:
        return {"state": "unverified", "observation": scan["id"]}
    found = {}
    for item in scan["records"]:
        key = (_token(item["destination"]), _token(item["record_id"]))
        h = _hash(item["content_sha256"])
        require(found.setdefault(key, h) == h)
    matches = sum(d == dest and h == value for (d, _), h in found.items())
    complete = scan["complete"] is True and scan["destination"] == dest
    extra = len(found) - matches
    state = ("partial" if not complete else "duplicate" if matches > 1 else "unexpected effect" if extra else
             "matched" if matches else "missing")
    return dict(state=state, observation=scan["id"], matches=matches, unexpected=extra, complete=complete)


def review(raw, role):
    """Review only this reader's admitted staging originals. Never grant a retry or record a read."""
    packet = json.loads(raw, object_pairs_hook=_object)
    require(packet["schema"] == "work-review/1" and permitted(packet) and packet["environment"] == "staging")
    site, work, scope = (_token(packet[k]) for k in ("installation", "decision_id", "scope"))
    require(scope != "*" and isinstance(packet["events"], list))
    now = instant(packet["review_time"])
    events = [r for r in packet["events"] if permitted(r) and r["installation"] == site
              and r["environment"] == "staging" and r["decision_id"] == work]
    view, _ = trace.compare(events, role, work, packet["decision_time"], packet["review_time"])
    current = view["at_review"]
    admitted = current["records"]
    rows = sorted([r for r in events if r["id"] in admitted and r["kind"] == "original"
                   and r.get("origin_verified") is True and _token(r["origin"])], key=lambda r: r["id"])
    for row in rows:
        instant(row["recorded_at"])
    # Copies of a version must agree on structured details as well as the quoted words.
    distinct, aliases = {}, {}
    for r in sorted(rows, key=lambda e: (instant(admitted[e["id"]]["available_at"]), e["id"])):
        key = (r["source"], r["revision"], r["claim"])
        first = distinct.setdefault(key, r)
        aliases[r["id"]] = first["id"]
        ignore = {"id", "available_at", "visible_to"}
        require(encode({k: v for k, v in r.items() if k not in ignore}) ==
                encode({k: v for k, v in first.items() if k not in ignore}))
    # Direct references can legitimately name a later observation of the same source version.
    rows = [dict(r) for r in distinct.values()]
    for row in rows:
        if "instruction" in row:
            row["instruction"] = aliases.get(row["instruction"], row["instruction"])
        if "supersedes" in row:
            require(isinstance(row["supersedes"], list))
            row["supersedes"] = [aliases.get(k, k) for k in row["supersedes"]]
    accepted = [r for r in rows if r["stage"] == "choice" and r.get("accepted") is True]
    responsibility = {"state": "unclear" if accepted else "unknown"}
    negative = any(r["stage"] == "choice" and r.get("accepted") is False for r in rows)
    if len(accepted) == 1 and not negative:
        a = accepted[0]
        if current["claims"][a["claim"]]["state"] == "direct":
            due = a.get("review_at")
            responsibility = dict(state="accepted", reference=a["id"], owner=_token(a["owner"]),
                                  review_at=due, review_due=None if due is None else instant(due) <= now)
    changes = view["review_changes"]
    paths, changes_seen = {}, []
    if changes is not None:
        # A previously unverified copy cannot consume the first verified arrival.
        earlier = view["at_decision"]["records"]
        new = {r["id"] for r in rows if r["id"] not in earlier}
        prior_paths = {r["claim"] for r in rows if r["id"] in earlier and r["stage"] == "alternative"}
        for r in rows:
            if r["id"] not in new:
                continue
            if r["stage"] == "fact" and "reopens" in r:
                require(isinstance(r["reopens"], list))
                refs = sorted(set(r["reopens"]).intersection(prior_paths))
                if refs:
                    paths[r["id"]] = refs
            if r.get("material_change") is True:
                changes_seen.append(r)
    notices = {}
    for r in changes_seen:
        key = digest(encode([site, work, role, r["source"], r["revision"], r["claim"]]))
        if not any(a["stage"] == "read" and a.get("reader") == role and a.get("change_key") == key
                   and instant(a["recorded_at"]) >= instant(admitted[r["id"]]["available_at"]) for a in rows):
            notices[key] = r["id"]
    # Keep only the structured references needed to understand the private finding.
    keys = ("owner", "review_at", "effective", "expires", "applies_to", "destination", "observed_at",
            "instruction", "accepted", "filing_requested", "exception", "supersedes", "material_change")
    details = {r["id"]: {k: r[k] for k in keys if k in r} for r in rows}
    result = dict(details=details, aliases=aliases, comparison_available=changes is not None, role=role, authority="none", retry_authorised=False, evidence=view,
                  responsibility=responsibility, outstanding=notices, alternatives=paths,
                  guidance=_guidance(rows, scope, now), effect=_effect(rows, now))
    count = len(notices) if changes is not None else "unknown"
    links = len(paths) if changes is not None else "unknown"
    report = [f"# Work review for {role}", "", "Responsibility · " + responsibility["state"],
              f"Unacknowledged changes · {count}", "Guidance · " + result["guidance"]["state"],
              f"Facts linked to earlier alternatives · {links}", "Filing · " + result["effect"]["state"],
              "", "Check the original references in the private record. No action or retry is authorised."]
    return result, "\n\n".join(report) + "\n"
