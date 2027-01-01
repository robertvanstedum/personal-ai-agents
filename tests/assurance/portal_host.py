"""Disposable MiniMoi portal host for the isolated SA-001 application proof.

Loads the real portal application, its request handlers, persistence and
sync route on temporary stores. A scripted relay stands in for Master
Craftsman. No network, secrets, Chrome, staging or production.
"""

import importlib.util
import itertools
import json
import os
import sys
import uuid
from pathlib import Path

from services.assurance.errors import IsolationError, RejectedInput

_REPO = Path(__file__).resolve().parents[2]
_SHOP = _REPO / "tests" / "guild" / "shop_floor"
_COUNTER = itertools.count()
_API = "/guild-next/api/v1"
_OWNER = {"username": "robert", "tier": "owner", "display_name": "Robert", "auth_id": 1}
_FAKE_RELAY_TOKEN = "relay-caller-token-" + "9" * 24
_QUEUE_ITEMS = [
    {
        "id": 7,
        "spec_title": "Queue lock hardening",
        "status": "spec_ready",
        "summary": "lock first",
        "last_transition_at": "2026-09-20T10:00:00+00:00",
    }
]


def _ensure_shop_path():
    shop = str(_SHOP)
    if shop not in sys.path:
        sys.path.insert(0, shop)
    repo = str(_REPO)
    if repo not in sys.path:
        sys.path.insert(0, repo)


def portal_available():
    try:
        import flask  # noqa: F401
        import pytest  # noqa: F401
    except ImportError:
        return False
    return (_REPO / "minimoi_portal" / "app.py").is_file() and _SHOP.is_dir()


class _Resp:
    def __init__(self, status, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


class _StreamResp:
    def __init__(self, lines):
        self.lines = list(lines)
        self.status_code = 200
        self.text = ""
        self.headers = {"Content-Type": "application/x-ndjson; charset=utf-8"}
        self.closed = False

    def iter_content(self, chunk_size=None):
        for item in self.lines:
            if isinstance(item, bytes):
                yield item
            else:
                yield str(item).encode("utf-8")

    def close(self):
        self.closed = True


class ScriptedRelay:
    """In-process stand-in for the MC relay. Records URLs, never leaves the host."""

    def __init__(self, script):
        self.script = list(script)
        self.posts = []

    def get(self, url, **kw):
        return _Resp(200, '{"ready":true}')

    def post(self, url, data=None, headers=None, stream=False, **kw):
        self.posts.append({"url": url, "stream": bool(stream)})
        if not stream:
            return _Resp(200, json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}))
        return _StreamResp(self.script)


def _nd(obj):
    return json.dumps(obj) + "\n"


def ask_script(to="codex"):
    return [
        _nd({"t": "delta", "text": "ASK %s: Second opinion\n" % to}),
        _nd({"t": "finish", "reason": "stop"}),
        _nd({"t": "usage", "prompt_tokens": 5, "completion_tokens": 3}),
    ]


def _write_headers(token):
    return {"X-CSRF-Token": token, "X-Record-Mode": "on_record"}


