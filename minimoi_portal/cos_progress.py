"""Owner-only staging projection. No prompts, reports, attachments or state changes."""
import json
import os
import re
import subprocess
import sys


def enabled():
    return os.getenv("MINIMOI_ENV") == "staging" and os.getenv("BASE_URL") == "https://dev.minimoi.ai"


def tags(tags):
    if not enabled():
        return tags
    return [*tags, ("script", {"name": "cos-review-progress", "type": "module",
                               "src": "/static/cos-progress.js?v=56"})]


def workshop(root):
    from core.workshop_journal import brief
    from core.workshop_journal.journal import Journal
    data = Journal(root, "mac", replica=True).brief()
    if "status" in data or data.get("journal_status") != "ok":
        raise ValueError("unavailable")
    reviews = [r for r in data["requests"] if r["action"] == "review"]
    return {"as_of": data["as_of"]["recorded_at"], "total": len(reviews),
            "reviews": [brief.review_progress(data, r["id"]) for r in reversed(reviews[-10:])]}


def replica():
    # Dev mounts a private read-only copy owned by uid 1000. Never relax the journal
    # checks or change the server's uid. Give the reader no portal environment.
    root = os.environ["MINIMOI_WORKSHOPS_DIR"]
    if os.getuid() != 0:
        return workshop(root)
    if root != "/app/data/workshops":
        raise ValueError("unconfigured")
    result = subprocess.run([sys.executable, "-B", "-m", "minimoi_portal.cos_progress"],
                            cwd="/app", user=1000, group=1000, extra_groups=[], env={},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
    return json.loads(result.stdout)


def lookup(config, principal, rid):
    item = _progress(config, principal, rid)
    return item[0] if item else None


def _progress(config, principal, rid):
    from core.agent_requests import ledger
    from .guild_ui.conversations import ConversationNotFound, conversations_of
    if not re.fullmatch(r"r-[a-f0-9]{20,40}", rid):
        return None
    doc = ledger.load(config["agent_asks"].root, rid)
    if not doc or doc["request"]["request_id"] != rid:
        return None
    cid = doc["request"].get("conversation_id")
    if not cid:
        return None
    try:
        conv = conversations_of(config["services"]).get(cid, principal, migrate_legacy=False)
    except ConversationNotFound:
        return None
    if conv["id"] != cid or conv["principal"] != principal:
        return None
    state = "cancelled" if doc["closed"] == "cancelled" else "needs owner" if doc["needs_you"] else doc["stage"]
    if doc["needs_you"] and doc["closed"] is None:
        from .guild_ui.handoff_continuity import reply_id
        recipient = doc["request"]["to"]
        child = reply_id(rid, doc["needs_you"]["event_id"], recipient)
        linked = (ledger.load(config["agent_asks"].root, child) or {}).get("request", {})
        if (linked.get("conversation_id") == cid and linked.get("to") == recipient
                and linked.get("from") == "mc" and linked.get("origin") == "owner_message_via_mc"):
            state = "reply recorded"
    if doc["closed"] == "result":
        from .guild_ui.handoff_continuity import assignment_incomplete, source_card
        purpose = ((source_card(config["agent_asks"].root, cid, rid) or {}).get("binding") or {}).get("purpose")
        if assignment_incomplete(doc, purpose):
            state = "answer incomplete"
    return {"id": rid, "recipient": doc["request"]["to"], "state": state,
            "recorded": doc["request"]["created_at"]}, doc["request"]


def recent(config, principal):
    """On-demand, bounded by the existing recent ledger window. Never return message text."""
    from core.agent_requests import ledger
    root = config["agent_asks"].root
    items = []
    for rid in ledger._all_ids(root):
        progress = _progress(config, principal, rid)
        if not progress:
            continue
        item, req = progress
        cid = req["conversation_id"]
        if req.get("from") != "mc" or not re.fullmatch(r"c-[A-Za-z0-9_-]{1,90}", cid):
            continue
        items.append(dict(item, conversation=cid))
        if len(items) == 8:
            break
    return items


if __name__ == "__main__":
    print(json.dumps(workshop("/app/data/workshops")))
