"""A partner's host answers a tutor: may this seat still read these exchanges?

Serves CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION v0.1 section 2. Requests,
answers and logs hold ids only, never words. Answering is a read: it takes no
turn lock and writes nothing, so a tutor can ask while its own caller waits.
"""
from dataclasses import replace
import time

from flask import Blueprint, Response, request

from core import names, platform_ids
from core.domain_api.auth import source_authenticator
from core.domain_api.client import SOURCE_S
from core.domain_api.contract import DomainError, decode, packed, require
from core.domain_api.flask_adapter import verify_request
from core.domain_api.protocol import VERSION_2, response_signature
from core.domain_api.provision import source_key_id, source_right
from core.domain_api.receiver import PARTNER_ACTORS, TUTOR_DOMAINS
from core.partner_identities import read_conversation

MAX_EXCHANGES = 100
MAX_TURNS = 100
_FIELDS = {"conversation_id", "requesting_turn", "turns"}


def _well_formed(item):
    try:
        if type(item) is not dict or set(item) != _FIELDS:
            return False
        turns = item["turns"]
        if type(turns) is not list or not 1 <= len(turns) <= MAX_TURNS or len(set(turns)) != len(turns):
            return False
        platform_ids.parse(item["conversation_id"], "cnv")
        for turn in (item["requesting_turn"], *turns):
            platform_ids.parse(turn, "trn")
        return True
    except (ValueError, TypeError):
        return False


def answer(source, reader, exchanges, *, clock=time.monotonic):
    """One boolean for each exchange, in order. A malformed or unknown one is False, with no reason.

    Raises after the time the asker waits. Nobody would read a later answer.
    """
    until, kept = clock() + SOURCE_S, {}
    source = replace(source, reader=source.reader.once()) if hasattr(source.reader, "once") else source

    def find(folder, conversation):
        if conversation not in kept:
            kept[conversation] = read_conversation(folder, conversation)
        return kept[conversation]

    allowed = []
    for item in exchanges:
        require(clock() < until, "too_slow", 503)
        allowed.append(_well_formed(item) and source.may_read(
            reader, item["conversation_id"], item["requesting_turn"], item["turns"], find=find))
    return allowed


def source_blueprint(source, registry, *, owner_id):
    """The route for this host, one path for each tutor. ``registry`` holds only the tutors' keys for this seat.

    The answer covers this host's own partner only. A key for the other host,
    a partner's key and anything that came through the public web server are refused.
    """
    require(source.seat in PARTNER_ACTORS and type(owner_id) is int and owner_id > 0, "installation_scope_invalid")
    doors = {domain: source_authenticator(registry.lookup, domain=domain, environment=source.environment,
                                          installation=source.installation) for domain in TUTOR_DOMAINS}
    bp = Blueprint("partner_sources", __name__)

    @bp.post("/internal/domain-api/v1/<tutor>/sources")
    def sources(tutor):
        door = doors.get(tutor)
        # The public web server adds these to everything it passes on. This route is for the private network.
        if door is None or request.headers.get("X-Forwarded-For") or request.headers.get("X-Real-IP"):
            return Response(status=404)
        try:
            ctx, raw = verify_request(door, request, capability=source_right(tutor))
        except DomainError as error:
            return Response(status=error.status)
        profile = ctx.profile

        def reply(value, status=200):
            blob = packed(value)
            return Response(blob, status=status, mimetype="application/json", headers={
                "Cache-Control": "no-store",
                "X-MiniMoi-Receipt": response_signature(profile, nonce=ctx.nonce, status=status, raw=blob,
                                                        version=VERSION_2)})
        try:
            require((profile.actor, profile.principal, profile.numeric_user_id, profile.key_id)
                    == (tutor, names.principal(), owner_id, source_key_id(tutor, source.seat, source.environment)),
                    "scope_denied", 403)
            body = decode(raw)
            require(set(body) == {"reader", "exchanges"} and body["reader"] in ("cos", "mc")
                    and type(body["exchanges"]) is list and 1 <= len(body["exchanges"]) <= MAX_EXCHANGES,
                    "question_invalid")
            allowed = answer(source, body["reader"], body["exchanges"])
            # A key withdrawn while the rows were read gets no answer.
            door.revalidate(ctx, capability=source_right(tutor))
            return reply({"allowed": allowed})
        except DomainError as error:
            return reply({"error": error.code, "state": "not_applied"}, error.status)

    return bp
