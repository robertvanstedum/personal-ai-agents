"""Authorize the portal's exact fixture thread and keep one verified return."""
import hashlib
import re
import sqlite3

from flask import jsonify, request

from core import native_review_wire as wire, portal_assertion as assertion
from domains.cos.history import HistoryRefused

_THREAD = re.compile(r"cosc-[0-9a-f]{12,32}")
_NOTE = re.compile(r"consult:native-review-[0-9a-f]{32}")


def install(app, environ, history):
    if not wire.enabled(environ):
        return False
    owner = environ.get(wire.OWNER_ENV)
    thread = environ.get(wire.THREAD_ENV)
    nonce_path = environ.get("MINIMOI_NATIVE_REVIEW_COS_NONCE_FILE")

    def handle(keep=False):
        key = assertion.load_key(environ.get(wire.KEY_ENV))
        if not key or not owner or not nonce_path or not thread or history() is None:
            return jsonify(error="unavailable"), 503
        length = request.content_length
        if not length or length > wire.MAX_BODY or request.query_string or not request.is_json:
            return jsonify(error="invalid"), 422
        try:
            subject = assertion.verify(
                request.headers.get(wire.HEADER), key, audience=wire.AUDIENCE, env="dev",
                method="POST", target=request.path, body=lambda: request.get_data(cache=True),
                spend=assertion.NonceFile(nonce_path),
            )
        except assertion.Refused:
            return jsonify(error="unavailable"), 404
        except (sqlite3.Error, OSError):
            return jsonify(error="unavailable"), 503
        body = request.get_json(silent=True)
        expected = {"conversation", "note", "digest", "answer"} if keep else {"conversation"}
        if not isinstance(body, dict) or set(body) != expected:
            return jsonify(error="invalid"), 422
        cid = body["conversation"]
        if (subject != "owner:" + owner or cid != thread
                or not isinstance(cid, str) or not _THREAD.fullmatch(cid)):
            return jsonify(error="unavailable"), 404
        store = history()
        try:
            row = store.conversation(cid)
            if (not row or row.get("conversation_id") != cid or row.get("environment") != "dev"
                    or row.get("private") is not False or row.get("read_only") is not False):
                return jsonify(error="unavailable"), 404
            if not keep:
                return jsonify(eligible=True)
            note, answer = body["note"], body["answer"]
            if (not isinstance(answer, str) or not answer.strip() or len(answer) > 4000
                    or hashlib.sha256(answer.encode()).hexdigest() != body["digest"]
                    or not isinstance(note, dict) or set(note) != {
                        "schema", "note_id", "conversation_id", "kind", "created_at", "text"
                    } or note["schema"] != "minimoi.cos.stream_note/1" or note["kind"] != "consult"
                    or note["conversation_id"] != cid or not isinstance(note["note_id"], str)
                    or not _NOTE.fullmatch(note["note_id"]) or not isinstance(note["text"], str)
                    or not note["text"].endswith("\n\n" + answer)):
                return jsonify(error="invalid"), 422
            saved, replayed = store.add_note(note)
            if saved != note:
                return jsonify(error="unavailable"), 503
            return jsonify(note_id=saved["note_id"], replayed=replayed)
        except (HistoryRefused, UnicodeError):
            return jsonify(error="unavailable"), 409
        except (OSError, ValueError):
            return jsonify(error="unavailable"), 503

    app.add_url_rule(wire.ACCESS_PATH, "native_review_access", handle, methods=["POST"])
    app.add_url_rule(wire.RETURN_PATH, "native_review_return", handle, methods=["POST"],
                     defaults={"keep": True})
    return True
