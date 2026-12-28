"""Signed CoS and MC exchanges for INIT-2026-0036 Language, domain API v2 (door H).

An opt-in non-production blueprint. No running app registers it. Bind a separate
key registry, tutor root and numeric-owner mapping for each domain.
"""
from dataclasses import asdict, replace
from concurrent.futures import Future, wait
import threading
import time
import hashlib
import re

from flask import Blueprint, Response, copy_current_request_context, request

from core import names, platform_ids
from core.domain_api.admission import caller_from_verified
from core.domain_api.receiver import SignedReceiver
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS, DomainError, RequestOrigin, decode, packed, require
from core.domain_api.flask_adapter import verify_request
from core.domain_api.protocol import VERSION_2, response_signature
from .return_context import WORD_FIELDS, Conversation, without_empty_word
from .tutor_history import OperationConflict, Record
from .tutor_returns import QUESTIONS, Review, Turn
from .tutor_search import candidates as matching_records, search, clean_feedback, UNAVAILABLE, NARROW
from .tutor_permissions import SourceAnswers, StopNotes
from .tutor_sessions import MissingSave, Selection, TutorSessions
from .tutor_words import WordListUnavailable, answer, valid_text


def _base(language):
    require(language in ("german", "portuguese"), "invalid_tutor")
    return "/internal/domain-api/v1/" + language + "/tutor"


def _selection(caller, language, op, body):
    required = {"conversation_id", "requesting_turn", "turns", "review_requested"}
    require(required <= body.keys() <= required | {"topic", "target", "reason", "work_id", "cleaned", *WORD_FIELDS},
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
                     body.get("work_id"), body["review_requested"], body.get("cleaned", False),
                     **{key: body.get(key) for key in WORD_FIELDS})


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
        body = without_empty_word(asdict(selection))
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

    def word_by_text(self, origin, text):
        """Ask only about the selected word. The caller must verify the owner's span first."""
        require(valid_text(text), "invalid_word")
        return self.client.ask(self.base + "/words/by-text/query",
                               {"conversation_id": origin.conversation_id, "text": text},
                               origin=origin, capability=self.language + ".tutor.word")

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
    answer = dict(receipt=receipt, reference=asdict(ref), session_id=result.session_id,
                  review=review, feedback=clean_feedback(feedback))
    if result.word is not None:
        answer["word"] = dict(text=result.word, outcome=result.word_outcome)
    return answer


