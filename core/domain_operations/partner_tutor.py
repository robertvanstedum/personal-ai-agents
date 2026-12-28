"""INIT-2026-0036 Language. Bind signed tutor calls to retained private owner requests."""
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid5

from core.partner_identities import IdentityUnavailable, by_conversation
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS, DomainError, RequestOrigin, TransportUnknown
from core.domain_api.client import NotApplied, NotSent, Verified
from .partner_selection import ExchangeRead, NativeSelection, clean, identify
from .return_context import Conversation, intent_fingerprint
from .tutor_returns import Turn
from .session_files import read_document, session_lock, write_document
from .tutor_sessions import Selection

_NAMESPACE = UUID("4352c08c-54e8-430a-8961-db67664556a3")


@dataclass(frozen=True)
class TutorRequest:
    """One trusted host selection per owner request. No text or IDs from tool arguments."""
    operation: str
    selection: Selection
    word_id: str | None = None


@dataclass(frozen=True)
class PendingSave:
    """A trusted host may reauthorize the exact pending selection after restart."""
    installation: str
    intent: str
    slot: int = 0


def _key(installation, source):
    # Keep the request stable across runs, claim generations and tool calls.
    return sha256(json.dumps([installation, *source]).encode()).hexdigest()


def _refuse(code):
    return dict(status="refused", code=code, message="This tutor request is unavailable.")


# For a refusal after the turn ended. The refused call may follow a save that was made, so it never says "nothing was done".
TURN_ENDED = ("This turn has ended, so nothing more is sent to the tutor for it. A save already made in it stands. "
              "A save whose answer did not arrive may have been made.")


def after_turn(operation, answer):
    """What may still be said of a save whose turn ended while it was out, or None for the ordinary refusal.

    A made save stays made and an unknown one stays unknown. Neither carries
    anything of the tutor's answer, because this goes back to the model.
    """
    if operation != "save" or answer["status"] not in ("done", "unknown"):
        return None
    if answer["status"] == "done":
        return dict(status="done", code="saved_turn_ended", data={},
                    message="The save was already made when this turn ended. It stays, and MiniMoi has recorded it.")
    return dict(status="unknown", code="tutor_unconfirmed", data={},
                message="This turn ended before the tutor confirmed the save. It is not known whether it was made.")


