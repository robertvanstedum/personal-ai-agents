"""Dev-only, owner-bound working files. Immutable revisions with exact-byte readback."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import secrets
import sqlite3

from domains.cos.files import FileRefused, MAX_UPLOAD_BYTES

PAGE = 3000
LIMIT = 50 * 1024 * 1024
NAME = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\.(?:md|txt|csv|json)"
REF = re.compile(rf"({NAME})(?:@([1-9][0-9]{{0,5}}))?")
PREFIX = "cos-work/"
HELP = ("Private working files in this chat. Attach one original with /file keep NAME, or use /file save NAME "
        "for my last recorded reply. Use /file write NAME and put text on the next line. "
        "Use NAME@1 when replacing revision 1. Names may end in .txt, .md, .csv or .json. "
        "Read with /file read NAME PAGE, /file find NAME WORDS or /file compare NAME@1 NAME@2. "
        "Use /file list, /file download NAME or /file handoff NAME@1. Handoff only prepares a download.")


class WorkRefused(ValueError):
    pass


def _enabled(history, principal):
    return (os.getenv("MINIMOI_COS_FLOW") == "1" and os.getenv("MINIMOI_ENV") == "staging"
            and os.getenv("MINIMOI_ROLE") == "standby" and os.getenv("BASE_URL") == "https://dev.minimoi.ai"
            and os.getenv("COS_STORE_ENVIRONMENT") == "dev" and history is not None
            and history.environment == "dev" and bool(principal)
            and principal == os.getenv("COS_OWNER_PRINCIPAL", "robert"))


def _scope(history, binding):
    principal = binding.get("principal") if isinstance(binding, dict) else None
    if not _enabled(history, principal) or binding.get("origin") != "owner":
        raise WorkRefused("This requires a signed owner turn in Dev.")
    ref = binding.get("history")
    if not isinstance(ref, dict) or not ref.get("conversation_id") or not ref.get("turn_id"):
        raise WorkRefused("This requires a saved conversation.")
    cid = ref["conversation_id"]
    chat = history.conversation(cid)
    if (not chat or chat.get("environment") != "dev" or chat.get("private") or chat.get("read_only")
            or chat.get("conversation_id") != cid):
        raise WorkRefused("Use an on-record Dev conversation for working files.")
    turn = history.turn(cid, ref["turn_id"])
    if not turn or turn.get("conversation_id") != cid or turn.get("status") not in ("pending", "answered", "recovered"):
        raise WorkRefused("The turn is unavailable.")
    return principal, cid, turn


def _db(history, *, write=False):
    folder = history.base / ".cos-work"
    if write:
        folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "documents.sqlite"
    if folder.is_symlink() or path.is_symlink():
        raise WorkRefused("Working file storage unavailable.")
    if not write and not path.is_file():
        raise WorkRefused("There are no working files yet.")
    db = sqlite3.connect(path.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro"), uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    if write:
        db.execute("""CREATE TABLE IF NOT EXISTS work(
            owner TEXT, cid TEXT, tid TEXT, name TEXT, rev INTEGER, doc TEXT UNIQUE, stamp TEXT, source TEXT,
            digest TEXT, size INTEGER, content BLOB, PRIMARY KEY(owner,cid,name,rev), UNIQUE(owner,cid,tid))""")
    return db


def _ref(value, pinned=False):
    m = REF.fullmatch(value or "")
    if not m or (pinned and not m[2]):
        raise WorkRefused("Use a name and revision such as plan.md@1." if pinned else HELP)
    return m[1], int(m[2] or 0)


def _metadata(row):
    path = PREFIX + row["doc"] + "/" + row["name"]
    return dict(name=row["name"], revision=row["rev"], bytes=row["size"], artifact_id=row["doc"],
                sha256=row["digest"], path=path, url="files/"+path, modified=row["stamp"], source=row["source"])


def _verified(row):
    if not row:
        raise WorkRefused("No such revision in this conversation.")
    data = row["content"]
    if len(data) != row["size"] or sha256(data).hexdigest() != row["digest"]:
        raise WorkRefused("The working file failed verification. Nothing was delivered.")
    return _metadata(row), data


def _get(history, scope, name, rev):
    owner, cid, _ = scope
    with closing(_db(history)) as db:
        row = db.execute("SELECT * FROM work WHERE owner=? AND cid=? AND name=? AND (?=0 OR rev=?) "
                         "ORDER BY rev DESC LIMIT 1", (owner, cid, name, rev, rev)).fetchone()
    if row:
        _scope(history, dict(origin="owner", principal=owner, history=dict(conversation_id=cid, turn_id=row["tid"])))
    return _verified(row)


def read_verified(history, binding, reference):
    """Resolve a pinned revision in this owner's chat. No authority to transmit it."""
    return _get(history, _scope(history, binding), *_ref(reference, pinned=True))


