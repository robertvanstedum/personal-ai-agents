"""One tutor call by a partner, from the fields the model sent to the answer it gets.

Serves DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION v0.2 section 2 and the contract's
section 4. The listener gives this to both partners as ``tutor_tool``. It holds
no lock and no transaction while a tutor works. The listener checks the turn
before the call is sent and again before the answer reaches the model.
"""
from dataclasses import replace
import logging

from core import names
from .owner_choice import ChoiceRefused

_log = logging.getLogger("tutor_access")


class NotOwnersTurn(ValueError):
    """The turn was not started by the owner in his own conversation."""


def cos_turn(owners, session_of):
    """Chief of Staff's owner turns. ``owners`` are the ids this host signs for the one owner.

    A turn is bound to its own conversation's session and to the portal's id for
    the owner. Both are checked against this host's facts and then written in the
    one form the tutors know. Nothing else about the turn changes.
    """
    owners = frozenset(str(owner) for owner in owners)

    def turn(binding):
        ref = binding.source_ref or {}
        conversation, asking = ref.get("conversation_id"), ref.get("turn_id")
        if (not conversation or not asking or not binding.owner_request_id
                or (binding.origin, binding.scope) != ("owner", "owner") or binding.read_only
                or str(binding.principal) not in owners or binding.audience != session_of(conversation)):
            raise NotOwnersTurn()
        bound = replace(binding, principal=names.principal(), audience="owner")
        return bound, ("cos", bound.environment, bound.principal, conversation, bound.owner_request_id), asking
    return turn


def mc_turn(owner, owners):
    """Master Craftsman's owner turns. ``owner`` is the id his notes carry, and must be one of ``owners``."""
    if owner not in owners:
        raise ValueError("the notes belong to another owner")

    def turn(binding):
        if binding.principal != owner or not binding.conversation_id or not binding.note_request_id:
            raise NotOwnersTurn()
        bound = replace(binding, principal=names.principal())
        note = bound.note_request_id
        return bound, ("mc", bound.environment, bound.principal, bound.conversation_id, note), note
    return turn


class PartnerAccess:
    """``serve`` as both listeners call it. ``turn`` names the owner's own request behind a live binding."""

    def __init__(self, seat, partner, choices, turn):
        self.seat, self.partner, self.choices, self.turn = seat, partner, choices, turn

    def serve(self, seat, binding, operation, args, *, dispatch=None):
        """Check what the partner points to, then make the one call it leads to.

        A choice that is refused sends nothing. The owner's words are dropped
        only after a save is confirmed or definitely refused, so an unconfirmed
        save can still be read back.
        """
        if operation == "word":
            return dict(status="refused", code="tool_unavailable", message="Word lookup is not available yet.")
        try:
            if seat != self.seat:
                raise NotOwnersTurn()
            bound, source, asking = self.turn(binding)
            choice = self.choices.choose(source, asking, operation, args)
        except ChoiceRefused as refusal:
            return dict(status="refused", code=refusal.code, message=refusal.message)
        except NotOwnersTurn:
            return dict(status="refused", code="scope_denied", message="Only the owner's own request can use a tutor.")
        except Exception as error:
            _log.warning("tutor request could not be checked (%s)", type(error).__name__)
            return dict(status="refused", code="source_unavailable",
                        message="The conversation could not be read. Nothing was sent.")
        with self.choices.using(source, choice):
            answer = self.partner.serve(seat, bound, operation, {}, dispatch=dispatch)
        if operation == "save" and self._settled(answer, source, choice):
            try:
                self.choices.settle(source, choice)
            except Exception as error:
                # The save's own result stands. The words are dropped at the next settled try.
                _log.warning("a settled tutor request could not be cleared (%s)", type(error).__name__)
        return answer

    def _settled(self, answer, source, choice):
        """A refusal is final only when no sent save is still waiting for its result."""
        return answer["status"] == "done" or (
            answer["status"] == "refused"
            and not self.partner.unconfirmed(choice.installation, source, choice.slot))