def tutor_blueprint(*, language, installation, owner_id, registry, root, router, model, read_word, can_open=None, vocabulary_rows=None,
                    environment, receiver, admission, live_turn, request_ok, selection_ok, word_ok, record_ok, same_live_turn=None,
                    ask_sources=None, review_wait=19.0, confirmed_restart=None, withdrawn=None, word_list=None):
    """Build one environment's isolated handlers. Actor, principal and user come solely from verified profiles.

    Lock order for a write is registry, native history, current rights. The native
    append assumes its caller holds the history lock. Admission callbacks must
    read bounded local facts only and must never acquire the history lock.
    A slow review may expire. Recover the original save without reissuing it.
    The receiver rejects unknown seats before signing. Do not retry automatically.
    Unconfirmed effects are reported as unknown. No browser identity fallback.
    """
    names.require_installation(installation)
    require(environment in SIGNED_REQUEST_ENVIRONMENTS, "invalid_tutor_environment")
    require(type(owner_id) is int and owner_id > 0, "invalid_owner")
    bp = Blueprint(language + "_tutor", __name__, url_prefix=_base(language))
    require(isinstance(receiver, SignedReceiver) and
            (receiver.auth.domain, receiver.auth.installation, receiver.auth.environment, receiver.auth.lookup)
            == (language, installation, environment, registry.lookup), "receiver_mismatch")
    auth = receiver
    stops = StopNotes(admission.store.directory)
    require(0 < review_wait <= 19, "invalid_review_wait")
    workers = threading.BoundedSemaphore(4)

    def dispatch(action, *, conversation_id=None, topic=None, word=None, recover_only=False, querying=False, by_text=False):
        deadline = time.monotonic() + review_wait
        capability = language + ".tutor." + action
        if action == "stop":
            # Select a candidate capability only. Signature and rights checks follow.
            candidate = registry.lookup(request.headers.get("X-MiniMoi-Key", ""))
            if candidate is None:
                return Response(status=401)
            save = language + ".tutor.save"
            capability = save if save in candidate.capabilities else language + ".tutor.read"
        try:
            ctx, raw = verify_request(auth, request, capability=capability)
        except DomainError as error:
            return Response(status=error.status)
        profile = ctx.profile

        expected = caller_from_verified(ctx, kind="agent")
        answers = SourceAnswers(ask_sources, profile.actor) if ask_sources is not None and action == "read" else None

        # Only a trusted host fact about this operation may authorize post-restart
        # receipt recovery. No transport argument can switch off live admission.
        def restarted():
            return recover_only and confirmed_restart is not None and confirmed_restart(ctx) is True

        def live():
            return stops.live(ctx) and (live_turn(ctx) is True or restarted())

        def accessible(record):
            if withdrawn is not None and record.exchange_id in withdrawn:
                return False
            if answers is not None:
                return answers.permits(record)
            return can_open is not None and can_open(profile, record) is True

        def guarded(permission, item, change):
            """Check current rights and identity at the effect. Provider work stays outside."""
            def available():
                if request_ok(ctx) is not True:
                    return False
                if item is None:
                    return True
                if isinstance(item, Record):
                    return (withdrawn is None or item.exchange_id not in withdrawn) and record_ok(ctx, item)
                if isinstance(item, Selection):
                    return selection_ok(ctx, item)
                if permission == "word" and isinstance(item, str):
                    return word_ok(ctx, item)
                return False
            def run():
                auth.revalidate(ctx, capability=capability)
                return change()
            # A background completion and an Open can overlap. Never ask the
            # registry for a key while another thread owns it and waits for rights.
            with registry.admission():
                return admission.apply(profile.key_id, language + ".tutor." + permission, run,
                                       expected=expected, live_turn=live, record_ok=available)

        def wait_review(record, review_once):
            # Only the winning insert reaches here. Never queue another attempt.
            def unavailable():
                # The insert stands even when the worker pool cannot accept it.
                store.end_review(record, lambda finish: guarded("review", record, lambda: finish(None)))
                return "review unavailable"
            if not workers.acquire(blocking=False):
                return unavailable()
            result = Future()
            # The host may use the verified request's bound identity. The
            # request body has already been consumed and is never reread.
            @copy_current_request_context
            def run_review():
                try:
                    return review_once()
                except DomainError as exc:
                    # Record a terminal denial only when it is authoritative.
                    # An expired request or unavailable lock proves no denial.
                    if exc.code in ("right_withdrawn", "record_refused"):
                        def mark(finish):
                            with admission._lock:
                                receiver.lock.require_signed()
                                finish("refused" if live() else "stopped")
                        store.end_review(record, mark)
                    raise
            def run():
                try:
                    try:
                        answer = run_review()
                    finally:
                        with admission._lock:
                            stops.finish(ctx)
                except Exception as exc:
                    result.set_exception(exc)
                else:
                    result.set_result(answer)
                finally:
                    workers.release()
            try:
                guarded("review", record, lambda: stops.start(ctx))
            except Exception:
                workers.release()
                raise
            try:
                threading.Thread(target=run, name="tutor-review", daemon=True).start()
            except RuntimeError:
                with admission._lock:
                    stops.finish(ctx)
                workers.release()
                return unavailable()
            done, _ = wait([result], timeout=max(0, deadline - time.monotonic()))
            return result.result() if done else "review pending"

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
                                live_turn=live, record_ok=current)
                return attach()
            return admission.apply(key, language + ".tutor.review", finish, expected=principal,
                                   live_turn=live, record_ok=current)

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
                if answers is not None and not answers.permits(item):
                    return False
                def visible():
                    return (isinstance(item, Record) and accessible(item) and record_ok(ctx, item) is True)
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
        narrow = False
        disclosed = []
        practice_sources = []
        saved_record = []
        inserted = []
        try:
            require(profile.actor in ("cos", "mc") and profile.numeric_user_id == owner_id
                    and profile.principal == names.principal(), "scope_denied", 403)
            if action == "stop":
                require(decode(raw) == {"conversation_id": ctx.origin.conversation_id,
                                        "requesting_turn": ctx.origin.turn_id}, "origin_mismatch")
                def stop():
                    auth.revalidate(ctx, capability=capability)
                    stops.stop(ctx)
                    return reply({"stopped": True})
                with registry.admission():
                    with admission._lock:
                        rights = admission.store.load(profile.key_id)
                        choice = next((language + ".tutor." + k for k in ("save", "read")
                                       if language + ".tutor." + k in rights.rights & profile.capabilities), None)
                        require(choice is not None, "scope_denied", 403)
                        return admission.apply(profile.key_id, choice, stop, expected=expected,
                                               live_turn=True, record_ok=True)
            if by_text:
                body = decode(raw)
                require(type(body) is dict and set(body) == {"conversation_id", "text"}
                        and valid_text(body["text"]) and body["conversation_id"] == ctx.origin.conversation_id,
                        "invalid_word")
                platform_ids.parse(body["conversation_id"], "cnv")
                platform_ids.parse(ctx.origin.turn_id, "trn")
                text = body["text"]
                try:
                    with registry.admission():
                        guarded("word", text, lambda: True)
                    # Never hold the rights lock over database I/O. Stop and withdrawal
                    # must be able to win before disclosure even after a slow read.
                    try:
                        result = answer(language, text, vocabulary_rows(owner_id))
                    except Exception:
                        # The database driver and file reader may include private
                        # data in errors. Never send or log their exception text.
                        return reply({"error": "vocabulary_unavailable", "state": "not_applied"}, 503)
                    with registry.admission():
                        return guarded("word", text, lambda: reply(result))
                except DomainError:
                    return reply({"matches": [], "more": False})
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
                                      permitted, router, model, registry.admission, profile.key_id, guarded, complete_review,
                                      lambda record, receipt: inserted.append((record, receipt)), wait_review, word_list)
                if answers is not None:
                    guarded("read", None, lambda: True)
                    candidates = store.source_candidates()
                    if querying:
                        candidates = matching_records(candidates, body)
                        if candidates is None:
                            # Keep both availability probes, without sending any matching IDs.
                            narrow = True
                            candidates = []
                    answers.refresh(candidates)
                if narrow:
                    value = {"message": NARROW}
                elif querying:
                    value, disclosed = search(store, caller, body)
                elif action == "save":
                    selection = _selection(caller, language, ctx.operation_id, body)
                    require(permitted(caller, "read") and
                            (not selection.review_requested or permitted(caller, "review")), "scope_denied", 403)
                    if selection.word is not None:
                        # The answer tells whether the word was there, which is the word right's to tell.
                        require(word_list is not None and permitted(caller, "word"), "scope_denied", 403)
                    writing = True
                    try:
                        result = store.submit(caller, selection, recover_only=recover_only)
                    except MissingSave:
                        # A same-turn retry can race the first request. Only the
                        # host can confirm that no original dispatch is still live.
                        require(restarted(), "outcome_unconfirmed", 503)
                        with registry.admission():
                            return guarded("save", selection, lambda: reply(
                                {"error": "not_saved", "state": "not_applied"}, 409))
                    except DomainError as error:
                        # Expiry cannot authorize a new effect or a late disclosure.
                        # Confirm only this call's own completed insert, under current rights.
                        if (not inserted or error.code not in ("scope_denied", "right_expired")
                                or receiver.auth.clock() <= ctx.expires_at):
                            raise
                        record, pending = inserted[0]
                        with registry.admission():
                            return complete_review(record, lambda: reply(
                                dict(_result(ctx, pending), cleaned=selection.cleaned)))
                    require(result is not None, "outcome_unconfirmed", 503)
                    value = dict(_result(ctx, result), cleaned=selection.cleaned)

                else:
                    require((language, topic) in QUESTIONS, "unknown_topic")
                    value = {"question": store.invite(caller, topic)}
            if answers is not None and answers.clock() >= answers.until:
                answers.refresh(candidates)
                practice_sources.clear()
                if querying and not narrow:
                    value, disclosed = search(store, caller, body)
                elif not querying:
                    value = {"question": store.invite(caller, topic)}
            with registry.admission():
                auth.revalidate(ctx, capability=capability)
                # Even a question can reveal a prior topic after a source grant is withdrawn.
                if any(not accessible(r) for r in practice_sources):
                    value = {"question": None}
                if any(not accessible(r) or not permitted(caller, "read", r) for r in disclosed):
                    value = {"message": UNAVAILABLE}
                    disclosed = []
                auth.revalidate(ctx, capability=capability)
                def disclose():
                    if action == "save":
                        if recover_only and (restarted() or live_turn(ctx) is not True or
                                             same_live_turn is None or same_live_turn(ctx) is not True):
                            value["feedback"] = None
                        require(len(saved_record) == 1, "record_refused", 403)
                        guarded("read", saved_record[0], lambda: True)
                        if selection.review_requested:
                            guarded("review", saved_record[0], lambda: True)
                    for item in disclosed + practice_sources:
                        if answers is not None and not answers.permits(item):
                            return reply({"message": UNAVAILABLE} if querying else {"question": None})
                        guarded("read", item, lambda: True)
                    return reply(answers.notice(value) if querying and answers is not None else value)
                # A query may legitimately return no records. Check the request
                # itself and separately recheck each record we are disclosing.
                if action == "save":
                    return guarded("save", selection, disclose)
                if action == "word":
                    return guarded("word", word, disclose)
                return guarded("read", None, disclose)
        except WordListUnavailable:
            return reply({"error": "word_list_unavailable", "state": "not_applied"}, 503)
        except OperationConflict:
            return reply({"error": "operation_conflict", "state": "not_applied"}, 409)
        except (ValueError, TypeError, KeyError, OSError):
            # A signed Stop ends delivery but cannot undo this request's insert.
            # Only its owner gets a receipt. Denials unrelated to Stop stay closed.
            if inserted and writing:
                try:
                    with registry.admission(), admission._lock:
                        if not stops.live(ctx):
                            auth.revalidate(ctx, capability=capability)
                            record, pending = inserted[0]
                            def receipt():
                                return reply(dict(_result(ctx, replace(pending, review="stopped")),
                                                  cleaned=selection.cleaned))
                            return admission.apply(profile.key_id, capability, receipt, expected=expected,
                                                   record_ok=lambda: selection_ok(ctx, selection),
                                                   live_turn=lambda: not stops.live(ctx))
                except (ValueError, TypeError, KeyError, OSError):
                    pass
            if writing:
                return reply({"error": "outcome_unconfirmed", "state": "unknown"}, 503)
            return reply({"error": "request_refused", "state": "not_applied"}, 403)

    @bp.post("/stops")
    def stop_turn():
        return dispatch("stop")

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

    @bp.post("/words/by-text/query")
    def word_by_text():
        """Ask a signed question with no vocabulary mutation or text in the route."""
        return dispatch("word", by_text=True)

    @bp.get("/words/<word>")
    def vocabulary(word):
        """Return one filtered native word, without its private surrounding context."""
        return dispatch("word", word=word)

    return bp