class IsolatedPortal:
    """One disposable portal process-state bound to a temporary root."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.module = None
        self.services = None
        self.asks = None
        self.floor_db = None
        self.runtime = None
        self._saved_env = {}
        self._saved_secret = None
        self._saved_container = None
        self._saved_queue = None
        self._saved_base = None

    def start(self):
        if not portal_available():
            raise IsolationError(
                "isolation_unproven",
                "the isolated portal host needs Flask and the portal modules",
            )
        _ensure_shop_path()
        self.root.mkdir(parents=True, exist_ok=True)
        self._save_and_isolate_env()
        try:
            self._load()
        except Exception:
            self.close()
            raise
        return self

    def _save_and_isolate_env(self):
        keys = (
            "DATABASE_URL",
            "GUILD_RECORDS_DB",
            "SENTRY_DSN",
            "MINIMOI_GUILD_ALLOWED_HOSTS",
            "MINIMOI_GUILD_NEXT",
            "MINIMOI_GUILD_PROTO",
            "MINIMOI_GUILD_AGENT_REQUESTS",
            "MINIMOI_USAGE_DIR",
            "MINIMOI_GUILD_RESERVE_PAGES",
            "MINIMOI_ENV",
        )
        for key in keys:
            if key in os.environ:
                self._saved_env[key] = os.environ[key]
        for name in ("DATABASE_URL", "GUILD_RECORDS_DB", "SENTRY_DSN", "MINIMOI_GUILD_ALLOWED_HOSTS"):
            os.environ.pop(name, None)
        os.environ.pop("MINIMOI_ENV", None)
        os.environ["MINIMOI_GUILD_NEXT"] = "1"
        os.environ["MINIMOI_GUILD_AGENT_REQUESTS"] = "1"
        os.environ["MINIMOI_GUILD_RESERVE_PAGES"] = "1"
        usage = self.root / "usage"
        usage.mkdir(parents=True, exist_ok=True)
        os.environ["MINIMOI_USAGE_DIR"] = str(usage)

        import core.get_secret as secrets_module
        from domains.guild import queue_store as qs
        import minimoi_portal.config as portal_config

        self._saved_secret = secrets_module.get_secret
        self._saved_container = qs._running_in_container
        self._saved_queue = portal_config.GUILD_QUEUE_PATH
        self._saved_base = portal_config.BASE_URL

        def _no_secret(*_args, **_kwargs):
            raise RuntimeError("assurance isolated portal never reads secrets")

        secrets_module.get_secret = _no_secret
        qs._running_in_container = lambda: False
        queue = self.root / "guild" / "build_queue.json"
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_bytes(qs.serialize(_QUEUE_ITEMS))
        portal_config.GUILD_QUEUE_PATH = str(queue)
        portal_config.BASE_URL = "https://dev.minimoi.ai"

    def _load(self):
        from floor_db_helpers import SqliteFloor
        from minimoi_portal.guild_ui import agent_ask
        from minimoi_portal.guild_ui.mc import CachedHealth
        from minimoi_portal.guild_ui.mc.openclaw import OpenClawMasterCraftsman

        name = "portal_app_assurance_%s" % next(_COUNTER)
        spec = importlib.util.spec_from_file_location(name, _REPO / "minimoi_portal" / "app.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.app.config["TESTING"] = True
        ext = module.app.extensions.get("guild_ui_next")
        if not ext:
            raise IsolationError("isolation_unproven", "guild-next did not mount on the disposable portal")
        services = ext["services"]
        floor_db = SqliteFloor(self.root / "floor")
        services.floor = floor_db.store()
        runtime = ScriptedRelay(ask_script("codex"))
        backend = OpenClawMasterCraftsman(
            "http://mc-relay:8790/v1",
            _FAKE_RELAY_TOKEN,
            http_get=runtime.get,
            http_post=runtime.post,
        )
        services.mc = backend
        services.mc_health = CachedHealth(backend)
        services.mc_turns = True
        services.mc_stream = True
        asks = agent_ask.attach(module.app, "guild_ui_next", services, environ={agent_ask.VAR: "1"})
        if asks is None:
            raise IsolationError("isolation_unproven", "agent request front door did not attach")
        ledger = Path(asks.root).resolve()
        if self.root not in ledger.parents and ledger != self.root:
            raise IsolationError("isolation_unproven", "ledger is outside the disposable root")
        self.module = module
        self.services = services
        self.asks = asks
        self.floor_db = floor_db
        self.runtime = runtime

    def owner_client(self):
        client = self.module.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = dict(_OWNER)
        return client

    def csrf(self, client):
        response = client.get(_API + "/session")
        if response.status_code != 200:
            raise IsolationError("isolation_unproven", "portal session route failed")
        body = response.get_json() or {}
        token = body.get("csrf_token")
        if not token:
            raise IsolationError("isolation_unproven", "portal session had no csrf token")
        return token

    def submit_second_opinion(self, text, conversation_id=None):
        if not isinstance(text, str) or not text.strip():
            raise RejectedInput("missing_text", "natural-language request text is required")
        if text.startswith("http://") or text.startswith("https://") or text.startswith("/"):
            raise RejectedInput("client_authority_refused", "caller-provided URLs and paths are not a profile")
        client = self.owner_client()
        token = self.csrf(client)
        headers = _write_headers(token)
        if conversation_id is None:
            created = client.post(
                _API + "/conversations",
                json={"idempotency_key": uuid.uuid4().hex},
                headers=headers,
            )
            if created.status_code != 200:
                raise IsolationError("isolation_unproven", "could not open a disposable conversation")
            conversation_id = created.get_json()["conversation"]["id"]
        note = client.post(
            _API + "/notes",
            json={
                "idempotency_key": uuid.uuid4().hex,
                "text": text,
                "conversation_id": conversation_id,
            },
            headers=headers,
        )
        if note.status_code != 200:
            raise IsolationError("isolation_unproven", "portal did not keep the owner note")
        note_id = note.get_json()["note"]["request_id"]
        stream = client.post(
            _API + "/mc/turns/stream",
            json={
                "note_request_id": note_id,
                "record_mode": "on_record",
                "request_id": uuid.uuid4().hex,
                "conversation_id": conversation_id,
            },
            headers=headers,
        )
        if stream.status_code != 200:
            raise IsolationError("isolation_unproven", "portal stream turn failed")
        events = []
        for line in stream.get_data(as_text=True).splitlines():
            if line.strip():
                events.append(json.loads(line))
        docs = self.requests_for(conversation_id)
        if len(docs) != 1:
            raise IsolationError(
                "isolation_unproven",
                "portal did not record exactly one request for the conversation",
                {"count": len(docs)},
            )
        req = docs[0]["request"]
        # Closing the Flask client is the session close. A later owner_client is a fresh session.
        del client
        return {
            "request_id": req["request_id"],
            "conversation_id": conversation_id,
            "to": req.get("to"),
            "action": req.get("action"),
            "origin": req.get("origin"),
            "stage": docs[0].get("stage"),
            "stream_event_types": [e.get("t") for e in events],
            "session_closed": True,
        }

    def requests_for(self, conversation_id):
        from core import agent_requests as ar

        root = self.asks.root
        folder = os.path.join(root, "requests")
        if not os.path.isdir(folder):
            return []
        docs = []
        for rid in sorted(os.listdir(folder)):
            doc = ar.load(root, rid)
            if doc and (doc.get("request") or {}).get("conversation_id") == conversation_id:
                docs.append(doc)
        return docs

    def ledger_observe(self, request_id):
        from core import agent_requests as ar

        doc = ar.load(self.asks.root, request_id)
        if doc is None:
            raise RejectedInput("unknown_request", "application ledger has no such request")
        events = doc.get("events") or []
        results = [e for e in events if e.get("kind") == "result"]
        return {
            "request_id": request_id,
            "conversation_id": (doc.get("request") or {}).get("conversation_id"),
            "action": (doc.get("request") or {}).get("action"),
            "to": (doc.get("request") or {}).get("to"),
            "stage": doc.get("stage"),
            "event_kinds": [e.get("kind") for e in events],
            "result_count": len(results),
            "result_text": results[0].get("text") if results else None,
            "result_actor": results[0].get("actor") if results else None,
        }

    def sync(self, conversation_id):
        client = self.owner_client()
        token = self.csrf(client)
        response = client.post(
            _API + "/conversations/%s/agent-requests/sync" % conversation_id,
            json={},
            headers=_write_headers(token),
        )
        body = response.get_json() if response.status_code == 200 else None
        listed = client.get(
            _API + "/conversations/%s/agent-requests" % conversation_id,
            headers=_write_headers(token),
        )
        floor_rows = self.floor_db.rows("floor_messages")
        del client
        return {
            "status_code": response.status_code,
            "body": body,
            "listed": listed.get_json() if listed.status_code == 200 else None,
            "floor_messages": [
                {
                    "id": row.get("id"),
                    "author_label": row.get("author_label"),
                    "author_kind": row.get("author_kind"),
                    "text": row.get("text"),
                    "conversation_id": row.get("conversation_id"),
                }
                for row in floor_rows
            ],
            "fresh_session": True,
        }

    def scripted_return(self, request_id, body, session_ref="thread-assurance"):
        from core import agent_requests as ar

        event, created = ar.result(self.asks.root, request_id, "codex", body, session_ref=session_ref)
        return {"event": event, "created": created}

    def close(self):
        import core.get_secret as secrets_module
        from domains.guild import queue_store as qs
        import minimoi_portal.config as portal_config

        if self._saved_secret is not None:
            secrets_module.get_secret = self._saved_secret
        if self._saved_container is not None:
            qs._running_in_container = self._saved_container
        if self._saved_queue is not None or hasattr(portal_config, "GUILD_QUEUE_PATH"):
            portal_config.GUILD_QUEUE_PATH = self._saved_queue
        if self._saved_base is not None:
            portal_config.BASE_URL = self._saved_base
        restored = (
            "DATABASE_URL",
            "GUILD_RECORDS_DB",
            "SENTRY_DSN",
            "MINIMOI_GUILD_ALLOWED_HOSTS",
            "MINIMOI_GUILD_NEXT",
            "MINIMOI_GUILD_PROTO",
            "MINIMOI_GUILD_AGENT_REQUESTS",
            "MINIMOI_USAGE_DIR",
            "MINIMOI_GUILD_RESERVE_PAGES",
            "MINIMOI_ENV",
        )
        for key in restored:
            if key in self._saved_env:
                os.environ[key] = self._saved_env[key]
            else:
                os.environ.pop(key, None)
        self.module = None
        self.asks = None
