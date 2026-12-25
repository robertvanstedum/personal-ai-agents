"""Staging owner handoffs. A changed message or attachment always needs a new code."""
import fcntl
import hashlib
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime

from core.agent_requests import ledger
from . import agent_ask, mc_tools_wiring, send_cards
from .payment_scrub import scrub

_EDIT = re.compile(r"(?:yes[, ]+)?(?:please )?(?:edit|change|revise) (?:it|that|the card|the message)"
                   r"(?: and)?(?: say| to say| to|:)?\s*[, :]?\s*(.+)", re.I)
_CHAT = re.compile(r"\b(?:pass|include|send|attach|read|share|with)\s+(?:(?:the|this|our|my|that|pasted|full|original)\s+)*"
                   r"(?:chat|conversation|transcript|paste|pasted text)\b", re.I)
_NEGATED = re.compile(r"\b(?:not|never|without|don't|don’t|exclude|omit)\b", re.I)


@contextmanager
def lock(root):
    os.makedirs(root, mode=0o700, exist_ok=True)
    with open(os.path.join(root, ".context-card.lock"), "a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def result(state, reply, **fields):
    return dict(reply=reply, operation=dict(type="send_card", state=state, context_card=True, **fields))


def read(services, principal, cid):
    """Reauthorize and read the paste on both preview and approval. Never save its body in the card."""
    try:
        attachment = mc_tools_wiring.handoff_reader(services, principal)(cid, "pasted text")
        meta, data = ledger.clean_attachment(attachment)
        raw = attachment["text"]
        if scrub(raw, emails=False) != raw or data.decode() != raw.replace("\r\n", "\n").replace("\r", "\n").strip("\n"):
            return None, None
        return attachment, dict(meta, source_sha256=hashlib.sha256(raw.encode()).hexdigest())
    except Exception:
        return None, None


def candidate(text):
    return _SWITCH.fullmatch(text.strip()) or send_cards.parse_reply(text) or _EDIT.fullmatch(text.strip()) or _CHAT.search(text) or send_cards._HEAD.search(text)


def handle(services, principal, conv, svc, text):
    from .api import _BARE_CARD_REPLY
    cid = conv["id"]
    store = send_cards.Store(svc.root)
    if switch := _SWITCH.fullmatch(text.strip()):
        return redirect(switch, store, cid, svc)
    parsed = send_cards.parse_reply(text)
    old = None
    if bare := _BARE_CARD_REPLY.match(text.strip()):
        waiting = [c for c in store._load(cid).get("cards", {}).values() if c["state"] in ("pending", "context_pending")]
        if not any(c["state"] == "context_pending" for c in waiting):
            return None
        if len(waiting) != 1:
            return result("refused", "Several cards are waiting. Name the card by code. Nothing sent.")
        code = waiting[0]["id"]
        if bare["word"].lower() == "cancel":
            return result("unclear", f"To cancel the attachment draft, reply no {code}. Nothing sent.")
        return result("unclear", f"Review card {code} and its attachment before approval. Nothing sent.")
    if parsed:
        kind, code, body = parsed
        old = store.get(cid, code)
        if not old or old["state"] not in ("pending", "context_pending"):
            return None
        if old["state"] == "context_pending":
            if kind == "no":
                store.mark(cid, code, "cancelled")
                return result("cancelled", f"Cancelled {code}. Nothing sent.", card=code)
            if kind == "yes":
                return approve(services, principal, conv, svc, store, old)
            if kind != "edit":
                return result("unclear", f"Nothing sent. Reply edit {code}: new words or no {code}.")
        if kind != "edit":
            return None
    elif match := _EDIT.fullmatch(text.strip()):
        pending = [c for c in store._load(cid).get("cards", {}).values() if c["state"] in ("pending", "context_pending")]
        if not pending:
            return None
        if len(pending) != 1:
            return result("refused", "Several cards are waiting. Name one with edit S-XXXX: new words. Nothing sent.")
        old = pending[0]
        try:
            age = time.time() - datetime.fromisoformat(old["issued_at"]).timestamp()
        except (ValueError, TypeError, KeyError, OSError, OverflowError):
            age = -1
        if not 0 <= age <= 3600:
            return result("refused", "No recent card. Edit by code. Nothing sent.")
        body = match[1].strip()
    else:
        if not _CHAT.search(text):
            return None
        drafts = send_cards.propose(text)
        if not drafts:
            return None
        if len(drafts) != 1 or drafts[0].get("routed_from"):
            return result("refused", "Name one recipient for the pasted chat. Nothing sent.")
        body = drafts[0]["text"]

    to = old["to"] if old else drafts[0]["to"]
    if (agent_ask.handed_on(body, to) or not body or len(body) > ledger.ACTION_MAX or scrub(body) != body
            or re.search(r"[\x00-\x1f\x7f]", body)):
        return result("refused", "Revise the wording for this recipient. Nothing sent.")
    draft = dict(to=to, text=body)
    if _CHAT.search(text) or (old and "context" in old):
        if _NEGATED.search(text):
            return result("refused", "Ambiguous attachment instructions. Cancel the previous card and draft a fresh one. Nothing sent.")
        _, draft["context"] = read(services, principal, cid)
    new = store.revise_context(cid, old, draft)
    if not new:
        return result("refused", "Card changed. Check the current draft. Nothing sent.")
    code = new["id"]
    preview = f'Send to {to}: "{body}"'
    if "context" in new:
        meta = new["context"]
        if not meta:
            return result("held", f'{preview}\nCard {code} is blocked. Paste the complete chat here, then reply '
                          f'edit {code}: read the pasted chat and … with the full question. Nothing sent.', card=code)
        preview += (f'\nAttach the latest pasted text from this chat, {meta["name"]}, {meta["bytes"]} bytes, '
                    f'SHA-256 {meta["sha256"]}. Line endings normalized. Check this is the intended paste.')
    preview += options(svc, new)
    return result("edited" if old else "proposed", f"{preview}\nNothing sent. Reply yes {code} to approve or no {code} to cancel.",
                  cards=[code], card=code)


def approve(services, principal, conv, svc, store, card):
    cid, code = conv["id"], card["id"]
    attachment, meta = read(services, principal, cid)
    if not meta or meta != card["context"]:
        return result("held", f"Paste unavailable or changed. Edit {code} for a new preview. Nothing sent.", card=code)
    args = {}
    from . import saved_handoff
    if saved_handoff.enabled():
        # This path always rereads a separately approved paste.
        args["approval"] = saved_handoff.CAPABILITY
    made = svc.ask(conv, {"text": card["text"]}, f"context:{cid}:{code}", [card["to"]], attachment=attachment, **args)
    if not made or made[0].get("ok") is None:
        store.mark(cid, code, "unknown")
        return result("unknown", f"Recording uncertain for {code}. Check the ledger before any resend.", card=code)
    if not made[0].get("ok"):
        return result("held", made[0].get("error", "Request refused.") + f" Card {code} is waiting.", card=code)
    store.mark(cid, code, "sent")
    return result("sent", svc.words(made) + f' Approved {code} to {card["to"]}: "{card["text"]}" with {meta["name"]}.', card=code)


_SWITCH = re.compile(r"(?:switch|redirect|reassign) (S-[A-Z0-9]{4}) to (codex|claude code|grok)", re.I)


def options(svc, card):
    from .agent_availability import unavailable
    gone = unavailable(svc.root)
    if card["to"] not in gone and svc.listening(card["to"]):
        return ""
    available = [agent_ask.NAMES[a] for a in ("codex", "claude-code", "grok")
                 if a != card["to"] and a not in gone and svc.listening(a)
                 and not agent_ask.held_for_hands(card["text"], a, lambda: agent_ask.managed_claude_code(svc.root))]
    if not available:
        return " No alternate listener confirmed. The draft can wait."
    return (f' Alternate with a recent listener: {", ".join(available)}. '
            f'To propose a different recipient, reply switch {card["id"]} to {available[0]}. '
            'That invalidates this approval code. Nothing is rerouted automatically.')


def redirect(match, store, cid, svc):
    from .agent_availability import unavailable
    code, who = match.groups()
    old = store.get(cid, code.upper())
    if not old or old["state"] not in ("pending", "context_pending"):
        return result("refused", "Only an unsent draft can change recipients. Check pickup before any new request.")
    to = send_cards.agent_id(who)
    if (old["to"] == to or to in unavailable(svc.root) or not svc.listening(to)
            or agent_ask.held_for_hands(old["text"], to, lambda: agent_ask.managed_claude_code(svc.root))
            or agent_ask.handed_on(old["text"], to)):
        return result("refused", "The proposed alternative cannot be confirmed for this task. The original draft is unchanged.")
    draft = dict(to=to, text=old["text"], replaces=old["id"], previous_recipient=old["to"])
    meta = old.get("context")
    if "context" in old:
        if not meta:
            return result("held", "The attachment is missing. Resolve it before switching.")
        draft["context"] = meta
    new = store.revise_context(cid, old, draft)
    if not new:
        return result("refused", "Draft changed. Review the latest version.")
    description = f' Attachment {meta["name"]}, {meta["bytes"]} bytes, SHA-256 {meta["sha256"]}.' if meta else ""
    return result("edited", f'{old["id"]} for {old["to"]} is void. Proposed for {to}: "{old["text"]}".'
                  + description + f' Nothing sent. Approve with yes {new["id"]} or cancel with no {new["id"]}.',
                  card=new["id"], cards=[new["id"]])
