"""Signed CoS and MC exchanges for INIT-2026-0036 Language, domain API v2 (door H).

An opt-in non-production blueprint. No running app registers it. Bind a separate
key registry, tutor root and numeric-owner mapping for each domain.
"""
from dataclasses import asdict, replace
import hashlib
import re

from flask import Blueprint, Response, request

from core import names, platform_ids
from core.domain_api.admission import caller_from_verified
from core.domain_api.receiver import SignedReceiver
from core.domain_api.contract import DomainError, RequestOrigin, decode, packed, require
from core.domain_api.flask_adapter import verify_request
from core.domain_api.protocol import VERSION_2, response_signature
from .return_context import Conversation
from .tutor_history import OperationConflict, Record
from .tutor_returns import QUESTIONS, Review, Turn
from .tutor_search import search, clean_feedback, UNAVAILABLE
from .tutor_sessions import Selection, TutorSessions


def _base(language):
    require(language in ("german", "portuguese"), "invalid_tutor")
    return "/internal/domain-api/v1/" + language + "/tutor"


def _selection(caller, language, op, body):
    required = {"conversation_id", "requesting_turn", "turns", "review_requested"}
    require(required <= body.keys() <= required | {"topic", "target", "reason", "work_id", "cleaned"},
            "invalid_selection")
    require(type(body.get("cleaned", False)) is bool, "invalid_cleaning_flag")
    require(type(body["review_requested"]) is bool and isinstance(body["turns"], list)
            and 1 <= len(body["turns"]) <= 100, "invalid_selection")
    turns = []
    for turn in body["turns"]:
        require(isinstance(turn, dict) and set(turn) == {"speaker", "text", "turn_id"}
                and turn["speaker"] in ("owner", caller.partner)
                and isinstance(turn["text"], str) and turn["text"].strip(), "invalid_turn")
        platform_ids.parse(turn["turn_id"], "trn")
        turns.append(Turn(**turn))
    platform_ids.parse(body["requesting_turn"], "trn")
    if body.get("work_id") is not None:
        platform_ids.parse(body["work_id"], "thr")
    return Selection(caller, language, op, body["requesting_turn"], tuple(turns),
                     body.get("topic"), body.get("target"), body.get("reason"),
                     body.get("work_id"), body["review_requested"], body.get("cleaned", False))


