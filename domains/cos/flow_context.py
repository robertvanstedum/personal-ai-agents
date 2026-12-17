"""Owner-only Dev evidence. No fresh tool grants, outgoing requests or retries."""
from contextlib import closing
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import sqlite3

from domains.cos.history import backend_session, from_environ
from domains.cos.mc_send import NOTE_PREFIX, ANSWERED_HEAD, NOT_ANSWERED_HEAD

_RELEASE = re.compile(r"\b(?:staging|dev|deploy\w*|releases?|rollouts?|package 43|specs?|agent communication)\b", re.I)
_HANDOFF = re.compile(r"\b(?:mc|master craftsman|codex|claude code|grok|listener\w*|connector\w*|handoffs?|hand[- ]offs?|"
                      r"picked up|pickups?|deliver\w*|receipts?|resend|sent|send|queued|reply|replied|status|agent communication)\b", re.I)


def _release():
    from core.mc_tools.staging_receipt import read
    r = read()
    if not r:
        return "No matching Dev portal receipt available here. Deployment unknown from this source."
    return (f"Staging portal verified at {r['at']} on private {r['branch']} commit {r['commit']}. "
            "This operator receipt covers the portal overlay alone. Current health, production and laptop pickup "
            "need independent evidence. A public base SHA cannot disprove this deployment. "
            "Package 43 design summary from coordination/integration/flow/SPEC.md: MC can read limited status "
            "while drafting. The originating chat shows handoff milestones. The native five-seat trial is separate. "
            "This is a summary, not a live review of the complete specification.")


def _deliveries(history, cid, turn):
    path = Path(os.environ.get("COS_TOOL_BINDINGS_FILE", ""))
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        return "CoS delivery history unavailable."
    # Use only this chat's metadata. Never copy the request, the reply or free-form refusal text.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        rows = db.execute("SELECT delivery_id,state,at FROM mc_deliveries WHERE conversation_id=? "
                          "ORDER BY at DESC, rowid DESC LIMIT 5", (cid,)).fetchall()
    if not rows:
        return "No CoS-to-MC delivery recorded in this chat at this check."
    page = history.turns(cid, before_seq=turn["seq"], limit=50)
    notes = {n["note_id"]: n["text"] for n in page["notes"] if n.get("conversation_id") == cid}
    lines = ["Latest CoS-to-MC records in this chat before this turn's tools, newest first."]
    for did, state, at in rows:
        if not re.fullmatch("[a-f0-9]{40}", did):
            continue
        when = datetime.fromisoformat(at.replace("Z", "+00:00")).isoformat()
        label = "refused" if state == "refused" else "outcome unknown, check before any retry"
        if state == "sent":
            note = notes.get(NOTE_PREFIX + did, "")
            label = ("MC answered" if note.startswith(ANSWERED_HEAD) else
                     "MC reported no answer" if note.startswith(NOT_ANSWERED_HEAD) else
                     "accepted by MC, no matching answer visible in this window")
        lines.append(f"{when} {did} {label}")
    return "\n".join(lines)


def evidence(request):
    """Admit only the bound owner's own stored Dev chat. Missing evidence never blocks the turn."""
    if (os.getenv("MINIMOI_COS_FLOW") != "1" or os.getenv("MINIMOI_ENV") != "staging"
            or os.getenv("MINIMOI_ROLE") != "standby" or os.getenv("BASE_URL") != "https://dev.minimoi.ai"
            or os.getenv("COS_STORE_ENVIRONMENT") != "dev" or request.channel not in ("html_text", "html_voice", "api_text")):
        return ""
    b = request.binding
    if not isinstance(b, dict) or b.get("origin") != "owner" or b.get("principal") != os.getenv("COS_OWNER_PRINCIPAL", "robert"):
        return ""
    try:
        ref = b.get("history")
        if not isinstance(ref, dict) or not ref.get("conversation_id"):
            return ""
        cid = ref["conversation_id"]
        if backend_session(cid) != request.conversation_id:
            return ""
        history = from_environ(os.environ)
        if history is None:
            return ""
        chat = history.conversation(cid)
        if (not chat or chat.get("environment") != "dev" or chat.get("conversation_id") != cid
                or chat.get("private") or chat.get("read_only")):
            return ""
        turn = history.turn(cid, ref["turn_id"])
        if not turn or turn.get("conversation_id") != cid or turn.get("turn_id") != ref["turn_id"]:
            return ""
        release, handoff = _RELEASE.search(turn["user_text"]), _HANDOFF.search(turn["user_text"])
        from domains.cos import work_files
        executive = work_files.context(history, b, turn["user_text"])
        lines = [executive] if executive else []
        if release:
            lines.append(_release())
        from core.mc_tools import staging_receipt
        lines.append(staging_receipt.guidance(turn["user_text"]))
        if handoff or re.search(r"\b(?:resume|continue|progress|assignment|where were we)\b", turn["user_text"], re.I):
            lines.append("CoS sends to MC through its own authorized route. A CoS receipt proves only MC intake. "
                         "The Mac listener offers work to an available session. Only a recipient receipt proves "
                         "pickup. Only a result proves a report. Neither proves owner acceptance. Never assume "
                         "availability, attachment transfer or an alternate dispatch. Investigate uncertain delivery "
                         "before proposing another agent. Source: core/agent_requests/connection.py.")
            try:
                lines.append(_deliveries(history, cid, turn))
            except (KeyError, OSError, ValueError, TypeError, sqlite3.Error):
                lines.append("CoS delivery history unavailable.")
        return "\n".join(lines)
    except Exception as exc:  # Optional context, keep unavailable evidence out of the turn.
        logging.getLogger(__name__).warning("Dev CoS evidence unavailable (%s)", type(exc).__name__)
        return ""