class PartnerTutor:
    """Use a private partner journal and a host lookup keyed by the bound source."""

    def __init__(self, folder, clients, lookup, *, read_turn=None, authorize_save=None, stops=None):
        self.folder = Path(folder)
        self.clients = clients
        self.lookup = lookup
        self.read_turn = read_turn
        self.authorize_save = authorize_save
        self.stops = stops      # StopSender, or None: a Stop is then not passed on to the tutors

    def serve(self, seat, binding, operation, args, *, dispatch=None):
        """Retry the same save only. Never infer success from a prior local receipt."""
        if args or binding.environment not in SIGNED_REQUEST_ENVIRONMENTS or operation not in ("save", "practice", "word", "find", "open"):
            return _refuse("arguments_invalid")
        if seat == "cos":
            if (binding.origin, binding.scope, binding.audience, binding.agent_entry) != (
                    "owner", "owner", "owner", "cos-agent-a"):
                return _refuse("scope_denied")
            conversation = (binding.source_ref or {}).get("conversation_id")
            request = binding.owner_request_id
            asking = (binding.source_ref or {}).get("turn_id")
        elif seat == "mc":
            conversation, request = binding.conversation_id, binding.note_request_id
            asking = request
        else:
            return _refuse("scope_denied")
        if not all(isinstance(x, str) and x for x in (conversation, request)):
            return _refuse("source_missing")
        source = (seat, binding.environment, binding.principal, conversation, request)
        try:
            selected = self.lookup(*source)
            # The host retains an ordinal for each approved save. Models cannot select it.
            if isinstance(selected, (NativeSelection, PendingSave)) and selected.slot:
                if type(selected.slot) is not int or selected.slot < 0:
                    return _refuse("arguments_invalid")
                operation_source = (*source, selected.slot)
            else:
                operation_source = source
            if operation == "save" and not isinstance(selected, (NativeSelection, PendingSave)):
                return _refuse("source_missing")
            if operation in ("find", "open") and not isinstance(selected, ExchangeRead):
                return _refuse("source_missing")
            if isinstance(selected, PendingSave):
                if operation != "save":
                    return _refuse("selection_missing")
                key = _key(selected.installation, operation_source)
                with session_lock(self.folder, key):
                    fields = read_document(self.folder / (key + ".json"))["selection"]
                fields["origin"] = Conversation(**fields["origin"])
                fields["turns"] = tuple(Turn(**t) for t in fields["turns"])
                restored = Selection(**fields)
                if (restored.origin.installation != selected.installation
                        or restored.operation_id != str(uuid5(_NAMESPACE, key))
                        or intent_fingerprint(restored) != selected.intent):
                    return _refuse("selection_changed")
                # An approval digest authenticates intent, not the completeness of a restored host.
                try:
                    doc = by_conversation(self.folder, restored.origin.conversation_id)
                    if (doc["scope"] != [selected.installation, binding.environment, binding.principal, seat, conversation]
                            or doc["turns"][asking]["id"] != restored.requesting_turn
                            or not {t.turn_id for t in restored.turns} <= {r["id"] for r in doc["turns"].values()}):
                        raise IdentityUnavailable("inconsistent recovery")
                except (KeyError, TypeError, ValueError, OSError):
                    return dict(status="unknown", code="identity_restore_required",
                                message="Restore the original conversation identities before recovery.")
                # Never retransmit a previously allowed secret after a stricter privacy rule.
                words = [restored.reason, restored.topic, restored.target, restored.word, restored.word_meaning,
                         restored.word_example, *(t.text for t in restored.turns)]
                if any(clean(word) != word for word in words):
                    return dict(status="unknown", code="privacy_changed",
                                message="The previous save is unconfirmed. Its wording needs a new privacy check.")
                selected = TutorRequest("save", restored)
            if not selected or operation != selected.operation:
                return _refuse("selection_missing")
            if isinstance(selected, ExchangeRead) and selected.operation not in ("find", "open", "word", "practice"):
                return _refuse("arguments_invalid")
            if isinstance(selected, (NativeSelection, ExchangeRead)):
                if self.read_turn is None:
                    return _refuse("source_missing")
                try:
                    resolved = identify(self.folder, source, asking, selected, self.read_turn)
                except IdentityUnavailable:
                    return _refuse("identity_restore_required")
                except (ValueError, KeyError):
                    return _refuse("source_unavailable")
                if isinstance(selected, NativeSelection):
                    item, origin = resolved, resolved.origin
                else:
                    item = selected
                    origin, requesting_turn = resolved
            else:
                item = selected.selection
                origin = item.origin
                requesting_turn = item.requesting_turn
            client = self.clients[item.language]
            profile = client.client.profile
            if ((origin.partner, origin.environment, origin.principal) != source[:3]
                    or (profile.actor, profile.environment, profile.principal) != source[:3]
                    or profile.installation != origin.installation or profile.domain != item.language):
                return _refuse("scope_denied")
            if operation == "save":
                # A recovered journal cannot overrule a withdrawn grant or a changed native turn.
                if self.authorize_save is not None and self.authorize_save(profile, item) is not True:
                    return _refuse("source_unavailable")
                return self._save(operation_source, item, client, dispatch, binding)
            # The requesting turn belongs to the reader, independently of the saved exchange.
            source_origin = RequestOrigin(origin.installation, origin.conversation_id, requesting_turn,
                                          work_thread_id=item.work_id)
            by_text = operation == "word" and isinstance(selected, ExchangeRead) and bool(selected.query)

            def read(_reconcile):
                if operation == "find":
                    return client.find(source_origin, clean(item.query), item.which)
                if operation == "open":
                    return client.open_exchange(source_origin, item.reference)
                if operation == "practice":
                    return client.invite(source_origin, item.topic)
                if by_text:
                    return self._word(client, source_origin, clean(item.query))
                return client.word(source_origin, selected.word_id)

            if operation == "word" and selected.word_id is None and not by_text:
                return _refuse("arguments_invalid")
            with self._out(binding, client, origin.conversation_id, requesting_turn):
                reply = dispatch(None, read) if dispatch else read(False)
            if by_text:
                return reply
            if reply.status != 200:
                return _refuse("read_denied")
            return dict(status="done", code="ok", message=reply.body.get("message", "Tutor lookup complete."), data=reply.body)
        except Exception:
            # A transport or local disk failure may follow a successful remote commit.
            return dict(status="unknown", code="tutor_unconfirmed",
                        message="Unconfirmed. Recover using the same owner request.")

    @staticmethod
    def _word(client, origin, text):
        """The answer about one entry of the owner's word list.

        Not in the list and no right to look read the same. A list that could
        not be read is said to be that, because "not found" would be untrue.
        """
        body = {"matches": [], "more": False}
        if client.language + ".tutor.word" in client.client.profile.capabilities:
            try:
                reply = client.word_by_text(origin, text)
                body = reply.body
                fields = {client.language, "english", "status"}
                rows = body["matches"]
                if (reply.status != 200 or set(body) != {"matches", "more"} or type(body["more"]) is not bool
                        or type(rows) is not list or len(rows) > 5
                        or any(type(row) is not dict or not row or not set(row) <= fields for row in rows)):
                    raise ValueError("invalid word answer")
            except Exception:
                return dict(status="refused", code="word_list_unavailable",
                            message="The word list could not be read. This does not mean the word is missing.")
        if not body["matches"]:
            message = "Not found, or not available to you."
        elif len(body["matches"]) == 1:
            message = "Tutor lookup complete."
        else:
            message = "Several entries fit. Ask the owner which one he means."
        return dict(status="done", code="ok", message=message, data=body)

    def _out(self, binding, client, conversation_id, requesting_turn):
        """Held around the turn's last check and the call, so a Stop between the two still sends its note."""
        if self.stops is None or binding is None:
            return nullcontext(SimpleNamespace(keep=False))
        return self.stops.out(binding.turn_id, client, conversation_id, requesting_turn)

    def unconfirmed(self, installation, source, slot=0):
        """True while a sent save has no confirmed or refused result, or when that cannot be read."""
        key = _key(installation, (*source, slot) if slot else source)
        try:
            return "selection" in read_document(self.folder / (key + ".json"))
        except FileNotFoundError:
            return False
        except (ValueError, OSError):
            return True

    def _save(self, source, item, client, dispatch, binding=None):
        # A new run, claim generation or lost local file must not mint a second save.
        key = _key(item.origin.installation, source)
        item = replace(item, operation_id=str(uuid5(_NAMESPACE, key)))
        identity = dict(operation_id=item.operation_id, intent=intent_fingerprint(item))
        # Retain only the selection while uncertain. Remove its text on confirmation.
        pending = dict(identity, selection=json.loads(json.dumps(asdict(item))))
        path = self.folder / (key + ".json")
        with session_lock(self.folder, key):
            try:
                previous = read_document(path)
            except FileNotFoundError:
                previous = None
                write_document(path, pending)
            else:
                if any(previous.get(k) != v for k, v in identity.items()):
                    return _refuse("selection_changed")
                if set(previous) == {*identity, "refused"}:
                    return dict(status="refused", code="save_refused",
                                message="The tutor already refused this save, so nothing was saved.")
                if "selection" in previous:
                    if previous != pending:
                        raise ValueError("damaged pending request")
                elif set(previous) != {*identity, "receipt"}:
                    raise ValueError("damaged receipt")

        initial = sent = False

        def not_sent():
            # The first attempt certainly never left, so the same request may start afresh. Only the attempt
            # that wrote the pending record reaches this, and every other one can only read back.
            with session_lock(self.folder, key):
                if read_document(path) == pending:
                    path.unlink()
            return dict(status="refused", code="save_not_sent",
                        message="The save was not sent to the tutor, so nothing was saved. The same request can be tried again.")

        with self._out(binding, client, item.origin.conversation_id, item.requesting_turn) as call:
            def send(reconcile):
                nonlocal initial, sent
                sent = True
                initial = not reconcile and previous is None
                # The tutor may still be correcting after this call has ended without a final answer.
                call.keep = item.review_requested
                try:
                    return client.submit(item, recover_only=not initial)
                except TransportUnknown:
                    raise
                except DomainError:
                    return NotSent(item.operation_id)       # refused by the client's own checks, before any sending

            try:
                result = dispatch(identity, send) if dispatch else send(False)
            except Exception:
                # Only a first attempt that never left is known not to be saved. Any other may have been.
                if sent or previous is not None:
                    raise
                return not_sent()
            if (initial and isinstance(result, (NotApplied, NotSent))) or (
                    isinstance(result, Verified) and result.body.get("review") != "review pending"):
                call.keep = False
        if initial and isinstance(result, NotSent):
            return not_sent()
        if isinstance(result, NotApplied):
            # A denied read-back says nothing about whether an earlier attempt was saved.
            if previous is not None and "selection" in previous:
                raise ValueError("unconfirmed")
            if initial:
                with session_lock(self.folder, key):
                    if read_document(path) == pending:
                        write_document(path, dict(identity, refused=True))
            if result.code == "word_list_unavailable":
                return dict(status="refused", code=result.code,
                            message="The tutor's word list could not be changed, so nothing was saved.")
            return dict(status="refused", code=result.code, message="The tutor refused the save, so nothing was saved.")
        if not isinstance(result, Verified):
            raise ValueError("unconfirmed")
        receipt = dict(reference=result.body["reference"], session_id=result.body["session_id"])
        with session_lock(self.folder, key):
            previous = read_document(path)
            confirmed = dict(identity, receipt=receipt)
            if previous not in (pending, confirmed):
                raise ValueError("inconsistent receipt")
            write_document(path, confirmed)
        # The owner is told what was saved from this host's own selection, never from what the tutor returned.
        saved = dict(tutor=item.language, turns=[dict(speaker=turn.speaker, text=turn.text) for turn in item.turns],
                     reason=item.reason, correction_requested=item.review_requested)
        message = "Tutor save confirmed."
        if item.word is not None:
            saved.update(word=item.word, word_meaning=item.word_meaning, word_example=item.word_example)
            message += (f" The word is now in the {item.language.capitalize()} word list. The owner can undo it on that tutor's "
                        "Partner saves page." if (result.body.get("word") or {}).get("outcome") == "added" else
                        f" The word was already in the {item.language.capitalize()} word list and was left as it was.")
        return dict(status="done", code="ok", message=message, data=dict(result.body, saved=saved))
