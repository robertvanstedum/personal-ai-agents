"""Dev-only native review host. The browser supplies intent; this host supplies authority."""
from dataclasses import dataclass
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
import sqlite3
import time
from uuid import UUID, uuid5

from flask import jsonify, render_template, request, session
import requests

from core import native_review_wire as wire, portal_assertion as assertion
from . import csrf
from .native_review_store import Capacity, Store, digest

LOG = logging.getLogger(__name__)
SESSION_KEY = "native_review_session"
CSRF_KEY = "native_review_csrf"
COS = "/app/cos/native-reviews"
DESK = "/app/native-reviews"
ACTIONS = {
    "lead": {"request", "accept", "stop", "repair"},
    "coordinator": {"assign", "offer"},
    "approver": {"approve"},
    "reviewer": {"claim", "return"},
    "verifier": {"verify"},
}
FIELDS = {
    "request": ("brief", 2000), "offer": ("reason", 1000),
    "approve": ("confirmation", 32), "return": ("answer", 4000),
    "verify": ("digest", 64), "accept": ("reason", 1000), "stop": ("reason", 1000),
}
COS_THREAD = re.compile(r"cosc-[0-9a-f]{12,32}")
MC_THREAD = re.compile(r"c-[0-9a-f]{12}")


class Refused(Exception):
    def __init__(self, status=404):
        self.status = status


def canonical_uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        raise Refused(422)
    try:
        parsed = UUID(value)
    except ValueError:
        raise Refused(422) from None
    if str(parsed) != value:
        raise Refused(422)
    return parsed


@dataclass(frozen=True)
class Seat:
    name: str
    username: str
    tier: str
    login: str
    label: str
    client: object


class CoS:
    def __init__(self, environ, origin, owner):
        self.environ, self.origin, self.subject = environ, wire.cos_origin(origin), "owner:" + owner

    def call(self, path, **body):
        key = assertion.load_key(self.environ.get(wire.KEY_ENV))
        if key is None:
            raise Refused(503)
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header = assertion.sign(key, audience=wire.AUDIENCE, env="dev", subject=self.subject,
                                method="POST", target=path, body=raw)
        try:
            reply = requests.post(self.origin + path, data=raw, timeout=4, allow_redirects=False,
                                  headers={wire.HEADER: header, "Content-Type": "application/json"})
            if reply.status_code != 200:
                raise Refused(404 if reply.status_code == 404 and path == wire.ACCESS_PATH else 503)
            value = reply.json()
        except (requests.RequestException, ValueError):
            raise Refused(503) from None
        if not isinstance(value, dict):
            raise Refused(503)
        return value


