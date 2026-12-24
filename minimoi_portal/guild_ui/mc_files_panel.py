"""The Files panel of Master Craftsman's chat: what he saved for the owner here, listed and downloaded (issue 951).

The twin of Chief of Staff's "Files from CoS". Read only, and no store of its own. It reads the two that exist:
  * ``guild.mc_host_artifacts``: conversation exports and working files (a handoff.txt), whose exact bytes the portal's
    database keeps with their hashes. The copy under ``_working`` on the agent's host is never read;
  * the deliveries store (mc_delivery_store): the ZIP packages the owner asked for, downloaded by their existing route.

Only a save whose bytes were read back (``verified``) is a file here. A store that cannot be read is an error, never an
empty list: "no files" would tell the owner his export was not saved."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote

from flask import current_app, jsonify

from . import feature_environ, owner_api
from .security import json_error

LIMIT = 50                      # newest first, as Chief of Staff's list
# Exports and working files. Other artifacts (the synthetic career check) are not something he saved for the owner.
CAPABILITIES = ("host.conversation.export", "host.artifacts.create")
_SAVED_ID = re.compile(r"s-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-([0-9]{1,2})")

WORDS = {
    "unavailable": "Could not load the list. Files may be saved here; this is not an empty list.",
    "not_found": "There is no such file in this chat.",
    "file_unavailable": "This file cannot be verified right now, so it was not downloaded.",
    "archived": "This chat is archived. Restore it to see its files.",
}


class FilesUnavailable(Exception):
    """A store did not answer, or its answer does not verify. Never to be read as "no files"."""


class FileMissing(Exception):
    """No such file for this owner in this chat (one answer for wrong owner, wrong chat and unknown id)."""


def _query(sql, args, environ=None):
    """Rows from the artifact table, or None when Master Craftsman's tools are off here (then he cannot have saved
    any). Tools switched on but not fully configured is unknown, not off. ``environ``: the settings a stream worker took
    with it, since it has no request to read them from."""
    from .mc_tools_wiring import FLAG, _connect, settings
    environ = feature_environ() if environ is None else environ
    cfg = settings(environ)
    if cfg is None:
        if environ.get(FLAG) == "1":
            raise FilesUnavailable("tools_not_configured")
        return None
    from core.minimoi_actions.receipts import _cursor
    try:
        conn = _connect(cfg["dsn"])()
        try:
            with conn, _cursor(conn) as cur:
                cur.execute(sql, {**args, "environment": cfg["environment"], "capabilities": list(CAPABILITIES)})
                return cur.fetchall()
        finally:
            conn.close()
    except Exception as exc:
        raise FilesUnavailable("artifact_store") from exc


# Every read is scoped by owner, environment and conversation in the statement itself.
_SCOPE = """FROM guild.mc_host_artifacts WHERE principal_id=%(principal)s AND environment=%(environment)s
    AND conversation_id=%(cid)s AND state='verified' AND capability = ANY(%(capabilities)s)"""


def _saved(principal, cid):
    rows = _query(f"SELECT operation_id::text AS operation_id, expected, created_at {_SCOPE} "
                  "ORDER BY created_at DESC, operation_id LIMIT %(limit)s",
                  {"principal": principal, "cid": cid, "limit": LIMIT + 1})
    try:
        return [{"name": f["name"], "bytes": int(f["bytes"]), "modified": row["created_at"].astimezone(timezone.utc),
                 "path": f"/conversations/{cid}/files/s-{row['operation_id']}-{i}"}
                for row in rows or [] for i, f in enumerate(row["expected"])]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise FilesUnavailable("artifact_record") from exc


def saved_in_chat(environ, principal, cid, ledger_id=None):
    """[(operation id, file name)] of the verified saves in this chat, newest first; with ``ledger_id``, only what that
    turn saved. For a stream worker. Raises FilesUnavailable: a caller must never read that as "nothing was saved"."""
    this_turn = """ AND EXISTS (SELECT 1 FROM guild.mc_host_artifact_challenges c
        WHERE c.operation_id=mc_host_artifacts.operation_id AND c.ledger_id=%(ledger)s
        AND c.tool IN ('minimoi_working_write','minimoi_conversation_export'))""" if ledger_id else ""
    rows = _query(f"SELECT operation_id::text AS operation_id, expected, created_at {_SCOPE}{this_turn} "
                  "ORDER BY created_at DESC, operation_id LIMIT %(limit)s",
                  {"principal": principal, "cid": cid, "limit": LIMIT, "ledger": ledger_id}, environ)
    try:
        return [(row["operation_id"], f["name"]) for row in rows or [] for f in row["expected"]]
    except (KeyError, TypeError) as exc:
        raise FilesUnavailable("artifact_record") from exc


_HOST_LINK = re.compile(r"\[[^\]\n]*\]\(<?(?:file://|sandbox:)?/[^)\s>]*/mc-artifacts/"
                        r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/([^)\s/>]+)>?\)")


def name_saved_files(text, environ, principal, cid):
    """The reply with each link to a saved file's path on the host replaced by the file's name and where to get it. Such
    a link opens nothing in a browser. Only for a file this chat really holds: any other link, and a store that cannot
    be read, leaves the reply as he wrote it."""
    if not _HOST_LINK.search(text):
        return text
    try:
        saved = set(saved_in_chat(environ, principal, cid))
    except FilesUnavailable:
        return text
    return _HOST_LINK.sub(lambda m: f"{m[2]} (under Files in this chat)" if (m[1], m[2]) in saved else m[0], text)


def _packages(conversations, principal, cid):
    from . import mc_deliveries
    try:
        return [{"name": ", ".join(f["name"] for f in m["files"]) + " (ZIP)", "bytes": m["bytes"],
                 "modified": datetime.fromtimestamp(m["created_at"], timezone.utc),
                 "path": f"/conversations/{cid}/deliveries/{m['id']}"}
                for m in mc_deliveries.store(conversations).listing(principal, cid)]
    except (mc_deliveries.DeliveryUnavailable, KeyError, TypeError, ValueError) as exc:
        raise FilesUnavailable("delivery_store") from exc


def _read(principal, cid, file_id):
    """(name, bytes) of one saved file, its hashes checked again now."""
    match = _SAVED_ID.fullmatch(file_id)
    if not match:
        raise FileMissing()
    rows = _query(f"SELECT payload, payload_sha256, expected {_SCOPE} AND operation_id=%(operation)s::uuid",
                  {"principal": principal, "cid": cid, "operation": match[1]})
    if not rows:
        raise FileMissing()
    row, index = rows[0], int(match[2])
    payload = bytes(row["payload"])
    if hashlib.sha256(payload).hexdigest() != row["payload_sha256"]:
        raise FilesUnavailable("integrity")
    try:
        if index >= len(row["expected"]):
            raise FileMissing()
        want, kept = row["expected"][index], json.loads(payload)["files"][index]
        data = kept["text"].encode("utf-8")
        if kept["name"] != want["name"] or hashlib.sha256(data).hexdigest() != want["sha256"]:
            raise FilesUnavailable("integrity")
        return kept["name"], data
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise FilesUnavailable("artifact_record") from exc


def _owned(cid):
    """(conversations, principal, conversation): the signed-in owner's own chat. Raises ConversationNotFound for anyone else's."""
    from . import api
    principal = api._principal()
    store = api._conversations()
    return store, principal, store.get(cid, principal)


@owner_api
def files_list(cid):
    from .api import CONV_WORDS, now_iso
    from .conversations import ConversationNotFound, ConversationStoreUnavailable
    try:
        store, principal, conv = _owned(cid)
        if conv.get("archived"):            # the package download and the export itself refuse an archived chat too
            return json_error("archived", WORDS["archived"], 409)
        rows = _saved(principal, cid) + _packages(store, principal, cid)
    except ConversationNotFound:
        return json_error("not_found", CONV_WORDS["not_found"], 404)
    except (FilesUnavailable, ConversationStoreUnavailable):
        return json_error("unavailable", WORDS["unavailable"], 503)
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return jsonify({"files": [{**r, "modified": r["modified"].isoformat()} for r in rows[:LIMIT]],
                    "more": len(rows) > LIMIT, "observed_at": now_iso()})


@owner_api
def file_download(cid, file_id):
    """One saved file, always as an attachment of a generic type, so nothing he wrote is rendered in the portal's origin."""
    from .conversations import ConversationNotFound, ConversationStoreUnavailable
    try:
        _store, principal, conv = _owned(cid)
        if conv.get("archived"):
            raise FileMissing()
        name, data = _read(principal, cid, file_id)
    except (FileMissing, ConversationNotFound):
        return json_error("not_found", WORDS["not_found"], 404)
    except (FilesUnavailable, ConversationStoreUnavailable):
        return json_error("unavailable", WORDS["file_unavailable"], 503)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120] or "file"
    response = current_app.response_class(data, mimetype="application/octet-stream")
    response.headers["Content-Disposition"] = f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(safe)}"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


RULES = [("/conversations/<cid>/files", "api_conversation_files", files_list, ["GET"]),
         ("/conversations/<cid>/files/<file_id>", "api_conversation_file_download", file_download, ["GET"])]
