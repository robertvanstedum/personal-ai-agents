"""Content-free projections for the current owner conversation only."""


def project(doc, listening):
    r = doc["request"]
    events = doc["events"]
    pickup = next((e["at"] for e in events if e["kind"] == "receipt" and e["actor"] == r["to"]), None)
    returned = next((e["at"] for e in events if e["kind"] == "result" and e["actor"] == r["to"]), None)
    state = ("cancelled" if doc["closed"] == "cancelled" else
             "report returned" if returned else
             "owner input requested" if doc.get("needs_you") else
             "working" if pickup and doc["stage"] == "working" else
             "picked up" if pickup else
             "awaiting pickup" if listening else "no recent listener")
    attachment = r.get("attachment") or {}
    return dict(instruction=r.get("action") if r.get("origin") == "owner_message_via_mc" else None,
                attachment=attachment.get("name"), request_id=r["request_id"], to=r["to"], state=state,
                recorded=r["created_at"], pickup=pickup, returned=returned)


def recent(svc, cid):
    from core import agent_requests
    docs = [d for d in agent_requests.for_conversation(svc.root, cid)
            if d["request"].get("conversation_id") == cid]
    return [project(d, svc.listening(d["request"]["to"])) for d in docs[-3:]]
