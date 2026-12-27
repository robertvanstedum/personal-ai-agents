"""Bind INIT-2026-0036 synthetic first saves to INIT-2026-0037 §1a names and IDs.

Call only inside a domain's authorized, operation-locked transaction. The domain
resolves local items, preserves ordering and supplies its previous record.
No transport, persistent store or authority is installed here.
"""
from dataclasses import dataclass

from core import names, platform_ids
from .curator_returns import Save, Source
from .return_context import Conversation, Reference, intent_fingerprint
from .tutor_history import Record, Request, recover_or_create


def _check_origin(origin, turn_id, work_id):
    names.require_installation(origin.installation)
    names.require_environment(origin.environment)
    names.require_principal(origin.principal)
    names.require_seat(origin.partner)
    platform_ids.parse(origin.conversation_id, "cnv")
    platform_ids.parse(turn_id, "trn")
    if work_id is not None:
        platform_ids.parse(work_id, "thr")


def tutor_record(request: Request, prior: Record | None, *, saved_at: str) -> Record:
    """Recover the same exchange or make one for a new operation. Reject kind or intent drift.

    The tutor has already resolved the item. This does not run a review or save a record.
    """
    _check_origin(request.origin, request.requesting_turn, request.work_id)
    names.require_domain(request.language)
    platform_ids.parse(request.item_id, "itm")
    for turn in request.turns:
        platform_ids.parse(turn.turn_id, "trn")
    if prior is not None:
        platform_ids.parse(prior.exchange_id, "exc")
    return recover_or_create(request, prior, make_id=lambda: platform_ids.make("exc"), saved_at=saved_at)


@dataclass(frozen=True)
class SaveRequest:
    origin: Conversation
    source: Source
    operation_id: str
    turn_id: str
    reason: str | None = None
    work_id: str | None = None


@dataclass(frozen=True)
class SavedItem:
    save: Save
    origin: Conversation
    saved_at: str
    fingerprint: str

    @property
    def reference(self) -> Reference:
        """Name this save only. No URL, reason or authorization travels in the reference."""
        return Reference(self.origin.installation, self.origin.environment, "curator", "sav", self.save.save_id)


def curator_record(request: SaveRequest, prior: SavedItem | None, *, saved_at: str) -> SavedItem:
    """Build one offline save against an existing source. Refuse changed intent and mismatched scope.

    Never calls Curator. The caller must retain the operation and record atomically.
    """
    origin, source = request.origin, request.source
    _check_origin(origin, request.turn_id, request.work_id)
    names.require_domain("curator")
    platform_ids.parse(source.source_id, "lib")
    if (origin.installation, origin.environment) != (source.installation, source.environment):
        raise ValueError("Source outside conversation scope")
    if not all(isinstance(v, str) and v.strip() for v in
               (source.article_id, source.url, request.operation_id, saved_at)):
        raise ValueError("Missing save provenance")
    if request.reason is not None and not isinstance(request.reason, str):
        raise ValueError("Invalid reason")
    fingerprint = intent_fingerprint(request)
    if prior is None:
        save_id = platform_ids.make("sav")
    else:
        save_id = prior.save.save_id
        platform_ids.parse(save_id, "sav")
    save = Save(source, save_id, request.operation_id, origin.conversation_id, request.turn_id,
                request.reason, request.work_id)
    if prior is not None:
        if prior.origin != origin or prior.save != save or prior.fingerprint != fingerprint:
            raise ValueError("Operation conflicts with the original request")
        return prior
    return SavedItem(save, origin, saved_at, fingerprint)
