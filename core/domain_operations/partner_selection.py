"""INIT-2026-0036 Language and 0037 first-save §6. Assign IDs only to bound selections."""
from dataclasses import dataclass, replace

from core.partner_identities import bind_messages
from utils import credential_scrub, payment_scrub
from .return_context import Conversation, Reference
from .tutor_returns import Turn
from .tutor_sessions import Selection
from .tutor_words import check_word


@dataclass(frozen=True)
class NativeSelection:
    """Host-approved native turn keys. The host reads text and speakers from the bound conversation."""
    installation: str
    language: str
    turns: tuple[str, ...]
    reason: str | None = None
    review_requested: bool = False
    topic: str | None = None
    target: str | None = None
    work_id: str | None = None
    slot: int = 0
    word: str | None = None
    word_meaning: str | None = None
    word_example: str | None = None
    operation = "save"


@dataclass(frozen=True)
class ExchangeRead:
    """Host-held read choice for one owner turn. No choice grants access."""
    installation: str
    language: str
    operation: str
    query: str = ""
    which: str = "all"
    reference: Reference | None = None
    topic: str | None = None
    word_id: str | int | None = None
    work_id: str | None = None


def clean(text):
    """Apply the existing credential and payment checks before storage or transmission of content."""
    return payment_scrub.scrub(credential_scrub.scrub(text)[0]) if text is not None else None


def identify(folder, source, asking, selected, read_turn):
    """Resolve only this authorized native conversation. Refuse missing, changed or foreign turns."""
    seat, environment, owner, native, _ = source
    installation = selected.installation
    scope = [installation, environment, owner, seat, native]
    keys = selected.turns if isinstance(selected, NativeSelection) else ()
    if (not isinstance(keys, tuple) or len(keys) > 100 or len(set(keys)) != len(keys)
            or (isinstance(selected, NativeSelection) and not keys)):
        raise ValueError("invalid selection")
    turns = {}
    for local in dict.fromkeys((asking, *keys)):
        if not isinstance(local, str) or not local.strip():
            raise ValueError("missing native key")
        # The CoS owner request may be a client UUID, while its native message has a t- key.
        turn = read_turn(seat, environment, owner, native, asking, local)
        if (not isinstance(turn, Turn) or turn.turn_id != local or turn.speaker not in ("owner", seat)
                or not isinstance(turn.text, str) or not turn.text.strip()):
            raise ValueError("unavailable native turn")
        turns[local] = turn
    if turns[asking].speaker != "owner":
        raise ValueError("owner request required")

    if isinstance(selected, NativeSelection):
        if type(selected.slot) is not int or selected.slot < 0:
            raise ValueError("invalid save position")
        if selected.reason is not None and (not selected.reason.strip() or selected.reason not in turns[asking].text):
            raise ValueError("reason must come from the owner request")
        check_word(selected.word, selected.word_meaning, selected.word_example)
        if selected.word is not None and not any(selected.word in t.text for t in turns.values()):
            raise ValueError("word must come from the conversation")
    original = turns
    turns = {k: replace(t, text=clean(t.text)) for k, t in original.items()}

    data = bind_messages(folder, scope, {k: (t.speaker, t.text) for k, t in original.items()})
    known = data["turns"]
    origin = Conversation(installation, environment, owner, seat, data["conversation"])
    if isinstance(selected, ExchangeRead):
        return origin, known[asking]["id"]
    attributed = tuple(replace(turns[k], turn_id=known[k]["id"]) for k in keys)
    context = (selected.topic, selected.target, selected.reason,
               selected.word, selected.word_meaning, selected.word_example)
    safe = tuple(clean(text) for text in context)
    cleaned = context != safe or any(original[k] != turns[k] for k in keys)
    return Selection(origin, selected.language, "", known[asking]["id"], attributed,
                     *safe[:3], selected.work_id, selected.review_requested, cleaned, *safe[3:])