class TutorClient:
    """Partner-side calls through a provisioned DomainClient. No discovery or automatic retries."""

    def __init__(self, client):
        require(client.version == VERSION_2, "client_scope_invalid")
        self.client = client
        self.language = client.profile.domain
        self.base = _base(self.language)

    def submit(self, selection: Selection, *, recover_only=False):
        """Send selected turns using a retained operation UUID. Unknown requires same-operation recovery."""
        profile = self.client.profile
        origin = selection.origin
        require((origin.partner, origin.environment, origin.principal, selection.language)
                == (profile.actor, profile.environment, profile.principal, profile.domain), "scope_denied")
        names.require_installation(origin.installation)
        body = asdict(selection)
        for key in ("origin", "language", "operation_id"):
            del body[key]
        body["conversation_id"] = origin.conversation_id
        route = "/exchanges/recover" if recover_only else "/exchanges"
        source = RequestOrigin(origin.installation, origin.conversation_id, selection.requesting_turn,
                               tuple(turn.turn_id for turn in selection.turns), selection.work_id)
        return self.client.submit(self.base + route, body, operation_id=selection.operation_id, origin=source,
                                  capability=self.language + ".tutor.save",
                                  expected_request_digest=hashlib.sha256(packed(body)).hexdigest())

    def _query(self, origin, value):
        """Keep the tutor schema check before transport. A question never claims a save ID."""
        require(self.client.profile.domain in ("german", "portuguese"), "scope_denied")
        require(type(value) is dict and isinstance(value.get("conversation_id"), str), "invalid_query")
        if set(value) == {"conversation_id", "reference"}:
            ref = value["reference"]
            require(type(ref) is dict and set(ref) == {"installation", "environment", "domain", "kind", "platform_id"}
                    and all(isinstance(v, str) and v for v in ref.values()), "invalid_reference")
        else:
            require(set(value) == {"conversation_id", "query", "which"} and isinstance(value["query"], str)
                    and len(value["query"]) <= 300 and value["which"] in ("all", "first", "latest"), "invalid_query")
        require(value["conversation_id"] == origin.conversation_id, "origin_mismatch")
        return self.client.ask(self.base + "/exchanges/query", value, origin=origin,
                               capability=self.language + ".tutor.read")

    def find(self, origin, query, which="all"):
        """Find permitted clues. Only an explicit first or latest request narrows by order."""
        return self._query(origin, dict(conversation_id=origin.conversation_id, query=query, which=which))

    def open_exchange(self, origin, reference):
        """Recheck an exact exchange. A reference confers no right to read its text."""
        return self._query(origin, dict(conversation_id=origin.conversation_id, reference=asdict(reference)))

    def invite(self, origin, topic):
        """Ask for one vetted question in a new conversation. Never send the target phrase."""
        platform_ids.parse(origin.conversation_id, "cnv")
        require((self.language, topic) in QUESTIONS, "unknown_topic")
        return self.client.read(f"{self.base}/practice/{origin.conversation_id}/{topic}", origin=origin)

    def word(self, origin, local_id):
        """Read one visible vocabulary entry by native ID under the caller's current rights."""
        require(re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", str(local_id)), "invalid_word")
        return self.client.read(f"{self.base}/words/{local_id}", origin=origin)


def _result(ctx, result):
    review = result.review
    feedback = None
    if isinstance(review, Review):
        feedback = asdict(review.feedback) if review.feedback else None
        review = review.status
    ref = result.reference
    receipt = dict(schema="minimoi.domain-operation/1", state="verified",
                   operation_id=ctx.operation_id, request_digest=ctx.request_digest,
                   domain=ref.domain, actor=ctx.profile.actor, capability="tutor.save",
                   target_revision=1, replayed=result.replayed, result="saved",
                   target_ref=f"{ref.domain}:{ref.kind}:{ref.platform_id}",
                   recorded_at=result.recorded_at, content_state="stored", undo={"available": False})
    return dict(receipt=receipt, reference=asdict(ref), session_id=result.session_id,
                review=review, feedback=clean_feedback(feedback))


def tutor_blueprint(*, language, installation, owner_id, registry, root, router, model, read_word, can_open=None,
                    environment, receiver, admission, live_turn, request_ok, selection_ok, word_ok, record_ok, same_live_turn=None):
    """Build isolated dev or staging handlers. Actor, principal and user come solely from verified profiles.

    Lock order for a write is registry, native history, current rights. The native
    append assumes its caller holds the history lock. Admission callbacks must
    read bounded local facts only and must never acquire the history lock.
    A slow review may expire. Recover the original save without reissuing it.
    The receiver rejects unknown seats before signing. Do not retry automatically.
    Unconfirmed effects are reported as unknown. No browser identity fallback.
    """
    names.require_installation(installation)
    require(environment in ("dev", "staging"), "invalid_tutor_environment")
    require(type(owner_id) is int and owner_id > 0, "invalid_owner")
    bp = Blueprint(language + "_tutor", __name__, url_prefix=_base(language))
    require(isinstance(receiver, SignedReceiver) and
            (receiver.auth.domain, receiver.auth.installation, receiver.auth.environment, receiver.auth.lookup)
            == (language, installation, environment, registry.lookup), "receiver_mismatch")
    auth = receiver

    def dispatch(action, *, conversation_id=None, topic=None, word=None, recover_only=False, querying=False):
        capability = language + ".tutor." + action
        try:
            ctx, raw = verify_request(auth, request, capability=capability)
        except DomainError as error:
            return Response(status=error.status)
        profile = ctx.profile

        expected = caller_from_verified(ctx, kind="agent")

        def guarded(permission, item, change):
            """Check current rights and identity at the effect. Provider work stays outside."""
            def available():
                if request_ok(ctx) is not True:
                    return False
                if item is None:
                    return True
                if isinstance(item, Record):
                    return record_ok(ctx, item)
                if isinstance(item, Selection):
                    return selection_ok(ctx, item)
                if permission == "word" and isinstance(item, str):
                    return word_ok(ctx, item)
                return False
            def run():
                auth.revalidate(ctx, capability=capability)
                return change()
            return admission.apply(profile.key_id, language + ".tutor." + permission, run,
                                   expected=expected, live_turn=lambda: live_turn(ctx),
                                   record_ok=available)

        def complete_review(record, attach):
            """Only finish an already dispatched review of this exact saved operation.

            The credential's current lifetime governs attachment. The signed
            request retains its original expiry for starting work and disclosure.
            """
            require(record.request.operation_id == ctx.operation_id and record.request.review_requested
                    and not record.review_finished, "invalid_review", 403)
            key = profile.key_id
            def current():
                receiver.lock.require_signed()
                require(registry.lookup(key) == profile, "scope_denied", 403)
                return request_ok(ctx) is True and record_ok(ctx, record) is True
            rights = admission.store.load(key)
            principal = replace(expected, expires_at=rights.expires_at)
            def finish():
                admission.check(key, language + ".tutor.read", expected=principal,
                                live_turn=lambda: live_turn(ctx), record_ok=current)
                return attach()
            return admission.apply(key, language + ".tutor.review", finish, expected=principal,
                                   live_turn=lambda: live_turn(ctx), record_ok=current)

        def reply(value, status=200):
            blob = packed(value)
            signature = response_signature(profile, nonce=ctx.nonce, status=status, raw=blob, version=ctx.version)
            return Response(blob, status=status, mimetype="application/json",
                            headers={"X-MiniMoi-Receipt": signature, "Cache-Control": "no-store"})

        def permitted(_, permission, item=None):
            auth.revalidate(ctx, capability=capability)
            if language + ".tutor." + permission not in profile.capabilities:
                return False
            if action == "read" and item is not None:
                # Filter individual candidates under live request authority. A
                # denied record must not suppress unrelated visible exchanges.
                def visible():
                    return (isinstance(item, Record) and can_open is not None
                            and can_open(profile, item) is True and record_ok(ctx, item) is True)
                if not guarded(permission, None, visible):
                    return False
                if not querying:
                    practice_sources.append(item)
                return True
            guarded(permission, item, lambda: True)
            if action == "save" and permission == "read" and isinstance(item, Record):
                saved_record[:] = [item]
            return True

        writing = False
        disclosed = []
        practice_sources = []
        saved_record = []
        try:
            require(profile.actor in ("cos", "mc") and profile.numeric_user_id == owner_id
                    and profile.principal == names.principal(), "scope_denied", 403)
            if action == "word":
                require(re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", word), "invalid_word")
                auth.revalidate(ctx, capability=capability)
                def visible_word():
                    entry = read_word(owner_id, word)
                    if entry is None or str(entry["id"]) != word:
                        return None
                    return {k: entry[k] for k in ("id", language, "english", "status")}
                value = {"word": guarded("word", word, visible_word)}
            else:
                body = decode(raw) if action == "save" or querying else {}
                cid = body.get("conversation_id") if action == "save" or querying else conversation_id
                require(cid == ctx.origin.conversation_id, "origin_mismatch")
                platform_ids.parse(cid, "cnv")
                caller = Conversation(installation, environment, profile.principal, profile.actor, cid)
                store = TutorSessions(root, language, owner_id, installation, environment, profile.principal,
                                      permitted, router, model, registry.admission, profile.key_id, guarded, complete_review)
                if querying:
                    value, disclosed = search(store, caller, body)
                elif action == "save":
                    selection = _selection(caller, language, ctx.operation_id, body)
                    require(permitted(caller, "read") and
                            (not selection.review_requested or permitted(caller, "review")), "scope_denied", 403)
                    writing = True
                    result = store.submit(caller, selection, recover_only=recover_only)
                    require(result is not None, "outcome_unconfirmed", 503)
                    value = dict(_result(ctx, result), cleaned=selection.cleaned)
                    if recover_only and (same_live_turn is None or same_live_turn(ctx) is not True):
                        # A restarted host receives a receipt and state only.
                        value["feedback"] = None
                else:
                    require((language, topic) in QUESTIONS, "unknown_topic")
                    value = {"question": store.invite(caller, topic)}
            with registry.admission():
                auth.revalidate(ctx, capability=capability)
                # Even a question can reveal a prior topic after a source grant is withdrawn.
                if any(can_open(profile, r) is not True for r in practice_sources):
                    value = {"question": None}
                if any(not permitted(caller, "read", r) for r in disclosed):
                    value = {"message": UNAVAILABLE}
                auth.revalidate(ctx, capability=capability)
                def disclose():
                    if action == "save":
                        require(len(saved_record) == 1, "record_refused", 403)
                        guarded("read", saved_record[0], lambda: True)
                        if selection.review_requested:
                            guarded("review", saved_record[0], lambda: True)
                    for item in disclosed + practice_sources:
                        guarded("read", item, lambda: True)
                    return reply(value)
                # A query may legitimately return no records. Check the request
                # itself and separately recheck each record we are disclosing.
                if action == "save":
                    return guarded("save", selection, disclose)
                if action == "word":
                    return guarded("word", word, disclose)
                return guarded("read", None, disclose)
        except OperationConflict:
            return reply({"error": "operation_conflict", "state": "not_applied"}, 409)
        except (ValueError, TypeError, KeyError, OSError):
            if writing:
                return reply({"error": "outcome_unconfirmed", "state": "unknown"}, 503)
            return reply({"error": "request_refused", "state": "not_applied"}, 403)

    @bp.post("/exchanges/query")
    def query():
        """Accept signed Find and Open requests only. Neither invokes a tutor or creates an exchange."""
        return dispatch("read", querying=True)

    @bp.post("/exchanges")
    def submit():
        """Accept only an authenticated selection. Never infer a user from request JSON."""
        return dispatch("save")

    @bp.post("/exchanges/recover")
    def recover():
        """Reconcile a matching signed operation without ever allocating a new exchange."""
        return dispatch("save", recover_only=True)

    @bp.get("/practice/<conversation_id>/<topic>")
    def practice(conversation_id, topic):
        """Return only a topic question or silence, after rechecking the credential."""
        return dispatch("read", conversation_id=conversation_id, topic=topic)

    @bp.get("/words/<word>")
    def vocabulary(word):
        """Return one filtered native word, without its private surrounding context."""
        return dispatch("word", word=word)

    return bp
