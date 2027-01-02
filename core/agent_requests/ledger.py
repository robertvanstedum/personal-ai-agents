"""The ledger (MC front door, slice 1). One folder per request under a root:

    <root>/requests/<request_id>/request.json     immutable: who asked whom for what
    <root>/requests/<request_id>/events.jsonl     append-only: delivery, receipt, progress, result, needs_you, cancel
    <root>/pending/<recipient>.log                one line per new request: a WAKE HINT only (the request file is the truth)
    <root>/pending/<recipient>.armed              touched by the recipient's watcher: "a session is listening", model-free

Rules (design 2026-10-08 section 7, kept): delivery is at least once with deduplication; a receipt means a recipient session picked the request up, it does
not mean the work was done; a result is the worker's report, not verification; nothing here approves anything; nothing here runs a model or the network.
Who wrote an event is the writer's CLAIM (``actor``); the ledger does not prove identity. Text is data and is bounded and stripped of control characters.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from core.agent_requests import parties as _parties

try:
    from core.unchanged_files import read as _read_file
except ModuleNotFoundError as gone:                 # only this folder is installed, as beside an agent: read plainly
    if gone.name != "core.unchanged_files":
        raise

    def _read_file(path, *, limit: int | None = None, links: bool = True) -> bytes:
        with open(path, "rb", opener=None if links else (lambda p, flags: os.open(p, flags | getattr(os, "O_NOFOLLOW", 0)))) as fh:
            return fh.read(-1 if limit is None else limit)

# Who the ledger knows, derived from core/agent_requests/parties.py (one entry per party; INIT-2026-0026 spec section 11, issue 784).
ACTORS = _parties.actors()
RECIPIENTS = _parties.recipients()       # who can be asked and pick a request up in the ledger
CONNECTED = _parties.connected()         # who has an automated session connection or MC direct contact
# Parties nothing can wake (spec rule L1): they act only when the owner opens them on his plan and read and write the ledger themselves,
# so a request to one is "waiting for the party" until it picks the request up; that wait is shown with its age.
NOT_WAKEABLE = _parties.not_wakeable()
EVENT_KINDS = ("delivery", "receipt", "progress", "result", "needs_you", "cancel")
STAGES = ("queued", "acknowledged", "working", "returned")          # the Workshop Log's request stages; set by receipts here, not by hand
# Who a request speaks for, set by the program that writes it and covered by the request's hash. RELAYED: the ones the
# portal writes as Master Craftsman and the Mac collects. mc_own_words: he wrote it himself; the owner did not
# (specs/mm13-path2.md section 4). mc_next_step: queued by rule in words he fixed on an earlier assignment (section 5).
RELAYED_ORIGINS = ("owner_message_via_mc", "mc_own_words", "mc_next_step")
ORIGINS = ("agent", "owner_handoff_from_room", *RELAYED_ORIGINS)
ACTION_MAX = 4000
ENVELOPE_PURPOSES = ("review", "analysis")      # never "build": a ledger message cannot stand in for task admission (MC front door spec §4.2)
ENVELOPE_MAX = 40 * 1024
ATTACHMENT_MAX = 64 * 1024      # #756: one attached text (a pasted hand-off), in bytes; kept in its own file beside request.json, never inside it
ATTACHMENT_FILE = "attachment.txt"
_ATTACH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,119}$")
TEXT_MAX = 16 * 1024
LINE_MAX = 32 * 1024
LIST_MAX = 400

_RID = re.compile(r"^r-[0-9a-f]{20,40}$")
_CID = re.compile(r"^(shop-floor-thread|c-[0-9a-f]{8,32})$")
_TID = re.compile(r"^t-[0-9a-f]{8,32}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_THREAD = re.compile(r"T-[0-9a-f]{8}")                               # a work thread's own reference, made in the database (specs/mm13-path2.md section 2)
_THREAD_ATTACHMENT = re.compile(r"thread-(T-[0-9a-f]{8})-to-\d+\.txt")
KINDS = ("ask", "brief", "work", "review")     # what a request asks for (specs/mm13-path2.md sections 6 and 8; review: specs/grok-review-route.md); one that does not say is an ask
# A review request names one commit of one repository, and only a connection that makes a fresh read-only run for it may be asked (specs/grok-review-route.md
# section 3). "code" is the public code repository. No other repository is served: whether private planning documents may be reviewed is the owner's open decision.
REVIEWERS = ("grok-build",)
REVIEW_REPOSITORIES = ("code",)
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
WORK_SWITCH = "MINIMOI_THREAD_WORK"      # "1" switches on work requests (section 8.3). Read on the server, which makes them, and on the Mac, which runs them: both must say so
WORK_WORDS = "Work only in the worktree and branch this session was started in."      # how the portal's text for a work request sets its bounds
HANDOFF_HEAD = "Closing handoff"         # how the first line of a progress report starts when it is a session's closing handoff (section 7); the portal puts it on the thread
ACCEPTED_LINE = re.compile(r"Accepted this request(?:; result by ([0-9]{8}T[0-9]{6}Z))?\.")      # the whole first line of a progress report that accepts
ON_DEMAND = "on-demand"                  # what a connection with no standing session records in place of a session id; no session ever acts under it


class Refused(ValueError):
    """A request or event the ledger will not take. ``code`` is a short machine word; the message is plain."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value, limit: int, what: str, *, multiline: bool) -> str:
    if not isinstance(value, str):
        raise Refused("invalid", f"The {what} must be text.")
    out = _CTRL.sub("", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not multiline:
        out = re.sub(r"\s+", " ", out)
    if not out:
        raise Refused("invalid", f"The {what} is empty.")
    if len(out) > limit:
        raise Refused("too_long", f"The {what} is at most {limit:,} characters.")
    return out


def valid_request_id(value) -> bool:
    return isinstance(value, str) and bool(_RID.fullmatch(value))


def valid_conversation(value) -> bool:
    return isinstance(value, str) and bool(_CID.fullmatch(value))


def valid_thread(value) -> bool:
    """Exactly ``T-`` and eight lower-case hex characters. Opaque: it names a work thread and holds nothing about it."""
    return isinstance(value, str) and bool(_THREAD.fullmatch(value))


def thread_of(request) -> str | None:
    """The work thread a request serves, or None (it has none, or what it says is not valid). A request without the field, written before it existed or carried
    here by an older Mac sync, is read from its thread attachment's name. When the two disagree the answer is None: a wrong thread is worse than none."""
    request = request if isinstance(request, dict) else {}
    meta = request.get("attachment")
    name = meta.get("name") if isinstance(meta, dict) else None
    found = _THREAD_ATTACHMENT.fullmatch(name) if isinstance(name, str) else None
    named, field = found.group(1) if found else None, request.get("thread")
    if field is None:
        return named
    return field if valid_thread(field) and named in (None, field) else None


def clean_review(review) -> dict:
    """What a review request is about, or Refused: ``{"repository", "commit", "base"}`` and an optional ``pull_request`` number. Both commits are full 40-character
    ids, never a branch name: a name can move after the request is written, and the result must be about exactly what was asked. It checks the shape only; whether the
    commits exist and are public is the serving connection's check (core/agent_requests/grok_review.py)."""
    if not isinstance(review, dict) or set(review) - {"pull_request"} != {"repository", "commit", "base"}:
        raise Refused("invalid", "A review names a repository, a commit and a base commit.")
    if review["repository"] not in REVIEW_REPOSITORIES:
        raise Refused("invalid", "Only the public code repository can be reviewed. Nothing was sent.")
    if not all(isinstance(review[k], str) and _COMMIT.fullmatch(review[k]) for k in ("commit", "base")) or review["commit"] == review["base"]:
        raise Refused("invalid", "A review names its commit and its base by their full 40-character ids, and they differ.")
    pr = review.get("pull_request")
    if pr is not None and (type(pr) is not int or not 0 < pr < 10 ** 7):
        raise Refused("invalid", "A pull request is named by its number.")
    return {"repository": review["repository"], "commit": review["commit"], "base": review["base"], **({"pull_request": pr} if pr is not None else {})}


def is_review(request) -> bool:
    """True when the request is a review by its kind OR carries a ``review`` field. The kind lies beside the content hash and the field inside it, so a copy
    that lost its kind is still a review: a connection must serve or refuse it as one, and never hand it to a standing session as a plain ask."""
    return isinstance(request, dict) and (kind_of(request) == "review" or "review" in request)


def review_of(request) -> dict | None:
    """The commit a review request is about (``clean_review``'s fields), or None when the request is not a valid review. It reads the hashed ``review`` field
    and does not need the kind (see ``is_review``). A caller must not run a review from anything else in the request: the words are the asker's question, not
    the subject."""
    if not is_review(request):
        return None
    try:
        return clean_review(request.get("review"))
    except Refused:
        return None


def kind_of(request) -> str | None:
    """``ask``, ``brief``, ``work`` or ``review``; ``ask`` when the request does not say, None when what it says is not one of them (it is then started by nobody)."""
    kind = request.get("kind", "ask") if isinstance(request, dict) else None
    return kind if isinstance(kind, str) and kind in KINDS else None


def work_on(environ=None) -> bool:
    """Whether this process's own environment switches work requests on. Nothing in a request can."""
    return (os.environ if environ is None else environ).get(WORK_SWITCH) == "1"


def request_id_for(seed: str) -> str:
    """A stable request id for one origin (the portal seeds it with the kept note's id), so a retry cannot make a second request."""
    return "r-" + hashlib.sha256(("agent-request:" + seed).encode("utf-8")).hexdigest()[:24]


def _dirs(root: str, rid: str | None = None) -> str:
    return os.path.join(root, "requests", rid) if rid else os.path.join(root, "requests")


def _mkdir(path: str) -> None:
    if os.path.islink(path):
        raise Refused("unsafe", "The ledger folder is a link; nothing was written.")
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.path.islink(path) or not os.path.isdir(path):
        raise Refused("unsafe", "The ledger folder is not a folder; nothing was written.")


def _write_new(path: str, data: bytes) -> bool:
    """Create ``path`` with ``data`` exactly once (temp file, then link); False when it already exists. Never follows a link."""
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _append_line(path: str, line: str) -> None:
    """One whole line appended under an exclusive lock, so concurrent writers cannot interleave. No link is followed."""
    if len(line) > LINE_MAX:
        raise Refused("too_long", "That entry is too long for one ledger line.")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, (line + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_json(path: str):
    try:
        return json.loads(_read_file(path, limit=LINE_MAX * 2, links=False).decode("utf-8"))
    except (OSError, ValueError):
        return None


def _events(root: str, rid: str, *, strict=False) -> list[dict]:
    path = os.path.join(_dirs(root, rid), "events.jsonl")
    out: list[dict] = []
    try:
        if os.path.islink(path):
            if strict:
                raise ValueError("linked event log")
            return out
        limit = 8 * 1024 * 1024
        data = _read_file(path, limit=limit + int(strict), links=False)
        if strict and (len(data) > limit or not data.endswith(b"\n")):
            raise ValueError("incomplete event log")
        for raw in data.splitlines():
            try:
                ev = json.loads(raw.decode("utf-8"))
            except ValueError:
                if strict:
                    raise
                continue                                  # a damaged line is skipped, never guessed at
            if isinstance(ev, dict) and ev.get("kind") in EVENT_KINDS:
                out.append(ev)
            elif strict:
                raise ValueError("invalid handoff event")
    except OSError:
        if strict:
            raise
    return out


def notice(request: dict) -> str:
    """The one-line wake notice (design section 12: validated tokens only; the request's own words are read with ``show``, as data)."""
    thread = thread_of(request)
    return (f"REQUEST {request['request_id']} from {request['from']} to {request['to']}{f' · work thread {thread}' if thread else ''}"
            " · agent-authored, not a message or approval from Robert"
            f" · read it with the helper: scripts/agent_requests.py show {request['request_id']}")


def _sealed(entry: dict, **item) -> dict:
    """``entry`` with its writer's seal (core/caller_identity), where this process is set up to sign as that writer.
    Anywhere else the entry is returned as it is: a missing key never stops or changes a ledger command."""
    if not os.environ.get("MINIMOI_CALLER_KEYS_FILE"):    # asked before the import: a connection installed with this
        return entry                                      # folder alone (the Grok responder) has no core/caller_identity
    from core.caller_identity import items, keys
    sign, _why = keys.signer(item["actor"])
    if sign is None:
        return entry
    words = hashlib.sha256(item.pop("words").encode("utf-8", "surrogatepass")).hexdigest()
    return {**entry, "seal": sign(items.exchange(sha256=words, installation=keys.installation(), **item))}


def _digest(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def reconcile_request(root: str, request_id: str, *, frm: str, to: str, action: str, conversation_id: str | None = None, topic_id: str | None = None,
                      origin: str = "agent", envelope=None, attachment=None) -> str:
    """After a ``create_request`` that raised, what is the truth on disk? ``recorded`` (the file is there with EXACTLY this content, so the work can run), ``absent`` (the request
    file does not exist: ONLY a missing file counts as absent), ``different`` (that id holds other content), or ``unknown`` (the file exists or may exist but cannot be read or
    understood: a permission or I/O failure, damaged JSON). It never guesses "not recorded" from an unreadable file."""
    if not valid_request_id(request_id):
        return "absent"
    folder = _dirs(root, request_id)
    path = os.path.join(folder, "request.json")
    try:
        if os.path.islink(folder) or os.path.islink(path):
            return "unknown"
        with open(path, "rb") as fh:
            raw = fh.read(LINE_MAX * 2 + 1)
    except FileNotFoundError:
        try:
            os.stat(folder)                                                       # the request folder itself must be readable to say the file is truly missing
        except FileNotFoundError:
            return "absent"
        except OSError:
            return "unknown"
        return "absent"
    except OSError:
        return "unknown"
    try:
        have = json.loads(raw[: LINE_MAX * 2].decode("utf-8")) if len(raw) <= LINE_MAX * 2 else None
    except ValueError:
        have = None
    if not isinstance(have, dict) or have.get("request_id") != request_id:
        return "unknown"
    try:
        body = {"v": 1, "request_id": request_id, "from": frm, "to": to, "action": _text(action, ACTION_MAX, "request", multiline=True), "conversation_id": conversation_id,
                "topic_id": topic_id, "pointer": None, "origin": origin, **({"envelope": clean_envelope(envelope)} if envelope is not None else {}),
                **({"attachment": clean_attachment(attachment)[0]} if attachment is not None else {})}
    except Refused:
        return "different"
    return "recorded" if have.get("content_sha256") == _digest(body) else "different"


def clean_attachment(attachment) -> tuple[dict, bytes]:
    """(the record kept in request.json, the file's bytes), or Refused. ``attachment`` is ``{"name", "text"}``: one text the sender attached (#756: a pasted
    hand-off). The record holds its name, size and SHA-256 only; the text itself is kept in ATTACHMENT_FILE beside request.json, so nothing that reads requests
    ever meets a large text it did not ask for. Line endings are normalised and control characters removed, as for the request text."""
    if not isinstance(attachment, dict) or set(attachment) != {"name", "text"}:
        raise Refused("invalid", "An attachment is a name and its text.")
    name = attachment["name"]
    if not isinstance(name, str) or not _ATTACH_NAME.fullmatch(name) or ".." in name:
        raise Refused("invalid", "Bad attachment name.")
    text = attachment["text"]
    if not isinstance(text, str):
        raise Refused("invalid", "The attachment must be text.")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text.replace("\r\n", "\n").replace("\r", "\n")).strip("\n")
    if not text.strip():
        raise Refused("invalid", "The attachment is empty.")
    data = text.encode("utf-8")
    if len(data) > ATTACHMENT_MAX:
        raise Refused("too_long", f"The attachment is at most {ATTACHMENT_MAX // 1024} KB; this one is {-(-len(data) // 1024)} KB. Nothing was sent.")
    return {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}, data


def read_attachment(root: str, rid: str) -> str | None:
    """The request's attached text, verified against the size and SHA-256 its request records; None when it has none, or when the file is missing, a link,
    or not what was recorded (never guessed at, never shown unverified)."""
    request = _request(root, rid)
    meta = (request or {}).get("attachment")
    if not isinstance(meta, dict):
        return None
    path = os.path.join(_dirs(root, rid), ATTACHMENT_FILE)
    try:
        if os.path.islink(path):
            return None
        with open(path, "rb") as fh:
            data = fh.read(ATTACHMENT_MAX + 1)
    except OSError:
        return None
    if len(data) != meta.get("bytes") or hashlib.sha256(data).hexdigest() != meta.get("sha256"):
        return None
    return data.decode("utf-8")


def clean_envelope(envelope) -> dict:
    """A typed request's fields, or Refused. It carries no lifecycle or recovery of its own: pickups and results bind to the
    request, and all recovery lives in the stores. It grants nothing: review and analysis only, and no effects."""
    keys = {"purpose", "item", "owner", "analysis", "allowed_effects", "authorization", "scrubbed"}
    if not isinstance(envelope, dict) or set(envelope) - {"pull_request"} != keys:
        raise Refused("invalid", "Bad request envelope.")
    if envelope["purpose"] not in ENVELOPE_PURPOSES:
        raise Refused("invalid", "A typed request is for review or analysis only.")
    if envelope["allowed_effects"] != ["none"]:
        raise Refused("invalid", "A typed request allows no effects.")
    if type(envelope["scrubbed"]) is not bool or not isinstance(envelope["authorization"], dict) \
            or set(envelope["authorization"]) != {"kind", "source_note"} or envelope["authorization"]["kind"] != "standing_review":
        raise Refused("invalid", "Bad request envelope.")
    item, pr = envelope["item"], envelope.get("pull_request")
    if pr is not None and (not isinstance(pr, dict) or type(pr.get("number")) is not int
                           or not re.fullmatch(r"[0-9a-f]{40}", str(pr.get("head_sha")))):
        raise Refused("invalid", "A pull request is named by its number and head commit.")    # chain break 18
    if envelope["purpose"] == "review" and item is None and pr is None:
        raise Refused("invalid", "A review names one item or one pull request.")
    if item is not None and (not isinstance(item, dict) or type(item.get("id")) is not int
                             or not _SHA.fullmatch(str(item.get("revision")))):
        raise Refused("invalid", "A typed request binds to an item revision.")
    owner, analysis = envelope["owner"], envelope["analysis"]
    if not isinstance(owner, dict) or not _SHA.fullmatch(str(owner.get("sha256"))) or not isinstance(owner.get("text"), str):
        raise Refused("invalid", "A typed request carries the owner's message and its hash.")
    if not isinstance(analysis, dict) or analysis.get("by") != "master-craftsman" or not isinstance(analysis.get("text"), str):
        raise Refused("invalid", "The analysis must be attributed.")
    if len(json.dumps(envelope, ensure_ascii=False)) > ENVELOPE_MAX:
        raise Refused("too_long", "That item is too long to send whole.")
    return envelope


def review_time(text: str, now: float | None = None) -> str | None:
    """When proof is wanted, as the record keeps it (``20261231T180000Z``), from that form, an ISO time with its zone, or
    ``+30m``, ``+4h``, ``+2d`` from now. None when it is none of these."""
    text = str(text or "").strip()
    ahead = re.fullmatch(r"\+([1-9][0-9]{0,3})([mhd])", text)
    if ahead:
        at = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc) + timedelta(
            **{{"m": "minutes", "h": "hours", "d": "days"}[ahead.group(2)]: int(ahead.group(1))})
    else:
        try:
            at = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", text) \
                else datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") if at.tzinfo else None


