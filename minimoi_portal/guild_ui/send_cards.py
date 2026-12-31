"""Send cards for #618. A message that asks to tell an agent something becomes a card with exact words.
Nothing is sent until the owner replies yes and the card id. edit S-n replaces the words and issues a new card.
The approval is bound to one card id and one exact text (router design v0.2 §7, Q9)."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

from core import owner_referent

from . import agent_ask as ask

_AGENT = r"(?:grok|claude code|claude|codex)"
_TWO = re.compile(
    r"\bto\s+(?P<a>" + _AGENT + r")\b(?P<ta>.*?)\band\s+to\s+(?P<b>" + _AGENT + r")\b(?P<tb>.*?)\s*$",
    re.I | re.S)
# After the name: a colon or comma ("Tell Claude Code: …", staging E2E 4 Dec: with only a space allowed, "Claude Code:" fell
# back to "Claude" and the card read "Code: …"), "to", or a space.
_AFTER = r"(?:\s*[:,]\s*|\s+to\s+|\s+)"
_HEAD = re.compile(r"\b(?:tell|ask|message|contact)\s+(?P<agent>" + _AGENT + r")\b" + _AFTER, re.I)
_ONE = re.compile(
    r"\b(?:tell|ask|message|contact)\s+(?P<agent>" + _AGENT + r")\b" + _AFTER + r"(?P<body>.+?)\s*$",
    re.I | re.S)
_IT = re.compile(r"^(?:please\s+)?(?:tell|send|message)\s+(?:it|that|them)\b(?:\s+now)?(?:\s+to)?\s*(?P<body>.+?)\s*$", re.I | re.S)
_PER = re.compile(r"^per robert[.!]?\s*$", re.I)
_CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# The card id as typed or as speech-to-text writes it (staging, 26 Nov: "Yes, S U 4 W S" sent nothing): a comma or stop
# after the word, and spaces, dashes or dots between the characters. Still exactly S plus the four characters of one id;
# nothing fuzzy, and a remark after the id still does not approve.
_GAP = r"[\s.\-]*"
_CH = "[" + _CODE + "]"
_REPLY = re.compile(
    r"^(?P<word>yes|no|edit)[,.!:]?\s+S" + _GAP + "(?P<c1>" + _CH + ")" + _GAP + "(?P<c2>" + _CH + ")" + _GAP
    + "(?P<c3>" + _CH + ")" + _GAP + "(?P<c4>" + _CH + r")(?![" + _CODE + r"])(?P<rest>.*)$", re.I | re.S)
_NAMED = re.compile(r"\b(?:grok|claude code|claude|codex)\b", re.I)


def agent_id(name: str) -> str:
    key = re.sub(r"\s+", " ", name.strip().lower())
    return {"grok": "grok", "codex": "codex", "claude": "claude-code", "claude code": "claude-code"}[key]


def _visible(text: str) -> str | None:
    """Owner words with quotes and fences removed. An unclosed quote yields nothing, so quoted text cannot send."""
    if not isinstance(text, str):
        return None
    clauses = ask._owner_clauses(text)
    if clauses is None:
        return None
    return " ".join(part.strip() for part in clauses if part and part.strip())


def _body(part: str) -> str:
    part = re.sub(r"^[,:\s]+", "", part or "")
    part = re.sub(r"^(?:on|to|about)\s+", "", part, flags=re.I)
    part = re.split(r"\?", part, maxsplit=1)[0]
    part = re.sub(r"\s*(?:does that sound right)\s*$", "", part, flags=re.I)
    return part.strip(" .")


def _as_typed(text: str, to: str) -> str | None:
    """The card's words as the owner typed them: punctuation and quoted words kept (staging E2E 4 Dec: "Do nothing else;
    reply with just 'E2E ok 7Q4'." became "Do nothing else reply with just"). Who it goes to is still decided on the
    visible words only. Used only when his message names one agent once, so the words cannot come from another clause."""
    heads = list(_HEAD.finditer(text))
    if len(heads) != 1 or agent_id(heads[0]["agent"]) != to:
        return None
    body = " ".join(_body(text[heads[0].end():]).split())
    return body or None


def _one_named(earlier) -> str | None:
    found = []
    for note in earlier or []:
        if not isinstance(note, dict):
            continue
        if note.get("author_kind") not in ("owner", "agent"):
            continue
        for match in _NAMED.finditer(str(note.get("text") or "")):
            found.append(agent_id(match.group(0)))
    uniq = list(dict.fromkeys(found))
    return uniq[0] if len(uniq) == 1 else None


def propose(text, earlier=()) -> list[dict] | None:
    """Cards {to, text} for a clear send, else None. A question still proposes the card. Quoted and negated text does not.
    #780: a card that only asks one agent to reach another ("Tell Claude Code to call Codex and ask …") is Master
    Craftsman's own card to that agent, so the owner approves what will really be sent, and to whom."""
    cards = _propose(text, earlier)
    if not cards:
        return cards
    from .agent_ask import handed_on
    out, by_agent = [], {}
    for card in cards:
        routed = handed_on(card["text"], card["to"])
        if routed:
            card = {"to": routed[0], "text": routed[1].rstrip(".!?,;: ") or routed[1], "routed_from": card["to"]}
        first = by_agent.get(card["to"])
        if first is None:
            by_agent[card["to"]] = card
            out.append(card)
        elif card["text"] != first["text"]:               # two cards now for one agent: one card, both requests in it,
            more = card["text"][:1].upper() + card["text"][1:]                 # so nothing is dropped unseen
            first["text"] = f'{first["text"].rstrip(".!?,;: ")}. {more}'
            first.setdefault("routed_from", card.get("routed_from"))
            if first["routed_from"] is None:
                first.pop("routed_from")
    return out