class Host:
    def __init__(self, environ, cos_origin, *, account):
        # Deliberate single fixture pairing. Neither an assigned seat nor a request chooses a route.
        from native_coordination import Client
        from psycopg2 import Error
        from psycopg2.extensions import parse_dsn
        self.database_error = Error
        with Path(environ["MINIMOI_NATIVE_REVIEW_CONFIG"]).open(encoding="utf-8") as file:
            fixed = json.load(file)
        if set(fixed) != {"route", "mc_owner", "mc_thread", "seats", "ttl", "delay", "session_seconds"}:
            raise ValueError("Invalid review configuration fields")
        self.route = canonical_uuid(fixed["route"])
        self.cos_thread = environ[wire.THREAD_ENV]
        self.cos_owner = environ[wire.OWNER_ENV]
        self.mc_thread, self.mc_owner = fixed["mc_thread"], fixed["mc_owner"]
        if not COS_THREAD.fullmatch(self.cos_thread) or not MC_THREAD.fullmatch(self.mc_thread):
            raise ValueError("Invalid review conversations")
        if not 1 <= len(self.cos_owner) <= 64 or not self.mc_owner:
            raise ValueError("Missing installation owner")
        self.ttl, self.delay, self.session_seconds = (fixed[key] for key in ("ttl", "delay", "session_seconds"))
        if (not all(type(value) is int for value in (self.ttl, self.delay, self.session_seconds))
                or not 0 <= self.delay < self.ttl <= 86400 or not 60 <= self.session_seconds <= 28800):
            raise ValueError("Invalid review window")
        if set(fixed["seats"]) != set(ACTIONS):
            raise ValueError("Expected one identity per review seat")
        seats = []
        for name, value in fixed["seats"].items():
            if set(value) != {"username", "tier", "dsn_env", "label"}:
                raise ValueError("Invalid review seat fields")
            dsn = environ[value["dsn_env"]]
            login = parse_dsn(dsn).get("user")
            tier, username, label = value["tier"], value["username"], value["label"]
            if (not login or tier not in {"owner", "family", "guest"}
                    or (tier == "owner") != (name == "approver")
                    or not isinstance(username, str) or not username.strip()
                    or not isinstance(label, str) or not label.strip() or len(label) > 80
                    or not label.isprintable()):
                raise ValueError("Invalid review seat")
            seats.append(Seat(name, username, tier, login, label, Client(dsn)))
        if (len({seat.username.casefold() for seat in seats}) != 5
                or len({seat.login for seat in seats}) != 5):
            raise ValueError("Review seats must be distinct")
        self.seats = {seat.username: seat for seat in seats}
        self.labels = {seat.login: seat.label for seat in seats}
        self.expected_logins = {seat.name: seat.login for seat in seats}
        self.cohort = digest(json.dumps([self.mc_thread, self.mc_owner, self.cos_owner,
                                       sorted((s.name, s.username, s.tier, s.login) for s in seats)]))
        self.session_scope = str(self.route) + ":" + self.cohort
        self.account = account
        self.store = Store(environ["MINIMOI_NATIVE_REVIEW_HOST_DB"])
        self.cos = CoS(environ, cos_origin, self.cos_owner)

    def identify(self, user):
        if not isinstance(user, dict):
            return None, None
        seat = self.seats.get(user.get("username"))
        if not seat or seat.tier != user.get("tier"):
            return None, None
        if seat.name == "approver" and (
            str(user.get("auth_id") or user["username"]) != self.cos_owner
            or user["username"] != self.mc_owner
        ):
            return None, None
        active = self.account(seat.username, seat.tier)
        if not active or active.get("must_change_password") or active.get("disabled"):
            return None, None
        password = active.get("password_hash")
        return (seat, digest(password)) if isinstance(password, str) and password else (None, None)

    def start_session(self, user):
        seat, generation = self.identify(user)
        if seat:
            nonce = secrets.token_urlsafe(32)
            self.store.start_session(nonce, self.session_scope, seat.username, generation,
                                     int(time.time()) + self.session_seconds)
            session[SESSION_KEY] = nonce

    def logout(self):
        nonce = session.get(SESSION_KEY)
        if isinstance(nonce, str):
            self.store.logout(nonce)

    def authenticated(self, user):
        seat, generation = self.identify(user)
        nonce = session.get(SESSION_KEY)
        if (not seat or not isinstance(nonce, str)
                or not self.store.session_valid(nonce, self.session_scope, seat.username,
                                                generation, int(time.time()))):
            raise Refused(404)
        return seat

    def source(self, surface, thread, seat, mc_config):
        allowed = {"cos": {"lead", "approver"}, "mc": {"coordinator", "approver"}, "desk": {"reviewer", "verifier"}}
        if seat.name not in allowed[surface]:
            raise Refused()
        if surface == "mc":
            from .guild_ui.conversations import ConversationNotFound, ConversationStoreUnavailable, conversations_of
            if thread != self.mc_thread or not mc_config:
                raise Refused()
            try:
                conv = conversations_of(mc_config["services"]).get(thread, self.mc_owner, migrate_legacy=False)
            except ConversationNotFound:
                raise Refused() from None
            except ConversationStoreUnavailable:
                raise Refused(503) from None
            if conv.get("legacy") or conv.get("unfiled") or conv.get("archived") or conv.get("id") != thread:
                raise Refused()
        elif surface == "cos" and thread != self.cos_thread:
            raise Refused()
        if self.cos.call(wire.ACCESS_PATH, conversation=self.cos_thread).get("eligible") is not True:
            raise Refused()

    def case(self, public_id, *, create=False):
        public_id = str(canonical_uuid(public_id))
        fixed = (str(self.route), self.cos_thread, self.cos_owner, self.cohort)
        record = (self.store.open_case(public_id, *fixed) if create else self.store.case(public_id))
        if (record is None or record["revoked"] or
                tuple(record[key] for key in ("route", "origin", "owner", "cohort")) != fixed):
            raise Refused()
        work = uuid5(self.route, "review-work:" + self.cos_thread + ":" + public_id)
        return record, work

    def view(self, seat, record, work):
        from native_coordination.investigation import explain
        value = seat.client.read(work)
        if value is None and seat.name == "reviewer":
            after = None
            for _ in range(8):
                entries = seat.client.inbox(after)
                entry = next((entry for entry in entries if str(entry["id"]) == str(work)), None)
                if entry:
                    if entry["phase"] == "queued":
                        value = {"phase": "queued", "revision": entry["revision"]}
                    break
                if len(entries) < 100:
                    break
                after = entries[-1]["id"]
            else:
                raise Refused(503)
        if value is None:
            return None
        if seat.name in {"lead", "coordinator", "approver"} and (
            value.get("conversation") != self.cos_thread or value.get("route") != str(self.route)
            or any(value.get(name) != login for name, login in self.expected_logins.items())
        ):
            raise Refused()
        phase = value["phase"]
        view = {"id": record["id"], "phase": phase, "revision": value["revision"]}
        if seat.name in {"lead", "coordinator", "approver"}:
            trace = explain(value, self.labels)
            view.update(performer=trace["performer"], decision=trace["decision"],
                        evidence=trace["evidence"], blocked=bool(value.get("blocked")))
            if seat.name == "lead":
                request_event = next((item for item in value["history"] if item["action"] == "request"), None)
                view["request_command"] = request_event.get("command_id") if request_event else None
            if seat.name == "approver" and phase == "offered" and not view["blocked"]:
                view["approval"] = value.get("approval")
            view["brief"] = value.get("brief")
            if seat.name == "lead" and phase == "verified":
                view.update(answer=value["answer"], digest=value["digest"])
            if phase == "accepted":
                view["delivery"] = "kept" if record["delivered"] else "pending"
        elif seat.name == "reviewer" and phase == "claimed":
            view["brief"] = value["brief"]
        elif seat.name == "verifier" and phase == "returned":
            view.update(answer=value["answer"], digest=value["digest"])
        return view

    def list(self, seat):
        result = []
        for row in self.store.cases(str(self.route), self.cos_thread, self.cos_owner, self.cohort):
            record, work = self.case(row["id"])
            view = self.view(seat, record, work)
            if view is not None:
                result.append(view)
            elif seat.name == "lead":
                result.append({"id": record["id"], "phase": "request pending", "revision": 0})
        return result

    def mutate(self, seat, body):
        if not isinstance(body, dict) or not isinstance(body.get("action"), str):
            raise Refused(422)
        action = body["action"]
        if action not in ACTIONS[seat.name]:
            raise Refused()
        field = FIELDS.get(action)
        expected = {"action", "command", "revision"}
        if field:
            expected.add(field[0])
        if action != "request":
            expected.add("case")
        if set(body) != expected or type(body["revision"]) is not int or not 0 <= body["revision"] <= 32:
            raise Refused(422)
        command = canonical_uuid(body["command"])
        public_id = (str(uuid5(self.route, "review-case:" + self.cos_thread + ":" + str(command)))
                     if action == "request" else body["case"])
        payload = {}
        if field:
            value = body[field[0]]
            if not isinstance(value, str) or not value.strip() or len(value) > field[1] or "\0" in value:
                raise Refused(422)
            value.encode("utf-8")
            payload[field[0]] = value
        if action == "request":
            if body["revision"] != 0:
                raise Refused(422)
            payload.update(route=str(self.route), conversation=self.cos_thread,
                           ttl=str(self.ttl), delay=str(self.delay))
        elif action == "offer":
            payload["route"] = str(self.route)
        record, work = self.case(public_id, create=(action == "request"))
        if action == "verify":
            supplied = payload["digest"]
            prior = self.store.verification(str(command))
            intent = (public_id, body["revision"], supplied)
            if prior is None:
                value = seat.client.read(work)
                if not value or value["revision"] != body["revision"] or not re.fullmatch(r"[0-9a-f]{64}", supplied):
                    raise Refused(409)
                computed = digest(value["answer"])
                if not (hmac.compare_digest(computed, supplied) and hmac.compare_digest(computed, value["digest"])
                        and self.store.record_verification(str(command), *intent)):
                    raise Refused(409)
            elif prior != intent:
                raise Refused(409)
        revision = body["revision"]
        if action == "repair":
            return self.return_result(seat, record, work, revision)
        try:
            receipt = seat.client.apply(work, command, revision, action, **payload)
        except self.database_error as error:
            raise Refused(409 if error.pgcode == "P0001" else 503) from None
        result = {"id": public_id, "phase": receipt["phase"], "revision": receipt["revision"],
                  "replay": receipt["replay"]}
        if action == "accept":
            try:
                result.update(self.return_result(seat, record, work, receipt["revision"]))
            except (Refused, self.database_error, OSError, sqlite3.Error):
                result["delivery"] = "pending"
        return result

    def return_result(self, seat, record, work, revision):
        record, work = self.case(record["id"])
        if self.cos.call(wire.ACCESS_PATH, conversation=self.cos_thread).get("eligible") is not True:
            raise Refused()
        value = seat.client.read(work)
        if (value is None or value["phase"] != "accepted" or value["revision"] != revision
                or value.get("conversation") != self.cos_thread or value.get("route") != str(self.route)
                or value.get("blocked")
                or any(value.get(name) != login for name, login in self.expected_logins.items())):
            raise Refused(409)
        event = next((item for item in value["history"] if item["revision"] == revision and item["action"] == "accept"), None)
        answer = value.get("answer")
        performer = next((item["actor"] for item in value["history"] if item["action"] == "return"), None)
        if (not event or performer != self.expected_logins["reviewer"]
                or not isinstance(answer, str) or digest(answer) != value.get("digest")):
            raise Refused(503)
        note_id = "consult:native-review-" + UUID(record["id"]).hex
        note = {"schema": "minimoi.cos.stream_note/1", "note_id": note_id, "kind": "consult",
                "conversation_id": self.cos_thread, "created_at": event["at"],
                "text": f"Verified review from {self.labels[performer]}.\n\n{answer}"}
        if not record["delivered"]:
            returned = self.cos.call(wire.RETURN_PATH, conversation=self.cos_thread, note=note,
                                     digest=value["digest"], answer=answer)
            if returned.get("note_id") != note_id or not self.store.mark_delivered(record["id"]):
                raise Refused(503)
        return {"id": record["id"], "phase": "accepted", "revision": revision, "delivery": "kept"}