def create_request(root: str, *, request_id: str, frm: str, to: str, action: str, conversation_id: str | None = None,
                   topic_id: str | None = None, pointer: dict | None = None, origin: str = "agent",
                   envelope: dict | None = None, attachment: dict | None = None, thread: str | None = None, kind: str | None = None,
                   review_by: str | None = None, review: dict | None = None) -> tuple[dict, bool]:
    """(request, created). The same id with the same content is ``created=False`` and changes nothing; the same id with different content is refused.
    ``attachment`` (``{"name", "text"}``, #756) is kept in its own file, written before the request, and bound to it by its SHA-256.
    ``thread`` is the reference of the work thread the request comes from; it must agree with a thread attachment's name. It is kept beside the content hash, not
    inside it: a Mac sync older than the field rebuilds the hashed content without it, and would otherwise refuse every thread request.
    ``kind`` (KINDS) is kept beside the hash for the same reason: a side that does not know it reads an ask, which has the fewest rights. ``work`` belongs to a
    work thread and is Master Craftsman's to send; recording it here starts nothing and grants nothing (the connection decides).
    ``review_by`` (``review_time``) is when the sender wants proof by. Beside the hash too. It stops and reminds nobody by itself.
    ``review`` (``clean_review``) goes with kind ``review`` and with no other. Unlike the three above it is INSIDE the content hash: the commit is what the result
    is stamped with, so it must not be changeable after the request is written. No sync rebuilds these requests: they are written on the Mac that serves them."""
    if not valid_request_id(request_id):
        raise Refused("invalid", "Bad request id.")
    from .release import refusal
    blocked = refusal(to) or refusal(frm)
    if blocked and not _request(root, request_id):
        raise Refused("invalid", blocked)
    if frm not in ACTORS:
        raise Refused("invalid", "Unknown sender.")
    if to not in RECIPIENTS:
        raise Refused("invalid", "A request can be addressed to " + ", ".join(RECIPIENTS[:-1]) + " or " + RECIPIENTS[-1] + ".")
    if frm == to:
        raise Refused("invalid", "A request cannot be addressed to its sender.")
    if conversation_id is not None and not valid_conversation(conversation_id):
        raise Refused("invalid", "Bad conversation id.")
    if topic_id is not None and not _TID.fullmatch(topic_id):
        raise Refused("invalid", "Bad topic id.")
    if origin not in ORIGINS:
        raise Refused("invalid", "Unknown origin.")
    ptr = None
    if pointer is not None:
        if not isinstance(pointer, dict) or set(pointer) - {"path", "sha256"} or not isinstance(pointer.get("path"), str) \
                or len(pointer["path"]) > 400 or _CTRL.search(pointer["path"]) or (pointer.get("sha256") and not _SHA.fullmatch(str(pointer["sha256"]))):
            raise Refused("invalid", "Bad pointer.")
        ptr = {"path": pointer["path"], **({"sha256": pointer["sha256"]} if pointer.get("sha256") else {})}
    meta, data = clean_attachment(attachment) if attachment is not None else (None, None)
    body = {"v": 1, "request_id": request_id, "from": frm, "to": to, "action": _text(action, ACTION_MAX, "request", multiline=True),
            "conversation_id": conversation_id, "topic_id": topic_id, "pointer": ptr, "origin": origin,
            **({"envelope": clean_envelope(envelope)} if envelope is not None else {}),
            **({"attachment": meta} if meta is not None else {})}
    if (kind == "review") != (review is not None):
        raise Refused("invalid", "A review request names its commit, and only a review request does.")
    if review is not None:
        if to not in REVIEWERS:
            raise Refused("invalid", "A review can be asked of " + " or ".join(REVIEWERS) + " only. Nothing was sent.")
        body["review"] = clean_review(review)
    digest = _digest(body)
    request = {**body, "created_at": _now(), "content_sha256": digest}
    if thread is not None:
        request["thread"] = thread
        if thread_of(request) != thread:
            raise Refused("invalid", "Bad work thread reference.")
    if kind is not None:
        if kind not in KINDS:
            raise Refused("invalid", "A request is an ask, a brief, work or a review.")
        if kind == "work" and (thread is None or frm != "mc"):
            raise Refused("invalid", "Work is asked for by Master Craftsman, on a work thread.")
        if kind == "work" and not work_on():
            raise Refused("work_not_enabled", "Work requests are switched off here. Nothing was sent.")
        if kind != "ask":
            request["kind"] = kind
    if review_by is not None:
        if review_time(review_by) != review_by:
            raise Refused("invalid", "Bad review time.")
        request["review_by"] = review_by
    request = _sealed(request, request_id=request_id, event_id="ask", kind="ask", actor=frm, to=to, at=request["created_at"],
                      words=request["action"], thread=thread_of(request), review_by=review_by)
    folder = _dirs(root, request_id)
    _mkdir(_dirs(root))
    _mkdir(folder)
    if data is not None:                                  # the text first: a request never names an attachment that is not there
        apath = os.path.join(folder, ATTACHMENT_FILE)
        if not _write_new(apath, data):
            try:
                same = not os.path.islink(apath) and open(apath, "rb").read(ATTACHMENT_MAX + 1) == data
            except OSError:
                same = False
            if not same:
                raise Refused("id_reused", "That request id already holds a different attachment. Nothing was changed.")
    path = os.path.join(folder, "request.json")
    if not _write_new(path, json.dumps(request, ensure_ascii=False, sort_keys=True).encode("utf-8")):
        have = _read_json(path)
        if not have or have.get("content_sha256") != digest or (thread is not None and have.get("thread") not in (None, thread)) or (kind is not None and kind_of(have) != kind) or (review_by is not None and have.get("review_by") != review_by):
            raise Refused("id_reused", "That request id already holds a different request. Nothing was changed.")
        if not any(e.get("kind") == "delivery" for e in _events(root, request_id)):          # a previous call wrote the request and failed before its first event: finish that now
            _append_line(os.path.join(folder, "events.jsonl"), json.dumps(
                {"event_id": secrets.token_hex(8), "kind": "delivery", "actor": "ledger", "at": _now(), "state": "queued", "adapter": "pending_file"}))
        return have, False
    _append_line(os.path.join(folder, "events.jsonl"), json.dumps(
        {"event_id": secrets.token_hex(8), "kind": "delivery", "actor": "ledger", "at": _now(), "state": "queued", "adapter": "pending_file"}))
    _mkdir(os.path.join(root, "pending"))
    _append_line(os.path.join(root, "pending", f"{to}.log"), notice(request))        # the hint is written last: the request is already durable
    return request, True