# What a card says when, apart from passing it on, it holds only a pointer: "and pass this on", "send it over please".
_ONLY_POINTS = re.compile(
    r"(?:and\s+|please\s+|to\s+|about\s+|on\s+|(?:pass|send|forward|give|hand|share|relay|show)\s+(?:(?:it|him|them)\s+)?(?:on\s+)?)*"
    r"(?P<p>" + owner_referent.POINTER + r")(?:\s+(?:on|over|along|too|now|please|as\s+well))*"
    r"(?:\s+and\s+(?:then\s+)?confirm(?:\s+(?:it|receipt|the\s+receipt))?)?[\s.!?]*", re.I)


def completed(cards, earlier, said):
    """(cards with their content written out, None), or (None, plain refusal). A card whose words only point back ("all 3
    issues", "the above") takes the earlier message they point at, quoted on the card the owner approves; where the
    conversation does not make that certain nothing is proposed (issue 756). Nothing here comes from a model."""
    out = []
    for card in cards:
        words, refusal = ask.written_out(card["text"], earlier, said)
        only = _ONLY_POINTS.fullmatch(card["text"])
        if refusal is None and only:
            words = ask.attached_item(card["text"], earlier, None, owner_referent.author_hint(only["p"]) or "")
            refusal = None if words else ask.set_missing(only["p"])
        if refusal:
            return None, refusal
        out.append({**card, "text": str(words)})
    return out, None


def _propose(text, earlier=()) -> list[dict] | None:
    visible = _visible(text)
    if not visible:
        return None
    if re.search(r"\b(?:do not|don't|never|not)\s+(?:tell|ask|send|message|contact)\b", visible, re.I):
        return None
    two = _TWO.search(visible)
    if two and agent_id(two["a"]) != agent_id(two["b"]):
        left, right = _body(two["ta"]), _body(two["tb"])
        if left and right:
            return [{"to": agent_id(two["a"]), "text": left}, {"to": agent_id(two["b"]), "text": right}]
    one = _ONE.search(visible)
    if one:
        to = agent_id(one["agent"])
        body = _as_typed(text, to) or _body(one["body"])
        if body:
            return [{"to": to, "text": body}]
    it = _IT.match(visible.strip())
    if it:
        who = _one_named(earlier)
        body = _body(it["body"])
        if who and body:
            return [{"to": who, "text": body}]
    if _PER.match(visible.strip()):
        for note in reversed(list(earlier or [])):
            if isinstance(note, dict) and note.get("author_kind") == "owner":
                prior = propose(str(note.get("text") or ""), earlier)
                if prior:
                    return prior
        return None
    return None


def parse_reply(text: str):
    """('yes'|'no'|'edit', 'S-XXXX', new words or '') or ('unclear', 'S-XXXX', '') or None.
    A remark after yes does not approve. edit requires a colon and new words."""
    if not isinstance(text, str):
        return None
    match = _REPLY.match(text.strip())
    if match is None:
        return None
    code = "S-" + "".join(match[k] for k in ("c1", "c2", "c3", "c4")).upper()
    word = match["word"].lower()
    rest = match["rest"] or ""
    if word == "edit":
        body = rest[1:].strip() if rest.startswith(":") else ""
        if not body or "\n" in body:
            return "unclear", code, ""
        return "edit", code, body
    if rest.strip(" .!"):
        return "unclear", code, ""
    return ("no" if word == "no" else "yes"), code, ""


