"""Tutor-local recovery and partner returns, INIT-2026-0036 Language and INIT-2026-0037 §1a.

The domain supplies its own transaction, ID maker and caller-bound access
check. No shared index, credentials, routes or live storage are introduced.
"""
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Literal
import unicodedata

from .return_context import Conversation, Reference, intent_fingerprint
from .tutor_words import check_word
from .tutor_returns import Exchange, Review, Turn, TutorFeedback, review_exchange, validate_selection


class OperationConflict(ValueError):
    """An existing operation belongs to different intent. This request made no change."""


@dataclass(frozen=True)
class Request:
    origin: Conversation
    language: str
    local_id: str
    item_id: str
    operation_id: str
    requesting_turn: str
    turns: tuple[Turn, ...]
    topic: str | None = None
    target: str | None = None
    reason: str | None = None
    work_id: str | None = None
    review_requested: bool = False
    cleaned: bool = False
    word: str | None = None
    word_meaning: str | None = None
    word_example: str | None = None

    def __post_init__(self):
        if not all(isinstance(v, str) and v.strip() for v in (self.item_id, self.requesting_turn)):
            raise ValueError("Missing tutor item or requesting turn")
        if type(self.review_requested) is not bool:
            raise ValueError("Invalid review choice")
        if self.topic is not None or self.target is not None:
            if not all(isinstance(v, str) and _words(v) for v in (self.topic, self.target)):
                raise ValueError("Practice needs both a topic and a target")
        check_word(self.word, self.word_meaning, self.word_example)
        if any(v is not None and not isinstance(v, str) for v in (self.reason, self.work_id)):
            raise ValueError("Invalid optional provenance")
        c = self.origin
        validate_selection(c.installation, c.environment, self.language, self.local_id,
                           self.operation_id, c.conversation_id, c.partner, self.turns)
        if self.review_requested and not any(t.speaker == "owner" for t in self.turns):
            raise ValueError("Select an owner turn for review")

    def _exchange(self, exchange_id):
        c = self.origin
        return Exchange(c.installation, c.environment, self.language, self.local_id,
                        exchange_id, self.operation_id, c.conversation_id, c.partner,
                        self.turns, self.work_id)


@dataclass(frozen=True)
class Record:
    request: Request
    exchange_id: str
    saved_at: str
    fingerprint: str
    review_finished: bool = False
    feedback: TutorFeedback | None = None
    review_outcome: Literal["stopped", "refused"] | None = None
    word_outcome: Literal["added", "already_there"] | None = None

    @property
    def reference(self) -> Reference:
        """Return an exchange name only. No path, caller rights or content travels with it."""
        c = self.request.origin
        return Reference(c.installation, c.environment, self.request.language, "exc", self.exchange_id)


def recover_or_create(request: Request, prior: Record | None, *, make_id: Callable[[], str],
                      saved_at: str) -> Record:
    """Inside an authorized domain transaction, reuse an identical operation or reject drift.

    The caller locks the operation within installation, environment, principal
    and domain, and atomically persists the result before returning a receipt.
    This function alone neither writes nor authorizes a save.
    """
    fingerprint = intent_fingerprint(request)
    if prior is not None:
        if prior.request != request or prior.fingerprint != fingerprint:
            raise OperationConflict("Operation conflicts with the original request")
        return prior
    if not isinstance(saved_at, str) or not saved_at.strip():
        raise ValueError("Missing save time")
    exchange_id = make_id()
    request._exchange(exchange_id)
    return Record(request, exchange_id, saved_at, fingerprint)


def _visible(caller, record, allowed):
    origin = record.request.origin
    return ((caller.installation, caller.environment, caller.principal)
            == (origin.installation, origin.environment, origin.principal)
            and allowed(caller, record) is True)


def resolve_exchange(caller: Conversation, reference: Reference, records: Iterable[Record],
                     *, allowed: Callable) -> Record | None:
    """Resolve only one currently permitted exact reference. Never substitute a similar exchange."""
    matches = [r for r in records if r.reference == reference]
    if len(matches) == 1 and _visible(caller, matches[0], allowed):
        return matches[0]
    return None


def requested_review(caller: Conversation, record: Record, *, created: bool,
                     finish: Callable[[Record, Record], bool], allowed: Callable,
                     routers: dict, model: str, completion=None) -> Review | Literal["review pending", "stopped", "refused"] | None:
    """Dispatch only for the transaction winner and replay finished feedback in its origin.

    Bind created to the domain insert outcome, never partner input. A retry of
    an unfinished review must wait. The domain conditionally replaces the exact
    pending record before feedback is returned. Save-only stays silent.
    """
    request = record.request
    if caller != request.origin or not request.review_requested:
        return None
    exchange = request._exchange(record.exchange_id)
    if record.review_outcome:
        return record.review_outcome if _visible(caller, record, allowed) else None
    if record.review_finished:
        return Review(exchange, record.feedback) if _visible(caller, record, allowed) else None
    if created is not True:
        return "review pending" if _visible(caller, record, allowed) else None
    result = review_exchange(exchange, allowed=lambda _: _visible(caller, record, allowed),
                             routers=routers, model=model, after=completion)
    if result is None:
        return None
    completed = replace(record, review_finished=True, feedback=result.feedback)
    if finish(record, completed) is not True:
        return None
    return result if _visible(caller, completed, allowed) else None


def _words(text):
    return {word for word in "".join(
        ch if ch.isalnum() else " " for ch in unicodedata.normalize("NFKC", text).casefold()
    ).split()}


def later_question(caller: Conversation, records: Iterable[Record], *, language: str,
                   topic: str, questions: dict[tuple[str, str], str], allowed: Callable) -> str | None:
    """Return only a vetted question for one accessible target in a fresh conversation.

    The domain supplies scoped candidates and a trusted question catalog. Multiple
    distinct targets or overlap with target words suppress the invitation.
    """
    question = questions.get((language, topic))
    if not isinstance(question, str) or not question.strip().endswith("?") or not _words(question):
        return None
    candidates = []
    for record in records:
        req = record.request
        if (req.language == language and req.target and req.topic == topic
                and req.origin.conversation_id != caller.conversation_id
                and _visible(caller, record, allowed)):
            candidates.append(record)
    # A different partner can supply the surrounding dialogue. Its own
    # exchange remains distinct even when the intended practice is identical.
    if len({r.request.target for r in candidates}) != 1:
        return None
    if _words(candidates[0].request.target) & _words(question):
        return None
    return question if all(_visible(caller, r, allowed) for r in candidates) else None