def configured_account(auth, username, tier):
    """Re-read the real password account on every request."""
    for entry in auth.load_users():
        if entry.get("username") == username and entry.get("tier") == tier:
            if tier != "guest" or auth.is_guest_active(username):
                return entry
    if tier == "guest" and auth.is_guest_active(username):
        return next((entry for entry in auth.load_guests()
                     if entry.get("username") == username and entry.get("tier") == tier), None)
    return None


def on_password_login(app, user):
    session.pop(SESSION_KEY, None)
    host = app.extensions.get("native_review")
    if host:
        _session_update(host.start_session, user)


def on_logout(app):
    host = app.extensions.get("native_review")
    if not host:
        return SESSION_KEY not in session
    return _session_update(host.logout)


def _session_update(update, *args):
    try:
        update(*args)
    except (OSError, sqlite3.Error):
        LOG.error("Native review session store unavailable")
        return False
    return True


def install(app, environ, *, current_user, auth, cos_origin, base_url, cos_csrf_key,
            mc_prefix, mc_mount):
    from .guild_mounts import is_staging_origin
    if not wire.enabled(environ) or not is_staging_origin(base_url, environ):
        return
    from .guild_ui.security import CSRF_SESSION_KEY as guild_csrf_key, check_write

    try:
        if len(environ.get("PORTAL_SECRET_KEY") or "") < 32:
            raise ValueError("A strong portal session signing key is required")
        host = Host(environ, cos_origin, account=lambda name, tier: configured_account(auth, name, tier))
    except (ImportError, OSError, sqlite3.Error, KeyError, TypeError, ValueError, Refused) as error:
        LOG.error("Native review configuration unavailable (%s)", type(error).__name__)
        host = None
    app.extensions["native_review"] = host

    def serve(surface, thread=None):
        try:
            if not host:
                raise Refused(503)
            seat = host.authenticated(current_user())
            mc_config = app.extensions.get(mc_mount)
            csrf_key = {"cos": cos_csrf_key, "mc": guild_csrf_key, "desk": CSRF_KEY}[surface]
            if request.method == "POST":
                if not request.content_length or request.content_length > wire.MAX_BODY:
                    raise Refused(422)
                if surface == "mc":
                    denied = check_write(base_url)
                    if denied is not None:
                        return app.make_response(denied)
                elif (csrf.refusal(csrf_key, base_url)
                      or request.headers.get("X-Record-Mode") != "on_record"):
                    raise Refused(403)
            host.source(surface, thread, seat, mc_config)
            if surface == "mc" and seat.name == "approver":
                if request.method != "GET" or request.accept_mimetypes.best == "application/json":
                    raise Refused()
                return render_template("native_review.html", coordinator_sign_in=True)
            if request.method == "POST":
                return jsonify(host.mutate(seat, request.get_json(silent=True)))
            rows = host.list(seat)
            if request.accept_mimetypes.best == "application/json":
                return jsonify(cases=rows)
            return render_template("native_review.html", cases=rows, seat=seat.name,
                                   token=csrf.token(csrf_key), surface=surface,
                                   session_partition=digest(session[SESSION_KEY]), thread=thread,
                                   action_url=request.path)
        except Capacity:
            return app.make_response((jsonify(error="The Dev fixture review limit has been reached."), 409))
        except Refused as refused:
            words = {
                403: "This request could not be verified.",
                404: "Review unavailable.",
                409: "The action was refused. Refresh the review before trying again.",
                422: "Check the review action and its inputs.",
                503: "The review service could not confirm the outcome. Retry the same action.",
            }
            return app.make_response((jsonify(error=words[refused.status]), refused.status))
        except (OSError, sqlite3.Error, host.database_error, ValueError, PermissionError) as error:
            LOG.error("Native review unavailable (%s)", type(error).__name__)
            return app.make_response((jsonify(error="The review service could not confirm the outcome."), 503))

    def response(surface, thread=None):
        result = app.make_response(serve(surface, thread))
        result.headers["Cache-Control"] = "no-store, private"
        return result

    for surface, path in (("cos", COS + "/<thread>"), ("mc", mc_prefix + "/native-reviews/<thread>"),
                          ("desk", DESK)):
        # Do not reuse the owner-only route for the separately enrolled participant logins.
        app.add_url_rule(path, "native_review_" + surface, response,
                         defaults={"surface": surface}, methods=["GET", "POST"])


def mc_page_link(app, conversation, mount):
    """Only the paired canonical MC card advertises its scoped review entry."""
    host = app.extensions.get("native_review")
    if not host or not isinstance(conversation, dict) or conversation.get("id") != host.mc_thread:
        return None
    if conversation.get("legacy") or conversation.get("unfiled") or conversation.get("archived"):
        return None
    return f"{mount}/native-reviews/{host.mc_thread}"
