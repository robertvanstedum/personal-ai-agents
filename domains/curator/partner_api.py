"""INIT-2026-0036 START_1_5_RETURNS v0.3. Isolated Curator API for one owner and one receiver."""
from dataclasses import asdict

from flask import Blueprint, Response, request
from core import names, platform_ids
from core.domain_api.admission import caller_from_verified
from core.domain_api.auth import Authenticator
from core.domain_api.contract import DomainError, MAX_RESPONSE, RouteRule, RouteTable, decode, packed, require
from core.domain_api.flask_adapter import verify_request
from core.domain_api.protocol import response_signature
from core.domain_operations.partner_curator import FIND, SAVE
from core.domain_operations.return_context import Conversation


def _answer(result):
    if result is None:
        return {"message": "Not found, or not available to you."}
    evidence = result.evidence
    return dict(url=evidence.source.url, occasions=[
        dict(partner=item.origin.partner, conversation_id=item.save.conversation_id,
             turn_id=item.save.turn_id, reason=item.save.reason, saved_at=item.saved_at,
             reference=asdict(item.reference)) for item in result.occasions],
        comments=[dict(text=c.text, author=c.author, at=c.at) for c in evidence.comments],
        findings=[dict(at=f.at, evidence=f.evidence) for f in evidence.findings])


def curator_blueprint(*, library, owner_id, registry, admission, live_turn, monotonic=None):
    """Opt-in dev/staging single-process trial. All callbacks must use local authorized facts.

    Only the configured owner library is reachable. No browser session, content
    fetch, agent preference update or research operation is exposed here.
    """
    installation, environment, principal = library.scope
    require(environment in ("dev", "staging") and type(owner_id) is int and owner_id > 0,
            "invalid_trial")
    routes = RouteTable({path: RouteRule(kind, {"2"}, {"POST"}, conversation=True)
                         for path, kind in ((SAVE, "change"), (FIND, "question"))})
    auth = Authenticator(registry.lookup, domain="curator", environment=environment,
                         installation=installation, versions={"2"}, routes=routes,
                         startup_quarantine=33, monotonic=monotonic)
    bp = Blueprint("partner_curator", __name__)

    def dispatch(saving):
        capability = "curator.library.save" if saving else "curator.library.read"
        try:
            ctx, raw = verify_request(auth, request, capability=capability)
        except DomainError as exc:
            return Response(status=exc.status)
        profile = ctx.profile
        def reply(data, status=200):
            blob = packed(data)
            require(len(blob) <= MAX_RESPONSE, "reply_too_large")
            signature = response_signature(profile, nonce=ctx.nonce, status=status, raw=blob, version="2")
            return Response(blob, status=status, mimetype="application/json",
                            headers={"Cache-Control": "no-store", "X-MiniMoi-Receipt": signature})

        started = False
        try:
            require(profile.actor in ("cos", "mc") and profile.numeric_user_id == owner_id
                    and profile.principal == principal == names.principal(), "scope_denied")
            origin = ctx.origin
            platform_ids.parse(origin.conversation_id, "cnv")
            platform_ids.parse(origin.turn_id, "trn")
            body = decode(raw)
            keys = {"url", "reason"} if saving else {"query"}
            require(set(body) == keys | {"conversation_id"} and body["conversation_id"] == origin.conversation_id
                    and all(type(body[k]) is str and body[k].strip() for k in keys)
                    and not origin.selected_message_ids and origin.work_thread_id is None, "invalid_choice")
            reader = Conversation(installation, environment, principal, profile.actor, origin.conversation_id)
            def authorized():
                auth.revalidate(ctx, capability=capability)
                return live_turn(ctx) is True
            def run():
                nonlocal started
                if saving:
                    started = True
                    item, replay = library.save_with_receipt(reader, operation_id=ctx.operation_id,
                        turn_id=origin.turn_id, url=body["url"], reason=body["reason"])
                    ref = item.reference
                    receipt = dict(schema="minimoi.domain-operation/1", state="verified",
                                   operation_id=ctx.operation_id, request_digest=ctx.request_digest,
                                   domain="curator", actor=profile.actor, capability="library.save",
                                   target_revision=1, replayed=replay, result="saved",
                                   target_ref="curator:sav:" + ref.platform_id, recorded_at=item.saved_at,
                                   content_state="source_not_fetched", undo={"available": False})
                    result = dict(receipt=receipt, reference=asdict(ref))
                else:
                    try:
                        result = _answer(library.get(reader, body["query"]))
                    except ValueError as exc:
                        if str(exc) != "Which source did you mean?":
                            raise
                        result = {"message": "Which source did you mean?"}
                require(authorized(), "turn_unavailable")
                return reply(result)
            with registry.admission():
                return admission.apply(profile.key_id, capability, run,
                    expected=caller_from_verified(ctx, kind="agent"), live_turn=authorized,
                    record_ok=lambda: library.allowed(reader, "save" if saving else "read"))
        except Exception:
            # Once the atomic writer was entered, the latest outcome may need recovery.
            if started:
                return reply({"error": "save_unconfirmed", "state": "unknown"}, 503)
            return reply({"error": "unavailable", "state": "not_applied"}, 403)

    bp.add_url_rule(SAVE, "save", lambda: dispatch(True), methods=["POST"])
    bp.add_url_rule(FIND, "find", lambda: dispatch(False), methods=["POST"])
    return bp