def render(cards: list[dict]) -> str:
    lines = [f'Send to {c["to"]}: "{c["text"]}" — yes {c["id"]}' for c in cards]
    lines.append("Nothing is sent until you say yes and the card id. Reply edit S-n: new words to change a card.")
    return "\n".join(lines)


class Store:
    """One file per conversation beside the request ledger. Pending cards only. A yes consumes that id."""

    def __init__(self, root: str):
        self.root = os.path.join(root, "send-cards")

    def _path(self, conversation_id: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]", "", conversation_id or "")
        if not safe:
            raise ValueError("conversation")
        return os.path.join(self.root, safe + ".json")

    def _load(self, conversation_id: str) -> dict:
        try:
            with open(self._path(conversation_id), "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            return doc if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, conversation_id: str, doc: dict) -> None:
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        path = self._path(conversation_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)

    def issue(self, conversation_id: str, drafts: list[dict]) -> list[dict]:
        return self._issue(conversation_id, drafts, self._load(conversation_id))

    def _issue(self, conversation_id, drafts, doc):
        cards = doc.setdefault("cards", {})
        issued = []
        for draft in drafts:
            code = "S-" + "".join(secrets.choice(_CODE) for _ in range(4))
            while code in cards:
                code = "S-" + "".join(secrets.choice(_CODE) for _ in range(4))
            card = {"id": code, "to": draft["to"], "text": draft["text"], "state": "pending",
                    "issued_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            if "replaces" in draft:
                card.update(replaces=draft["replaces"], previous_recipient=draft["previous_recipient"])
            if "context" in draft:
                card.update(state="context_pending", context=draft["context"])
            if "binding" in draft:
                from .saved_handoff import digest
                card.update(binding=draft["binding"], state="preview_pending",
                            generation=digest(draft["binding"]))
            cards[code] = card
            issued.append(card)
        self._save(conversation_id, doc)
        return issued

    def get(self, conversation_id: str, code: str) -> dict | None:
        card = self._load(conversation_id).get("cards", {}).get(code)
        return card if isinstance(card, dict) else None

    def replace(self, conversation_id: str, code: str, text: str) -> dict | None:
        doc = self._load(conversation_id)
        old = doc.get("cards", {}).get(code)
        if not old or old.get("state") != "pending":
            return None
        old["state"] = "edited"
        return self._issue(conversation_id, [{"to": old["to"], "text": text}], doc)[0]

    def revise_context(self, conversation_id, old, draft):
        doc = self._load(conversation_id)
        if old:
            current = doc.get("cards", {}).get(old["id"])
            if current != old or current["state"] not in ("pending", "context_pending"):
                return None
            current["state"] = "edited"
        return self._issue(conversation_id, [draft], doc)[0]

    def newest_pending(self, conversation_id: str, *, within_s: float = 3600, now: float | None = None) -> dict | None:
        """The newest pending card issued in this conversation within ``within_s`` seconds, for a bare "Cancel" or
        "Confirm". Older cards, and cards with no issue time, are answered only by their id."""
        now = time.time() if now is None else now
        best, best_at = None, None
        for card in self._load(conversation_id).get("cards", {}).values():
            if not isinstance(card, dict) or card.get("state") != "pending":
                continue
            try:
                at = datetime.fromisoformat(str(card.get("issued_at"))).timestamp()
            except ValueError:
                continue
            if now - at <= within_s and (best_at is None or at >= best_at):     # a tie: the later-issued card
                best, best_at = card, at
        return best

    def all_pending(self) -> list[tuple[str, dict]]:
        """(conversation id, card) for every pending card, for the owner's waiting view (#788). A file that cannot be
        read raises OSError or ValueError: the view names the source as unreadable, never as empty."""
        out = []
        if not os.path.isdir(self.root):
            if os.path.isdir(os.path.dirname(self.root)):
                return out
            raise OSError("send-card folder not found")
        for name in sorted(os.listdir(self.root)):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(self.root, name), "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict):
                raise ValueError("send-card file is not an object")
            for card in (doc.get("cards") or {}).values():
                if isinstance(card, dict) and card.get("state") == "pending":
                    out.append((name[:-5], card))
        return out

    def mark(self, conversation_id: str, code: str, state: str) -> None:
        doc = self._load(conversation_id)
        if code in doc.get("cards", {}):
            doc["cards"][code]["state"] = state
            self._save(conversation_id, doc)
