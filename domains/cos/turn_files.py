"""Flag-off isolation of native outbox files. COS_TURN_OUTPUTS stays unset.

The trusted host selects Destination (owner, chat, turn). Writers never see the
store, a download path, or another turn's bytes.
"""
from contextlib import closing
from io import BytesIO
from urllib.parse import urlencode
from uuid import UUID
import sqlite3

from turn_outputs import Destination, Outputs


def store_for(files):
    outputs = getattr(files, "_isolated_outputs", None)
    if outputs is None:
        outputs = Outputs(files.outbox.parent / ".turn-outputs.sqlite")
        files._isolated_outputs = outputs
    return outputs


def destination(owner, chat, turn):
    if owner is not None and type(owner) is not str:
        owner = str(owner)
    if type(owner) is not str or type(chat) is not str or type(turn) is not str:
        return None
    if not owner.strip() or not chat.strip() or not turn.strip():
        return None
    return Destination(owner, chat, turn)


class Batch:
    def __init__(self, outputs, dest):
        self.outputs, self.dest, self._open = outputs, dest, True

    def publish(self):
        if not self._open:
            return []
        self._open = False
        return self.outputs.finish(self.dest, publish=True)

    def discard(self):
        if not self._open:
            return []
        self._open = False
        try:
            return self.outputs.finish(self.dest, publish=False)
        except PermissionError:
            return []


def stage(files, dest, before):
    items = files.delivered_since(before)
    if not items:
        return None
    outputs = store_for(files)
    write = outputs.begin(dest)
    for item in items:
        write(item["name"], files.resolve_download(item["path"]).read_bytes())
    return Batch(outputs, dest)


def receipts(items, chat):
    out = []
    for item in items:
        ref = item["url"].rsplit("/", 1)[-1]
        out.append(dict(name=item["name"], bytes=item["bytes"], path="turn/" + ref,
                        conversation_id=chat,
                        url="files/turn/" + ref + "?" + urlencode({"conversation_id": chat})))
    return out


def release(batch, history_status):
    if batch is None:
        return []
    if history_status.get("reply_saved") and history_status.get("status") in ("answered", "recovered"):
        return receipts(batch.publish(), batch.dest.chat)
    batch.discard()
    return []


def abandon(batch):
    if batch is not None:
        batch.discard()


def _history_tid(turn):
    if turn.startswith("t-"):
        return turn
    try:
        return "t-" + UUID(turn).hex
    except ValueError:
        return turn


def allowed(dest, *, owner, chat, history, bindings=None, extra=None):
    if extra is not None and extra(dest) is not True:
        return False
    if (dest.owner, dest.chat) != (owner, chat) or history is None:
        return False
    try:
        turn = history.turn(dest.chat, _history_tid(dest.turn))
    except Exception:
        return False
    if (not turn or turn.get("conversation_id") != dest.chat
            or turn.get("status") not in ("answered", "recovered") or turn.get("failure_code")):
        return False
    if bindings is None:
        return True
    key = dest.turn[2:] if dest.turn.startswith("t-") else dest.turn
    try:
        key = str(UUID(key))
    except ValueError:
        pass
    with bindings._tx() as db:
        row = db.execute("""SELECT principal, revoked_reason FROM bindings WHERE turn_id=?""", (key,)).fetchone()
        if row:
            if row["principal"] != owner or row["revoked_reason"] not in (None, "turn_ended"):
                return False
            if db.execute("SELECT 1 FROM stops WHERE turn_id=?", (key,)).fetchone():
                return False
    return True


def get(files, ref, *, owner, chat, history, bindings=None, extra=None):
    def check(dest):
        return allowed(dest, owner=owner, chat=chat, history=history, bindings=bindings, extra=extra) is True
    return store_for(files).download(ref, permitted=check, deliver=lambda name, data: (name, data))


def listing(files, history, req, bindings=None):
    from core.identity import resolve_user_id
    from domains.cos.history import HistoryRefused
    owner = str(resolve_user_id(req) or "")
    chats = req.args.getlist("conversation_id")
    if req.headers.get("X-Minimoi-User-Tier") != "owner" or not owner or len(chats) != 1 or not chats[0]:
        return []
    chat = chats[0]
    outputs = store_for(files)
    with closing(sqlite3.connect(outputs.path)) as db:
        rows = db.execute("""SELECT f.id FROM files f JOIN turns t ON t.id=f.batch
                             WHERE t.state='published' AND t.owner=? AND t.chat=?
                             ORDER BY f.rowid DESC LIMIT 50""", (owner, chat)).fetchall()
    if rows and history is not None:
        history.all_turns(chat)       # allowed() reads an unreadable record as "not allowed"; here it must raise, or the list would look empty
    result = []
    for ref, in rows:
        try:
            name, data = get(files, ref, owner=owner, chat=chat, history=history, bindings=bindings)
        except (PermissionError, HistoryRefused):
            continue
        result.append(dict(name=name, bytes=len(data), path="turn/" + ref, conversation_id=chat,
                           url="files/turn/" + ref + "?" + urlencode({"conversation_id": chat})))
    return result


def serve(files, req, ref, history, bindings=None):
    from flask import abort, send_file
    from core.identity import resolve_user_id
    from domains.cos.history import HistoryRefused
    try:
        if req.headers.get("X-Minimoi-User-Tier") != "owner":
            raise PermissionError
        owner = str(resolve_user_id(req) or "")
        chats = req.args.getlist("conversation_id")
        if not owner or len(chats) != 1 or not chats[0]:
            raise PermissionError
        name, data = get(files, ref, owner=owner, chat=chats[0], history=history, bindings=bindings)
    except (PermissionError, HistoryRefused):
        abort(404)
    response = send_file(BytesIO(data), as_attachment=True, download_name=name,
                         mimetype="application/octet-stream", conditional=False, etag=False)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