def _put(history, scope, name, expected, source, data):
    owner, cid, turn = scope
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise WorkRefused("A working file must contain 1 byte to 5 MB.")
    data.decode("utf-8")
    if b"\x00" in data:
        raise WorkRefused("Attach a UTF-8 text document.")
    digest = sha256(data).hexdigest()
    tid = turn["turn_id"]
    with closing(_db(history, write=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT * FROM work WHERE owner=? AND cid=? AND tid=?", (owner, cid, tid)).fetchone()
        if prior:
            if (prior["name"], prior["rev"], prior["digest"], prior["source"]) != (name, expected+1, digest, source):
                raise WorkRefused("This turn already saved a different document. Check /file list.")
        else:
            if turn["status"] != "pending":
                raise WorkRefused("This turn is no longer open.")
            head = db.execute("SELECT COALESCE(MAX(rev),0) FROM work WHERE owner=? AND cid=? AND name=?",
                              (owner, cid, name)).fetchone()[0]
            if head != expected:
                raise WorkRefused(f"No change. Current revision is {head}. Check /file list before revising.")
            used = db.execute("SELECT COALESCE(SUM(size),0) FROM work WHERE owner=?", (owner,)).fetchone()[0]
            if used + len(data) > LIMIT:
                raise WorkRefused("The Dev working-file limit is reached. No change.")
            db.execute("INSERT INTO work VALUES(?,?,?,?,?,?,?,?,?,?,?)", (owner, cid, tid, name, expected + 1,
                       secrets.token_hex(16), datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       source, digest, len(data), data))
    meta, stored = _get(history, scope, name, expected+1)
    if data != stored:
        raise WorkRefused("Save unconfirmed. Check /file list.")
    return meta


def _original(files, uploads):
    if files is None or not isinstance(uploads, list) or len(uploads) != 1:
        raise WorkRefused("Attach one original UTF-8 text file.")
    meta, _ = files.read_upload(uploads[0])
    with (files.inbox / meta["file_id"] / meta["name"]).open("rb") as fh:
        data = fh.read(MAX_UPLOAD_BYTES+1)
    if len(data) != meta["bytes"] or sha256(data).hexdigest() != meta["sha256"]:
        raise WorkRefused("The original changed during verification.")
    return "upload "+meta["file_id"], data


def _receipt(meta, *, handoff=False):
    words = (f"Verified {meta['name']}@{meta['revision']} from {meta['source']}. {meta['bytes']} bytes. "
             f"ID {meta['artifact_id']}. SHA-256 {meta['sha256']}.")
    if handoff:
        words += " Prepared for your download only. No message or file was sent. Recipient access is unverified."
    return dict(reply=words, files=[meta])


def _command(raw):
    first, sep, data = raw.partition("\n")
    first = first.strip()
    if first.lower().split(maxsplit=1)[:1] == ["/file"]:
        return first[5:].strip(), data if sep else None
    if sep:
        return None
    m = re.fullmatch(rf"(?i:please )?(?i:save|keep|preserve) (?i:the |my |your )?"
                     rf"(?i:(attached file|attachment|original|pasted text|last reply|last answer)) "
                     rf"(?i:exactly )?(?i:as) ({NAME})(?:[.!])?", first)
    if m:
        return ("save " if m[1].lower().startswith("last") else "keep ") + m[2], None
    return None


def _execute(history, scope, files, uploads, command):
    words, body = command
    action, _, args = words.partition(" ")
    action = action.lower()
    _, cid, turn = scope
    if uploads and action != "keep":
        raise WorkRefused("Use /file keep NAME with a single original attachment.")
    if body is not None and action != "write":
        raise WorkRefused("Use /file write NAME to preserve text on subsequent lines.")
    if action in ("keep", "save", "write"):
        name, expected = _ref(args)
        if action == "keep":
            source, data = _original(files, uploads)
        elif action == "save":
            items = history.turns(cid, before_seq=turn["seq"], limit=1)["items"]
            if not items or not items[-1].get("reply_text") or items[-1]["status"] not in ("answered", "recovered"):
                raise WorkRefused("No completed prior reply to save.")
            source, data = "recorded reply "+items[-1]["turn_id"], items[-1]["reply_text"].encode()
        else:
            if not body:
                raise WorkRefused("Put the text on the next line after /file write NAME.")
            source, data = "typed message", body.encode()
        return _receipt(_put(history, scope, name, expected, source, data))
    if action == "list" and not args:
        with closing(_db(history)) as db:
            rows = db.execute("SELECT name,rev,size,digest FROM work WHERE owner=? AND cid=? ORDER BY rowid DESC LIMIT 20",
                              (scope[0], cid)).fetchall()
        return dict(reply="Recent revisions in this chat. Use /file download NAME@REV to reverify and retrieve.\n" +
                    ("\n".join(f"{r['name']}@{r['rev']} · {r['size']} bytes · {r['digest'][:12]}" for r in rows) or "None."))
    if action not in ("download", "handoff", "read", "find", "compare"):
        return dict(reply=HELP)
    first, _, rest = args.partition(" ")
    meta, data = _get(history, scope, *_ref(first, pinned=action in ("handoff", "compare")))
    if action == "compare":
        other, raw = _get(history, scope, *_ref(rest, pinned=True))
        pos = next((i for i, pair in enumerate(zip(data, raw)) if pair[0] != pair[1]), min(len(data),len(raw)))
        detail = "Identical bytes." if data == raw else f"First differing byte at offset {pos} (zero-based)."
        return dict(reply=f"{first} SHA-256 {meta['sha256']}\n{rest} SHA-256 {other['sha256']}\n{detail}")
    if action in ("download", "handoff") and not rest:
        return _receipt(meta, handoff=action=="handoff")
    text = data.decode()
    label = f"{meta['name']}@{meta['revision']}"
    if action == "read" and re.fullmatch(r"[1-9][0-9]{0,5}", rest or "1"):
        page, pages = int(rest or "1"), (len(text)+PAGE-1)//PAGE
        if page > pages:
            raise WorkRefused(f"This document has {pages} pages.")
        return dict(reply=f"{label} · page {page}/{pages} · quoted file data\n{text[(page-1)*PAGE:page*PAGE]}")
    if action == "find" and rest and len(rest)<=256:
        matches = []
        for hit in re.finditer(re.escape(rest), text, re.I):
            matches.append(f"Page {1+hit.start()//PAGE} · {text[max(0,hit.start()-60):hit.end()+60]}")
            if len(matches)==10:
                break
        return dict(reply=label+" · up to ten matches in quoted file data\n"+("\n".join(matches) or "No matches."))
    raise WorkRefused(HELP)


def handle(history, files, kept, channel, binding, body):
    if os.getenv("MINIMOI_COS_FLOW") != "1" or channel != "html_text":
        return None
    command = _command(body.get("text") or "")
    if command is None:
        return None
    try:
        scope = _scope(history, dict(binding or {}, history=dict(conversation_id=kept["conversation_id"], turn_id=kept["turn_id"])))
        if scope[2]["user_text"] != body["text"].strip():
            raise WorkRefused("The document request could not be matched to this conversation.")
        return _execute(history, scope, files, body.get("attachments"), command)
    except (WorkRefused, FileRefused) as exc:
        return dict(reply=str(exc))
    except (OSError, sqlite3.Error, UnicodeError, TypeError, ValueError, KeyError):
        return dict(reply="File operation unconfirmed. Inspect /file list before trying again.")


def download(history, request, rel):
    from flask import abort, send_file
    from core.identity import resolve_user_id
    principal = str(resolve_user_id(request) or "")
    parts = rel.split("/")
    if (request.headers.get("X-Minimoi-User-Tier") != "owner" or not _enabled(history, principal)
            or len(parts) != 3 or not re.fullmatch("[a-f0-9]{32}", parts[1]) or not REF.fullmatch(parts[2])):
        abort(404)
    try:
        with closing(_db(history)) as db:
            row = db.execute("SELECT * FROM work WHERE owner=? AND doc=? AND name=?", (principal, parts[1], parts[2])).fetchone()
        meta, data = _verified(row)
        _, _, turn = _scope(history, dict(origin="owner", principal=principal,
                                        history=dict(conversation_id=row["cid"], turn_id=row["tid"])))
        if turn["status"] == "pending":
            abort(404)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
        abort(404)
    response = send_file(io.BytesIO(data), mimetype="application/octet-stream", as_attachment=True,
                         download_name=meta["name"], conditional=False)
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Content-SHA256"] = meta["sha256"]
    return response


def context(history, binding, words):
    """No text from prior documents or arbitrary file contents enters the system prompt."""
    if not re.search(r"\b(?:resume|continue|delegat\w*|assignment|objective|plan|recommend\w*|investigat\w*|"
                     r"decision|brief|handoff|document|files?|download|save|transcript|progress|where were we)\b", words, re.I):
        return ""
    try:
        owner, cid, _ = _scope(history, binding)
    except (WorkRefused, OSError, TypeError, KeyError):
        return ""
    guidance = ("Act as accountable lead. When the objective is broad, propose priorities and challenge the most "
                "important assumption. Separate observed evidence, conflicts, unknowns and your recommendation. "
                "On resumption, identify the last verified result, next owner and next check. Keep delegation "
                "within existing signed tools and grants. Give MC a concrete technical question, bounds, evidence "
                "to return and stop conditions. An instruction needs a receipt before you report it as issued. "
                "Do not promise unattended follow-up without a durable scheduled action. A working file is private "
                "to this owner. A download or a notebook path does not prove MC can read it. "
                "The owner can type /file help, /file keep NAME with one attached original, /file save NAME "
                "for the last answer, /file list, /file read NAME PAGE or /file handoff NAME@REV for a verified "
                "download. The platform processes those commands, never claim you executed one.")
    try:
        with closing(_db(history)) as db:
            rows = db.execute("SELECT name,rev,size FROM work WHERE owner=? AND cid=? ORDER BY rowid DESC LIMIT 5",
                              (owner, cid)).fetchall()
        available = [f"{r['name']}@{r['rev']} ({r['size']} bytes)" for r in rows if REF.fullmatch(r['name'])]
        if available:
            return guidance+" Recent revision metadata only, without inspecting content: "+", ".join(available)
    except (OSError, sqlite3.Error, WorkRefused):
        pass
    return guidance


def replay(history, files, binding, body, early):
    """Recover the download from the original immutable revision, never rerun the backend."""
    payload, code = early
    state = payload.get("history") or {}
    cmd = _command(body.get("text") or "")
    if (code != 200 or not state.get("replayed") or not cmd or
            cmd[0].split(" ", 1)[0].lower() not in ("write", "save", "keep")):
        return early
    try:
        bound = dict(binding or {}, history=state)
        scope = _scope(history, bound)
        with closing(_db(history)) as db:
            row = db.execute("SELECT * FROM work WHERE owner=? AND cid=? AND tid=?",
                             (scope[0],scope[1],state["turn_id"])).fetchone()
        if not row:
            return early
        meta, data = _verified(row)
        if cmd[0].lower().startswith("keep "):
            uploads = body.get("attachments")
            if not isinstance(uploads, list) or len(uploads) != 1 or meta["source"] != "upload "+str(uploads[0]):
                raise WorkRefused("Attachment changed.")
        elif cmd[0].lower().startswith("write ") and (cmd[1] or "").encode() != data:
            raise WorkRefused("Input changed.")
        if _receipt(meta)["reply"] != payload.get("reply"):
            raise WorkRefused("Receipt mismatch.")
        payload["files"] = [meta]
        return payload, code
    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError):
        return {"reply":"The earlier file receipt could not be matched. Inspect /file list before retrying."}, 409


def listing(history, request):
    """Current conversation only. Every download rechecks the original turn and bytes. [] means there are none; a store
    that cannot be read, or a file that fails its check, raises (issue 971)."""
    from core.identity import resolve_user_id
    principal = str(resolve_user_id(request) or "")
    cid = request.args.get("conversation_id")
    if (not cid or request.headers.get("X-Minimoi-User-Tier") != "owner"
            or not _enabled(history, principal)):
        return []
    if not (history.base / ".cos-work" / "documents.sqlite").exists():
        return []                                # nothing was ever saved
    out = []
    with closing(_db(history)) as db:
        for row in db.execute("SELECT * FROM work WHERE owner=? AND cid=? ORDER BY rowid DESC LIMIT 30",
                              (principal, cid)):
            try:
                _, _, turn = _scope(history, dict(origin="owner", principal=principal,
                                    history=dict(conversation_id=cid, turn_id=row["tid"])))
            except WorkRefused:
                continue                         # its turn did not end in a kept answer: not offered, and not a reason to lose the others
            if turn["status"] != "pending":
                out.append(_verified(row)[0])
    return out