def _request(root: str, rid: str) -> dict | None:
    if not valid_request_id(rid):
        return None
    doc = _read_json(os.path.join(_dirs(root, rid), "request.json"))
    return doc if isinstance(doc, dict) and doc.get("request_id") == rid else None


def _derive(request: dict, events: list[dict]) -> dict:
    stage, closed, waiting = "queued", None, None
    for ev in events:
        k = ev["kind"]
        if k == "receipt" and stage == "queued":
            stage = "acknowledged"
        elif k == "progress" and stage in ("queued", "acknowledged", "working"):
            stage = "working"
        elif k == "result":
            stage, closed = "returned", "result"
        elif k == "needs_you":
            waiting = ev
        elif k == "cancel":
            closed = "cancelled"
    return {"stage": stage, "closed": closed, "needs_you": waiting if closed is None else None}


def _waiting_for_party(request: dict, derived: dict) -> dict | None:
    """For a request to a party nothing can wake: who it waits for and how long (seconds) since it was filed, until the party picks it up.
    A receipt is pickup, not completion; this is only the wait before pickup."""
    if request.get("to") not in NOT_WAKEABLE or derived["closed"] is not None or derived["stage"] != "queued":
        return None
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(request["created_at"].replace("Z", "+00:00"))).total_seconds()
    except (KeyError, TypeError, ValueError):
        age = 0.0
    return {"party": request["to"], "age_s": max(0, int(age))}


def load(root: str, rid: str, *, strict: bool = False) -> dict | None:
    """Strict handoff reads only treat an absent request as unsent."""
    if strict and (not valid_request_id(rid) or os.path.islink(_dirs(root, rid))):
        raise ValueError("invalid handoff request")
    request = _request(root, rid)
    if request is None:
        if strict:
            try:
                os.lstat(os.path.join(_dirs(root, rid), "request.json"))
            except FileNotFoundError:
                return None
            raise ValueError("unreadable handoff request")
        return None
    events = _events(root, rid, strict=True) if strict else _events(root, rid)
    derived = _derive(request, events)
    return {"request": request, "events": events, **derived, "waiting_for_party": _waiting_for_party(request, derived)}


@contextlib.contextmanager
def _request_lock(root: str, rid: str):
    """One writer at a time per request for a read-check-append decision (``once`` rules, an implied receipt): without it two simultaneous writers could both see "no receipt"."""
    folder = _dirs(root, rid)
    fd = os.open(os.path.join(folder, ".lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _event(root: str, rid: str, actor: str, kind: str, extra: dict, *, once: bool = False) -> tuple[dict, bool]:
    if _request(root, rid) is None:
        raise Refused("not_found", "There is no such request.")
    with _request_lock(root, rid):
        return _event_unlocked(root, rid, actor, kind, extra, once=once)


def _event_unlocked(root: str, rid: str, actor: str, kind: str, extra: dict, *, once: bool = False) -> tuple[dict, bool]:
    request = _request(root, rid)
    if request is None:
        raise Refused("not_found", "There is no such request.")
    if actor not in ACTORS:
        raise Refused("invalid", "Unknown actor.")
    events = _events(root, rid)
    if any(e["kind"] == "cancel" for e in events) and kind != "cancel":
        raise Refused("cancelled", "That request was cancelled. Nothing was added.")
    if once:
        for e in events:
            if e["kind"] == kind and e.get("actor") == actor:
                if e.get("content_sha256") == extra.get("content_sha256"):
                    return e, False                                   # the same report again: one entry, no change
                raise Refused("exists", f"This {kind.replace('_', ' ')} is already recorded. Nothing was changed.")
    ev = {"event_id": secrets.token_hex(8), "kind": kind, "actor": actor, "at": _now(), **extra}
    asked = _request(root, rid)
    if asked is not None:
        ev = _sealed(ev, request_id=rid, event_id=ev["event_id"], kind=kind, actor=actor, to=asked["from"], at=ev["at"],
                     words=ev.get("text") or "")
    _append_line(os.path.join(_dirs(root, rid), "events.jsonl"), json.dumps(ev, ensure_ascii=False))
    return ev, True


def receipt(root: str, rid: str, actor: str, *, session_ref: str = "") -> tuple[dict, bool]:
    """The recipient session says it picked the request up. Only the addressed recipient can receipt; once per recipient."""
    request = _request(root, rid)
    if request is not None and actor != request["to"]:
        raise Refused("not_recipient", "Only the agent the request was addressed to can acknowledge it.")
    _guard_owner(root, actor, session_ref, rid)
    ref = _text(session_ref, 200, "session reference", multiline=False) if session_ref else ""
    return _event(root, rid, actor, "receipt", {"native_ref": ref, "content_sha256": hashlib.sha256(b"receipt").hexdigest()}, once=True)


def _report(root: str, rid: str, actor: str, kind: str, text: str, *, once: bool, recipient_only: bool = True, session_ref: str = "") -> tuple[dict, bool]:
    request = _request(root, rid)
    if request is not None and recipient_only and actor != request["to"]:
        raise Refused("not_recipient", "Only the agent the request was addressed to can report on it.")
    _guard_owner(root, actor, session_ref, rid)
    clean = _text(text, TEXT_MAX, "report", multiline=True)
    thread = thread_of(request) if kind == "result" else None      # from the request, never from the reporter
    if request is None:
        return _event(root, rid, actor, kind, {"text": clean}, once=once)                 # raises not_found
    with _request_lock(root, rid):                                                     # the implied receipt and the report are ONE decision: never two receipts, whatever races
        have = _events(root, rid)
        if not any(e["kind"] == "receipt" and e.get("actor") == actor for e in have) and not any(e["kind"] == "cancel" for e in have):
            _event_unlocked(root, rid, actor, "receipt", {"native_ref": _text(session_ref, 200, "session reference", multiline=False) if session_ref else "", "implied": True,
                                                          "content_sha256": hashlib.sha256(b"receipt").hexdigest()}, once=True)   # a report proves pickup: recorded as implied, once
        return _event_unlocked(root, rid, actor, kind, {"text": clean, "content_sha256": hashlib.sha256(clean.encode("utf-8")).hexdigest(),
                                                                **({"thread": thread} if thread else {})}, once=once)


def progress(root: str, rid: str, actor: str, text: str, *, session_ref: str = ""):
    return _report(root, rid, actor, "progress", text, once=False, session_ref=session_ref)


def accept(root: str, rid: str, actor: str, text: str = "", *, by: str | None = None, session_ref: str = ""):
    """The recipient takes the request on, and may say by when the result comes (``review_time``). It is a progress report with a fixed
    first line: every older reader and the Mac's sync carry it as they are, and its writer's seal covers it with the words.
    A receipt is a pickup; only this is acceptance. Refused once a result is there, and a second time: what was promised stays."""
    if by is not None and review_time(by) != by:
        raise Refused("invalid", "That is not a time a result can be promised for.")
    request = _request(root, rid)
    for e in _events(root, rid) if request is not None else ():
        if e.get("actor") == request["to"] and (e["kind"] == "result" or accepted(e) is not None):
            raise Refused("exists", "This request already has its " + ("result." if e["kind"] == "result" else "acceptance. Nothing was changed."))
    line = "Accepted this request" + (f"; result by {by}" if by else "") + "."
    return _report(root, rid, actor, "progress", f"{line}\n{text}".strip(), once=False, session_ref=session_ref)


def accepted(event) -> dict | None:
    """``{"by": time or None}`` when this ledger event is an acceptance, else None."""
    said = ACCEPTED_LINE.fullmatch(str(event.get("text") or "").split("\n", 1)[0].strip()) if event.get("kind") == "progress" else None
    return {"by": review_time(said[1]) if said[1] else None} if said else None


def result(root: str, rid: str, actor: str, text: str, *, session_ref: str = ""):
    """The worker's report. It is not a verification and not an approval. One result per recipient.
    A result for a work thread's request carries that thread's reference."""
    return _report(root, rid, actor, "result", text, once=True, session_ref=session_ref)


def needs_you(root: str, rid: str, actor: str, text: str, *, session_ref: str = ""):
    """A question or blocker for the owner. It stays visible until a result or a cancel closes the request."""
    return _report(root, rid, actor, "needs_you", text, once=False, session_ref=session_ref)


def cancel(root: str, rid: str, actor: str):
    """The sender (or the owner) cancels an unanswered request. It cannot undo work already done."""
    request = _request(root, rid)
    if request is not None and actor not in (request["from"], "robert"):
        raise Refused("not_sender", "Only the sender or the owner can cancel a request.")
    return _event(root, rid, actor, "cancel", {"content_sha256": hashlib.sha256(b"cancel").hexdigest()}, once=True)


DELIVERY_STATES = ("accepted", "refused", "failed", "unknown", "needs_attention")


def record_delivery(root: str, rid: str, *, adapter: str, state: str, attempt_id: str, native_ref: str = "", reason: str = "") -> dict:
    """The connection manager's record of a transport attempt. ``accepted`` means the transport took the notice; it is NOT a receipt and changes no stage
    (only the agent's own receipt does). ``unknown`` means it may or may not have been taken: the manager never resends it blindly."""
    if state not in DELIVERY_STATES:
        raise Refused("invalid", "Unknown delivery state.")
    if _request(root, rid) is None:
        raise Refused("not_found", "There is no such request.")
    ev = {"event_id": secrets.token_hex(8), "kind": "delivery", "actor": "connection", "at": _now(), "state": state, "adapter": _text(adapter, 60, "adapter", multiline=False),
          "attempt_id": _text(attempt_id, 60, "attempt id", multiline=False), "native_ref": _text(native_ref, 200, "reference", multiline=False) if native_ref else "",
          "reason": _text(reason, 200, "reason", multiline=False) if reason else ""}
    _append_line(os.path.join(_dirs(root, rid), "events.jsonl"), json.dumps(ev, ensure_ascii=False))
    return ev


TERMINAL_DELIVERY = ("needs_attention", "failed", "refused")
REASON_MAX = 80


def terminal_failure(doc: dict, teammate: str):
    """The reason the CURRENT attempt of this request ended without an answer, or None. A delivery record of needs_attention, failed or refused is terminal only while nothing
    newer has happened: a later accepted/unknown attempt, or any receipt, progress or result from the teammate, supersedes it (a stale failure never fails a live turn)."""
    terminal = None
    for e in doc.get("events") or []:
        kind = e.get("kind")
        if kind == "delivery":
            terminal = e if e.get("state") in TERMINAL_DELIVERY else None
        elif kind in ("receipt", "progress", "result", "needs-you", "needs_you") and e.get("actor") == teammate:
            terminal = None
    if terminal is None:
        return None
    return (terminal.get("reason") or terminal.get("state") or "agent_failed")[:REASON_MAX]


def _all_ids(root: str) -> list[str]:
    try:
        names = [n for n in os.listdir(_dirs(root)) if _RID.fullmatch(n)]
    except OSError:
        return []
    names.sort(key=lambda n: _mtime(os.path.join(_dirs(root, n), "request.json")), reverse=True)
    return names[:LIST_MAX]


def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


def _order(root: str, doc: dict) -> tuple:
    """Oldest first, with a stable tie-break for requests made in the same second: the request file's own creation time, to the nanosecond."""
    try:
        ns = os.stat(os.path.join(_dirs(root, doc["request"]["request_id"]), "request.json")).st_mtime_ns
    except OSError:
        ns = 0
    return (doc["request"]["created_at"], ns)


def pending(root: str, to: str) -> list[dict]:
    """Requests addressed to ``to`` that it has not acknowledged and that are not closed, oldest first."""
    out = []
    for rid in _all_ids(root):
        doc = load(root, rid)
        if doc and doc["request"]["to"] == to and doc["closed"] is None and doc["stage"] == "queued":
            out.append(doc)
    out.sort(key=lambda d: _order(root, d))
    return out


def open_typed(root: str, to: str, *, within_s: int = 24 * 3600) -> list[dict]:
    """Typed requests to ``to`` still open and recent. The age limit is so one a builder never closed can't block it for ever."""
    now, out = datetime.now(timezone.utc), []
    for rid in _all_ids(root):
        doc = load(root, rid)
        if not doc or doc["request"]["to"] != to or doc["closed"] is not None or not doc["request"].get("envelope"):
            continue
        try:
            age = (now - datetime.fromisoformat(doc["request"]["created_at"].replace("Z", "+00:00"))).total_seconds()
        except (TypeError, ValueError):
            age = 0
        if age <= within_s:
            out.append(doc)
    return out


def sent_by(root: str, frm: str, *, changed_since: float | None = None) -> list[dict]:
    """Requests ``frm`` sent, newest first (at most LIST_MAX by request time). With ``changed_since`` (a Unix time), only
    those whose event log changed since then: nothing older can hold a new result. MC reads this at the start of each
    turn to report its finished handoffs (#585); files only, no model."""
    out = []
    for rid in _all_ids(root):
        if changed_since is not None and _mtime(os.path.join(_dirs(root, rid), "events.jsonl")) < changed_since:
            continue
        doc = load(root, rid)
        if doc and doc["request"].get("from") == frm:
            out.append(doc)
    return out


def for_conversation(root: str, conversation_id: str) -> list[dict]:
    """Every request tied to a conversation, oldest first (the portal reads this to show waiting, picked up, and results)."""
    if not valid_conversation(conversation_id):
        return []
    out = []
    for rid in _all_ids(root):
        doc = load(root, rid)
        if doc and doc["request"].get("conversation_id") == conversation_id:
            out.append(doc)
    out.sort(key=lambda d: _order(root, d))
    return out


def connection_owner(root: str, agent: str) -> dict | None:
    """The managed session that currently OWNS this agent's connection (its manager holds the lease), or None. Used to keep two real sessions from acting on the same
    request: while a managed connection is live, only that session may acknowledge or answer as this agent. ``session_id`` is ON_DEMAND when the connection keeps no
    standing session; ``active`` is ``{"session_id", "request_id"}`` while a session started for one request is running, else None."""
    import fcntl
    folder = os.path.join(root, "connection", agent)
    lock = os.path.join(folder, "lease.lock")
    try:
        if os.path.islink(folder) or os.path.islink(lock):
            return None
        fd = os.open(lock, os.O_RDWR)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            held = True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            held = False
    finally:
        os.close(fd)
    if not held:
        return None
    doc = _read_json(os.path.join(folder, "lease.json")) or {}
    active = doc.get("active")
    return {"session_id": doc.get("session_id"), "provider": doc.get("provider"), "pid": doc.get("pid"), "active": active if isinstance(active, dict) else None}


def _guard_owner(root: str, actor: str, session_ref: str, rid: str) -> None:
    """Refuse a write as ``actor`` from any session other than the managed one while a managed connection holds the lease. A session started for one request
    (specs/mm13-path2.md section 6) may write on that request only, and while it runs nobody else may."""
    if actor not in RECIPIENTS:
        return
    owner = connection_owner(root, actor)
    if owner is None:
        return
    active = owner["active"]
    allowed = active.get("session_id") if active and active.get("request_id") == rid else owner.get("session_id")
    if session_ref != allowed or allowed in (None, "", ON_DEMAND):
        raise Refused("owned_by_managed_session", f"{actor} is connected through a managed session ({owner.get('provider')}, session {allowed}). "
                      "Only that session can acknowledge or answer as this agent; a second session would be a second writer.")


def arm(root: str, actor: str) -> None:
    """A watcher says "a session is listening for ``actor``" (model-free). Only a touch; the file holds nothing."""
    if actor not in RECIPIENTS:
        raise Refused("invalid", "Only claude-code, codex or grok-build can arm a listener.")
    _mkdir(os.path.join(root, "pending"))
    path = os.path.join(root, "pending", f"{actor}.armed")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.utime(fd, None)
    finally:
        os.close(fd)


def unarm(root: str, actor: str) -> None:
    """Remove the "a session is listening" marker (the connection is blocked, offline or on the wrong session)."""
    if actor not in RECIPIENTS:
        return
    path = os.path.join(root, "pending", f"{actor}.armed")
    try:
        if not os.path.islink(path):
            os.unlink(path)
    except FileNotFoundError:
        pass


def armed_age(root: str, actor: str) -> float | None:
    """Seconds since that listener last said it was there, or None when it never has."""
    if actor not in RECIPIENTS:
        return None
    path = os.path.join(root, "pending", f"{actor}.armed")
    try:
        return max(0.0, time.time() - os.stat(path).st_mtime)
    except OSError:
        return None
