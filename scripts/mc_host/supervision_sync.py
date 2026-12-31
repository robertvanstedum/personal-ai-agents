#!/usr/bin/env python3
"""One sync of build supervision between this Mac and production (#365). launchd runs it every 30 s
(scripts/mc_host/install_supervision_sync.sh); outbound HTTPS only, so the Mac opens no port.

  up:   stop lines and decision asks that agents filed with scripts/agents/stop.py (~/.minimoi/supervision/outbox),
        and the agents' exchanges in the request ledgers (asks and replies between MC, Claude Code, Codex and Grok),
        so MC on production can read them; each ledger entry is sent once. Then the relay (OPS-2026-10-27): the agents'
        replies to the requests Robert put to them through MC on production, each once, and which agents are listening.
        Then (#778, production's sync only) each connection manager's new alerts and its current health.
        And, on both syncs, the copy of the agents' notes to Master Craftsman (notes_up; specs/mm13-path2.md section 17).
  down: Robert's answers to those decisions (with their receipts) and MC's fixed nudges, into each session's inbox,
        where a waiting `stop.py wait` picks them up and wakes its agent; and Robert's requests to the agents from
        production, each created in the shared ledger with the same id and content; and Master Craftsman's
        acknowledgements of connection alerts, into alerts-ack.jsonl (#778); then acknowledged.

Its token is in the login Keychain (service minimoi_supervision, account sync_token); production keeps only its
SHA-256. The token can report, ask and relay, never answer. Stdlib only (it runs outside any checkout, so the ledger's
own create is mirrored here, byte for byte); never prints the token.
"""
from datetime import datetime, timezone
import fcntl
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import urllib.request

ENDPOINT = os.environ.get("MINIMOI_SUPERVISION_URL", "https://minimoi.ai/internal/supervision/v1/worker")
ALLOWED = ("https://minimoi.ai/internal/supervision/v1/worker", "https://dev.minimoi.ai/internal/supervision/v1/worker")
ACCOUNT = os.environ.get("MINIMOI_SUPERVISION_KEYCHAIN_ACCOUNT", "sync_token")     # another environment has its own token
# Dev's sync (install_supervision_sync_dev.sh) relays only Robert's requests and their replies: stop lines, decision asks
# and the agents' other exchanges stay with production.
RELAY_ONLY = os.environ.get("MINIMOI_SUPERVISION_RELAY_ONLY") == "1"
# #778 on staging: a relay-only sync may still carry the connection managers' alerts and health up and Master
# Craftsman's acknowledgements down, so the first-line path can be tried before production (the owner, 4 Dec).
CONNECTIONS = not RELAY_ONLY or os.environ.get("MINIMOI_SUPERVISION_CONNECTIONS") == "1"
# Central information flow, step A (INIT-2026-0038, spec v0.2): a relay-only sync may carry the agents' exchanges too,
# and a sync told so carries each one whole. A host must hold migration 005 before its sync is told "whole": the older
# door refuses a report with a text over 600 characters, and with it everything else in that report.
EXCHANGES = not RELAY_ONLY or os.environ.get("MINIMOI_SUPERVISION_EXCHANGES") == "1"
WHOLE = os.environ.get("MINIMOI_SUPERVISION_EXCHANGE_TEXT") == "whole"
# Pillar 2 cube, slices 1 and 2b: carry each exchange's seal, its writer's signature, and when an ask wants proof by. Only with "whole", and only to a host whose
# door knows it: an older door refuses the report.
SEALS = WHOLE and os.environ.get("MINIMOI_SUPERVISION_SEALS") == "1"
ROOT = Path(os.environ.get("MINIMOI_SUPERVISION_DIR") or Path.home() / ".minimoi" / "supervision")
LEDGER = Path(os.environ.get("MINIMOI_AGENT_REQUESTS_DIR") or Path.home() / "minimoi-staging/data/guild/agent_requests")
CODEX_LEDGER = os.environ.get("MINIMOI_DEV_CODEX_LEDGER")
if CODEX_LEDGER:
    split = Path(CODEX_LEDGER)
    if (not RELAY_ONLY or ENDPOINT != ALLOWED[1] or not split.is_absolute() or not split.is_dir()
            or not (split / ".dev-codex-only").is_file() or split.resolve() != split or split == LEDGER.resolve() or not (split / "connection/codex/identity.json").is_file()):
        raise ValueError("invalid Dev Codex ledger")


# Staging's Grok has a ledger of its own too: production's sync reads the shared one and must not see Grok there.
GROK_LEDGER = os.environ.get("MINIMOI_DEV_GROK_LEDGER")
GROK_BROKEN = False
if GROK_LEDGER:
    own = Path(GROK_LEDGER)
    if (not RELAY_ONLY or ENDPOINT != ALLOWED[1] or not own.is_absolute() or not own.is_dir()
            or not (own / ".dev-grok-only").is_file() or own.resolve() != own or own == LEDGER.resolve()):
        # Only Grok stops: the other agents' relay carries on, and Grok's requests wait on the server.
        print("supervision sync: the Dev Grok ledger is not usable; Grok's requests are left waiting", file=sys.stderr)
        GROK_LEDGER, GROK_BROKEN = None, True


def agent_root(agent):
    if agent == "codex" and CODEX_LEDGER:
        return Path(CODEX_LEDGER)
    return Path(GROK_LEDGER) if agent == "grok" and GROK_LEDGER else LEDGER


# The MC worker's own ledger (core/agent_requests/direct_contact.Outbox): read for the mirror too.
WORKER_LEDGER = Path(os.environ.get("MINIMOI_MC_WORKER_LEDGER_DIR")
                     or Path.home() / "minimoi-runtime/mc-prod-worker/outbox/direct-targets-v1")
# The same list as core/agent_requests/ledger.RELAYED_ORIGINS: whose words a pulled request carries.
RELAYED_ORIGINS = ("owner_message_via_mc", "mc_own_words", "mc_next_step")
# Whom production's record of exchanges knows (core/supervision/store.EXCHANGE_ACTORS). It refuses a whole report for one
# other name, and with it every later step of the pass, so an exchange with anyone else stays on this Mac.
EXCHANGE_ACTORS = ("mc", "claude-code", "codex", "grok", "robert")
REPLY_KINDS = ("receipt", "progress", "result", "needs_you", "cancel")
WINDOW_S = 7 * 86400          # only requests touched in the last week are read
MAX_EXCHANGES = 50
EXCHANGE_TEXT_MAX = 64000     # characters of one exchange a host keeps (core/supervision/store.EXCHANGE_TEXT_MAX)
EXCHANGE_BYTES = 150000       # one report of whole exchanges stays well under the door's 256 KiB body bound
# The relay, as production checks it (core/supervision/relay.py).
RECIPIENTS = ("claude-code", "codex", "grok", "grok-build")
RELAY_ACTORS = ("mc", "claude-code", "codex", "grok", "grok-build")
# Room handoffs travel on their own route. grok-build is not ordinary work-thread selection.
ROOM_HANDOFF_ORIGIN = "owner_handoff_from_room"
ROOM_HANDOFF_RECIPIENTS = ("claude-code", "codex", "grok-build")
LISTENERS = tuple(dict.fromkeys(RECIPIENTS + ("grok-build",)))
TEXT_KINDS = ("progress", "result", "needs_you")
TEXT_MAX = 16 * 1024
ACTION_MAX = 4000
ATTACHMENT_MAX = 64 * 1024    # #756: one attached text, as core/agent_requests/ledger.ATTACHMENT_MAX; kept in attachment.txt beside request.json
ATTACHMENT_FILE = "attachment.txt"
_ATTACH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,119}$")
MAX_RELAY_EVENTS, MAX_PULL = 20, 20
READ_MAX = 262144             # one answer read from production; its pull stays under core/supervision/relay.PULL_BYTES
LISTENING_S = 120
RELAY_BYTES = 196608          # one relay report stays well under production's 256 KiB body bound
_RID = re.compile(r"^r-[0-9a-f]{20,40}$")
_CID = re.compile(r"^(shop-floor-thread|c-[0-9a-f]{8,32})$")
_EID = re.compile(r"^[0-9a-f]{8,40}$")
_THREAD = re.compile(r"T-[0-9a-f]{8}")       # a work thread's reference, as core/agent_requests/ledger.valid_thread
KINDS = ("ask", "brief", "work")
_THREAD_ATTACHMENT = re.compile(r"thread-(T-[0-9a-f]{8})-to-\d+\.txt")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MOMENT = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_SEAL = re.compile(r"^s1\.[A-Za-z0-9_-]{1,300}\.[A-Za-z0-9_-]{86}$")      # as core/supervision/store.SEAL
# #778: the connection managers' alerts and health (core/agent_requests/connection.py), up to Master Craftsman on
# production, which tells the owner first; its acknowledgement comes down into alerts-ack.jsonl, so the Mac's own
# 5-minute Telegram stands down. As production checks them (core/supervision/store.py, clean_connection_*).
CONNECTED = ("claude-code", "codex")          # the agents with a connection manager (core/agent_requests/ledger.CONNECTED)
CONNECTION_STATES = ("offline", "idle", "busy", "unknown", "failing")
HEALTH_STATES = ("ok", "busy", "failing", "held", "attention", "offline", "unknown")
MAX_CONNECTION_ALERTS = 20
MAX_CONNECTION_ACKS = 50
CONNECTION_TEXT_MAX = 600
CONNECTION_WINDOW_S = 3600    # an alert older than this is not sent up: the Mac's own backstop has long had it
ALERTS_TAIL = 256 * 1024      # as the manager reads its own alerts.jsonl
_ALERT_ID = re.compile(r"^[0-9a-f]{12}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


# The note register (core/mc_notes/register.py) as this Mac writes it, and how it travels (core/mc_notes/mirror.py takes it).
NOTES = Path(os.path.expanduser(os.environ.get("MINIMOI_MC_NOTES_DIR") or "~/minimoi-staging/data/guild/mc-notes"))
_NOTES_NAME = re.compile(r"^notes-\d{4}-(0[1-9]|1[0-2])-mac\.jsonl$")
NOTES_BYTES = 96 * 1024       # note lines in one call: escaped inside JSON they stay under production's 256 KiB body bound
NOTES_EVERY_S = 300           # with nothing new, and after a failure: the copy's "last compared" time stays recent


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("supervision_redirect_refused")


def token():
    value = subprocess.run(["security", "find-generic-password", "-s", "minimoi_supervision", "-a", ACCOUNT, "-w"],
                           capture_output=True, text=True, timeout=10).stdout.strip()
    if not 32 <= len(value) <= 256:
        sys.exit("supervision sync: no token in the Keychain (run install_supervision_sync.sh)")
    return value


def _body(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def call(body, secret):
    if ENDPOINT not in ALLOWED:
        raise RuntimeError("supervision_endpoint_invalid")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request(ENDPOINT, data=_body(body), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + secret,
                                          "User-Agent": "MiniMoi-supervision-sync/1"})
    with opener.open(req, timeout=20) as r:
        return json.loads(r.read(READ_MAX))


def _pending(kind, limit):
    folder = ROOT / "outbox" / kind
    return sorted(folder.glob("*.json"))[:limit] if folder.is_dir() else []


def _publish(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:                 # on disk before it replaces the old copy
        fh.write(json.dumps(value, sort_keys=True, ensure_ascii=False))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _epoch(stamp):
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _entry(text, req=None, req_dir=None, seal=None):
    """The words of one exchange as this sync carries them. Cut to 600 characters unless told "whole"; whole, it also
    says how long the original is and its SHA-256, the request's own links, and ``cut`` when what travels is not
    exactly the original (longer than a host keeps, or holding a character the door refuses)."""
    text = text if isinstance(text, str) else ""
    if not WHOLE:
        return {"text": text[:600]}
    sent = _CTRL.sub("\ufffd", text).encode("utf-8", "replace").decode("utf-8")[:EXCHANGE_TEXT_MAX]
    out = {"text": sent, "chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
           "cut": sent != text}
    rel = {}
    if req is not None:
        if isinstance(req.get("thread"), str) and _THREAD.fullmatch(req["thread"]):
            rel["thread"] = req["thread"]
        if isinstance(req.get("conversation_id"), str) and _CID.match(req["conversation_id"]):
            rel["conversation"] = req["conversation_id"]
        if req.get("origin") in RELAYED_ORIGINS:
            rel["origin"] = req["origin"]
        if SEALS and isinstance(req.get("review_by"), str) and _MOMENT.match(req["review_by"]):
            rel["review_by"] = req["review_by"]
        try:
            attached = req_dir / ATTACHMENT_FILE
            if not attached.is_symlink() and attached.is_file():
                rel["attachment_bytes"] = attached.stat().st_size     # the attached text itself stays on this Mac
        except OSError:
            pass
    if SEALS and isinstance(seal, str) and _SEAL.match(seal):
        rel["seal"] = seal
    if rel:
        out["rel"] = rel
    return out


def exchanges(sent_keys, now):
    """New ledger entries from both ledgers (the shared one, then the MC worker's), oldest first: each request's ask,
    then the recipient's replies; a request in both is read once. Never more than MAX_EXCHANGES per sync, nor more
    than EXCHANGE_BYTES of them; a damaged file is skipped, never guessed at. So is an exchange with a party
    production does not record."""
    found, seen = [], set()
    for ledger in (LEDGER, WORKER_LEDGER):
        folder = ledger / "requests"
        if not folder.is_dir():
            continue
        for req_dir in folder.iterdir():
            try:
                if req_dir.is_symlink() or not req_dir.is_dir() or now - req_dir.stat().st_mtime > WINDOW_S:
                    continue
                req = json.loads((req_dir / "request.json").read_text())
                rid, frm, to = req["request_id"], req["from"], req["to"]
                if rid in seen:
                    continue
                seen.add(rid)
                if frm not in EXCHANGE_ACTORS or to not in EXCHANGE_ACTORS:
                    continue
                if f"{rid}:ask" not in sent_keys:
                    found.append({"request_id": rid, "event_id": "ask", "kind": "ask", "actor": frm, "to": to,
                                  "at": _epoch(req["created_at"]), **_entry(req.get("action"), req, req_dir, req.get("seal"))})
                for ev in _events(req_dir):
                    if ev.get("kind") in REPLY_KINDS and ev.get("actor") in EXCHANGE_ACTORS and f"{rid}:{ev.get('event_id')}" not in sent_keys:
                        found.append({"request_id": rid, "event_id": ev["event_id"], "kind": ev["kind"],
                                      "actor": ev.get("actor"), "to": frm, "at": _epoch(ev["at"]),
                                      **_entry(ev.get("text"), seal=ev.get("seal"))})
            except (OSError, KeyError, ValueError, TypeError):
                continue
    out, size = [], 0
    for e in sorted(found, key=lambda e: e["at"])[:MAX_EXCHANGES]:
        size += len(json.dumps(e))
        if out and size > EXCHANGE_BYTES:
            break                                  # the rest goes with the next pass, in order
        out.append(e)
    return out


def _events(req_dir):
    out = []
    path = req_dir / "events.jsonl"
    if path.is_symlink() or not path.exists():
        return out
    for line in path.read_text().split("\n"):    # not splitlines(): a reply may hold U+2028, which is not a line end
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _keys(name):
    try:
        return set(json.loads((ROOT / name).read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def _remember(name, have, new, keep=5000):
    if new - have:
        _publish(ROOT / name, sorted(have | new)[-keep:])


SENT_FILE = "exchanges-sent-whole.json" if WHOLE else "exchanges-sent.json"   # whole: each goes once more, whole


def _sent_keys():
    return _keys(SENT_FILE)


# ── the relay: the ledger's own create, mirrored (core/agent_requests/ledger.create_request) ─────────────────────
def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dir(path):
    if path.is_symlink():
        raise OSError("ledger folder is a link")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError("ledger folder is not a folder")


def _append(path, line):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, (line + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(path, data):
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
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


def _delivery():
    return json.dumps({"event_id": secrets.token_hex(8), "kind": "delivery", "actor": "ledger", "at": _now(),
                       "state": "queued", "adapter": "pending_file"})


def create_relayed(root, r):
    """Create one request pulled from production in the ledger at ``root`` with the same id and content, exactly as
    ``create_request(frm="mc")`` writes it, with the origin the pull names (none named: the owner's message): the request file once, its first delivery
    event, then the recipient's wake hint. True when it is there with that content (new or already); False when the
    pull does not check out (bad fields, or content that does not match production's hash) or the id holds another
    request. Raises OSError when the disk refuses, so it is neither acked nor remembered."""
    try:
        rid, to, action, cid = r["request_id"], r["to"], r["action"], r["conversation_id"]
        digest, created_at = r["content_sha256"], r["created_at"]
    except (KeyError, TypeError):
        return False
    origin = r.get("origin", RELAYED_ORIGINS[0]) if isinstance(r, dict) else None
    room = origin == ROOM_HANDOFF_ORIGIN
    allowed = ROOM_HANDOFF_RECIPIENTS if room else RECIPIENTS
    sender = "robert" if room else "mc"
    if room and r.get("from") not in (None, "robert"):
        return False
    if (type(rid) is not str or not _RID.match(rid) or to not in allowed or type(action) is not str
            or not action.strip() or len(action) > ACTION_MAX or action != action.strip() or "\r" in action
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", action)
            or not (cid is None or (type(cid) is str and _CID.match(cid)))):
        return False
    if not room and origin not in RELAYED_ORIGINS:
        return False
    if room and origin != ROOM_HANDOFF_ORIGIN:
        return False
    body = {"v": 1, "request_id": rid, "from": sender, "to": to, "action": action, "conversation_id": cid,
            "topic_id": None, "pointer": None, "origin": origin}
    envelope = r.get("envelope")
    if envelope is not None:                                  # a typed request: review or analysis only, never a build
        if (type(envelope) is not dict or envelope.get("purpose") not in ("review", "analysis")
                or envelope.get("allowed_effects") != ["none"] or type(envelope.get("scrubbed")) is not bool
                or not isinstance(envelope.get("authorization"), dict) or envelope["authorization"].get("kind") != "standing_review"):
            return False
        body["envelope"] = envelope
    data = None
    meta = r.get("attachment")
    if meta is not None:                                      # #756: the attached text, checked against its size and SHA-256 before anything is written
        if (type(meta) is not dict or set(meta) != {"name", "bytes", "sha256"} or type(meta["name"]) is not str
                or not _ATTACH_NAME.match(meta["name"]) or ".." in meta["name"] or type(meta["bytes"]) is not int
                or not 0 < meta["bytes"] <= ATTACHMENT_MAX or type(meta["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", meta["sha256"])
                or type(r.get("attachment_b64")) is not str):
            return False
        try:
            data = base64.b64decode(r["attachment_b64"], validate=True)
        except (binascii.Error, ValueError):
            return False
        if len(data) != meta["bytes"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
            return False
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        body["attachment"] = meta
    if hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() != digest:
        return False
    try:
        _epoch(created_at)
    except (TypeError, ValueError):
        created_at = _now()
    request = {**body, "created_at": created_at, "content_sha256": digest}
    thread = r.get("thread")
    if thread is not None:                                    # the work thread it comes from: beside the hash, as the ledger keeps it, so checked here
        named = _THREAD_ATTACHMENT.fullmatch(meta["name"]) if meta is not None else None
        if type(thread) is not str or not _THREAD.fullmatch(thread) or (named and named.group(1) != thread):
            return False
        request["thread"] = thread
    kind = r.get("kind")
    if kind is not None:                                      # what it asks for (core/agent_requests/ledger.KINDS): work belongs to a work thread
        if type(kind) is not str or kind not in KINDS or (kind == "work" and thread is None):
            return False
        if kind != "ask":
            request["kind"] = kind
    folder = root / "requests" / rid
    _dir(root / "requests")
    _dir(folder)
    if data is not None:                                      # the text first: a request never names an attachment that is not there
        apath = folder / ATTACHMENT_FILE
        if not _write_new(apath, data):
            try:
                if apath.is_symlink() or apath.read_bytes() != data:
                    return False
            except OSError:
                return False
    path = folder / "request.json"
    if not _write_new(path, json.dumps(request, ensure_ascii=False, sort_keys=True).encode("utf-8")):
        try:
            have = json.loads(path.read_text())
        except (OSError, ValueError):
            return False
        if have.get("content_sha256") != digest:
            return False
        if not any(e.get("kind") == "delivery" for e in _events(folder)):
            _append(folder / "events.jsonl", _delivery())
        return True
    _append(folder / "events.jsonl", _delivery())
    _dir(root / "pending")
    _append(root / "pending" / f"{to}.log",
            f"REQUEST {rid} from {sender} to {to}{f' · work thread {thread}' if thread else ''}"
            + (" · owner handoff from a Rooms meeting"
               if room else " · agent-authored, not a message or approval from Robert")
            + f" · read it with the helper: scripts/agent_requests.py show {rid}")
    return True


def listeners(now):
    """Seconds since each agent's watcher last said it was listening in the shared ledger, for those seen lately."""
    out = {}
    for agent in LISTENERS:
        if agent == "grok" and GROK_BROKEN:
            continue
        try:
            age = max(0.0, now - (agent_root(agent) / "pending" / f"{agent}.armed").stat().st_mtime)
        except OSError:
            continue
        if age <= LISTENING_S:
            out[agent] = round(age, 1)
    return out


def relay_events(relayed, sent):
    """The agents' replies to relayed requests, not yet sent, oldest first, as production checks them. A reply that
    production would refuse whatever happens (too long, a damaged line) is returned in ``skip`` and never sent."""
    found, skip = [], set()
    for rid in sorted(relayed):
        if not _RID.fullmatch(rid):
            continue
        folder = LEDGER / "requests" / rid
        if CODEX_LEDGER and (agent_root("codex") / "requests" / rid).is_dir():
            folder = agent_root("codex") / "requests" / rid
        if GROK_LEDGER and (agent_root("grok") / "requests" / rid).is_dir():
            folder = agent_root("grok") / "requests" / rid
        if not _RID.match(rid) or folder.is_symlink() or not folder.is_dir():
            continue
        for ev in _events(folder):
            eid, kind = ev.get("event_id"), ev.get("kind")
            if kind not in REPLY_KINDS or type(eid) is not str or not _EID.match(eid) or f"{rid}:{eid}" in sent:
                continue
            text = ev.get("text") or "" if kind in TEXT_KINDS else ""
            if (ev.get("actor") not in RELAY_ACTORS or type(text) is not str or len(text) > TEXT_MAX
                    or _CTRL.search(text) or (kind in TEXT_KINDS and not text.strip())):
                skip.add(f"{rid}:{eid}")
                continue
            found.append((ev.get("at") or "", {"request_id": rid, "event_id": eid, "kind": kind,
                                               "actor": ev["actor"], **({"text": text} if text else {})}))
    found.sort(key=lambda x: x[0])
    return [e for _, e in found], skip


def _failed(what, exc):
    """One line for the log, with the time: a pull that waits on this Mac is traced to the call that failed."""
    code = getattr(exc, "code", None)
    print(f"{_now()} supervision sync{what} failed: {type(exc).__name__}" + (f" {code}" if code else ""), file=sys.stderr)


def relay_up(secret, now):
    """The agents' replies to Robert's relayed requests, packed under RELAY_BYTES (always at least one), and which
    agents are listening. A reply production refused for want of its relay marker is tried again next time."""
    relayed = _keys("relayed.json") | _keys("relay-pending.json")       # an ack still pending counts: see down()
    sent = _keys("relay-sent.json")
    events, skip = relay_events(relayed, sent)
    ages = listeners(now)
    _remember("relay-sent.json", sent, skip)
    if not events and not ages:
        return {}
    body = {"phase": "report", "relay_events": [], "listeners": ages}
    for e in events[:MAX_RELAY_EVENTS]:
        if body["relay_events"] and len(_body(body)) + len(_body(e)) + 2 > RELAY_BYTES:
            break
        body["relay_events"].append(e)
    answer = call(body, secret)
    done = {o["key"] for o in answer.get("relay_events", []) if isinstance(o, dict) and isinstance(o.get("key"), str)
            and (o.get("state") in ("applied", "duplicate")
                 or (o.get("state") == "refused" and o.get("code") not in ("not_relayed", "relay_off")))}
    _remember("relay-sent.json", sent | skip, done)
    return {"relay_events": answer.get("relay_events", []), "listeners": answer.get("listeners", [])}


# ── connection health (#778) ──────────────────────────────────────────────────────────────────────────────────────
def _line(value, n=CONNECTION_TEXT_MAX):
    """One line of plain text as production takes it: control characters and runs of space become one space."""
    return " ".join(_CTRL.sub(" ", value).split())[:n] if isinstance(value, str) else ""


def _iso(value):
    return value if isinstance(value, str) and _ISO.match(value) else None


def _count(value, top=999999):
    return value if type(value) is int and 0 <= value <= top else None


def waiting(agent, now):
    """Requests to ``agent`` in the shared ledger that it has not acknowledged and that are not closed (the ledger's
    own ``pending``), among those touched in the last week, as the exchanges mirror reads them."""
    folder, n = agent_root(agent) / "requests", 0
    if not folder.is_dir():
        return 0
    for req_dir in folder.iterdir():
        try:
            if req_dir.is_symlink() or not req_dir.is_dir() or now - req_dir.stat().st_mtime > WINDOW_S:
                continue
            if json.loads((req_dir / "request.json").read_text()).get("to") != agent:
                continue
            if not {e.get("kind") for e in _events(req_dir)} & {"receipt", "progress", "result", "cancel"}:
                n += 1
        except (OSError, ValueError, AttributeError):
            continue
    return n


def connection_status(agent, now):
    """The agent's status.json, as much of it as production mirrors (its state, health, restarts) and how many
    requests wait for it; None when there is none or it cannot be read."""
    path = agent_root(agent) / "connection" / agent / "status.json"
    try:
        if path.is_symlink():
            return None
        with open(path, "rb") as fh:
            raw = fh.read(64 * 1024 + 1)
        doc = json.loads(raw.decode("utf-8")) if len(raw) <= 64 * 1024 else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict):
        return None
    h = doc.get("health") if isinstance(doc.get("health"), dict) else None
    health = None
    if h is not None and h.get("status") in HEALTH_STATES:
        s = h.get("sign_in") if isinstance(h.get("sign_in"), dict) else None
        health = {"status": h["status"], "reason": _line(h.get("reason")), "since": _iso(h.get("since")),
                  "failed_turns": _count(h.get("failed_turns")),
                  "sign_in": None if s is None or type(s.get("ok")) is not bool else
                  {"ok": s["ok"], "reason": _line(s.get("reason"), 60), "at": _iso(s.get("at"))}}
    return {"state": doc.get("state") if doc.get("state") in CONNECTION_STATES else "unknown",
            "probe_state": doc.get("probe_state") if doc.get("probe_state") in CONNECTION_STATES else "unknown",
            "updated_at": _iso(doc.get("updated_at")), "health": health,
            "restart_attempts": _count(doc.get("restart_attempts")) or 0,
            "last_restart_error": _line(doc.get("last_restart_error"), 160), "waiting": waiting(agent, now)}


def connection_alerts(agent, sent, now):
    """The agent's alerts (a change to or from failing) not yet sent, from the end of its alerts.jsonl, within the last
    CONNECTION_WINDOW_S. A damaged line is skipped, never guessed at."""
    path = agent_root(agent) / "connection" / agent / "alerts.jsonl"
    try:
        if path.is_symlink():
            return []
        with open(path, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - ALERTS_TAIL))
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if (not isinstance(rec, dict) or rec.get("status") not in ("failing", "recovered")
                or type(rec.get("alert_id")) is not str or not _ALERT_ID.match(rec["alert_id"])
                or type(rec.get("at")) not in (int, float) or not 1.6e9 < rec["at"] < 4e9 or now - rec["at"] > CONNECTION_WINDOW_S
                or f"{agent}:{rec['alert_id']}:{rec['status']}" in sent):
            continue
        out.append({"agent": agent, "alert_id": rec["alert_id"], "status": rec["status"], "reason": _line(rec.get("reason")),
                    "text": _line(rec.get("text")), "at": float(rec["at"]), "since": _iso(rec.get("since")),
                    "sent": rec["sent"] if isinstance(rec.get("sent"), str) and re.fullmatch(r"[a-z_]{1,20}", rec["sent"]) else ""})
    return out


def connection_up(secret, now):
    """Each connected agent's new alerts and its current health, up to production: its own call, its own sent keys
    (connection-sent.json, marked only for the alerts the answer took), packed under RELAY_BYTES. Production's sync
    only, unless a relay-only (staging) sync is given MINIMOI_SUPERVISION_CONNECTIONS=1."""
    if not CONNECTIONS:
        return {}
    sent = _keys("connection-sent.json")
    alerts, status = [], {}
    for agent in CONNECTED:
        if CODEX_LEDGER and agent != "codex":
            continue
        folder = agent_root(agent) / "connection" / agent
        if folder.is_symlink() or not folder.is_dir():
            continue
        doc = connection_status(agent, now)
        if doc is not None:
            status[agent] = doc
        alerts += connection_alerts(agent, sent, now)
    if not alerts and not status:
        return {}
    alerts.sort(key=lambda a: a["at"])                     # a failure before its recovery
    body = {"phase": "report", "connection_alerts": [], "connection_status": status}
    for a in alerts[:MAX_CONNECTION_ALERTS]:
        if body["connection_alerts"] and len(_body(body)) + len(_body(a)) + 2 > RELAY_BYTES:
            break
        body["connection_alerts"].append(a)
    answer = call(body, secret)
    offered = {f"{a['agent']}:{a['alert_id']}:{a['status']}" for a in body["connection_alerts"]}
    took = {k for k in answer.get("connection_alerts", []) if isinstance(k, str)} & offered
    _remember("connection-sent.json", sent, took, keep=2000)
    return {"connection_alerts": sorted(took)} if took else {}


def acknowledge_alert(root, agent, alert_id, by="mc"):
    """core/agent_requests/connection.acknowledge_alert, mirrored byte for byte (this script cannot import it): one
    line in connection/<agent>/alerts-ack.jsonl, fsynced; the manager's backstop then never sends that alert."""
    if agent not in CONNECTED or not isinstance(alert_id, str) or not re.fullmatch(r"[0-9a-f]{12}", alert_id) or by not in ("mc", "owner"):
        raise ValueError("an alert is acknowledged by its id, for claude-code or codex, by mc or the owner")
    folder = os.path.join(root, "connection", agent)
    line = json.dumps({"alert_id": alert_id, "by": by, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, sort_keys=True)
    fd = os.open(os.path.join(folder, "alerts-ack.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (line + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def connection_acks(items):
    """Master Craftsman's acknowledgements from the pull, each written once into its agent's alerts-ack.jsonl and
    recorded as "ack pending" (connection-ack-pending.json) BEFORE production is told. -> the keys to acknowledge."""
    pending, done, made = _keys("connection-ack-pending.json"), _keys("connection-acked.json"), set()
    for a in (items if isinstance(items, list) else [])[:MAX_CONNECTION_ACKS]:
        if not (isinstance(a, dict) and a.get("agent") in CONNECTED and type(a.get("alert_id")) is str
                and _ALERT_ID.match(a["alert_id"])):
            continue
        if CODEX_LEDGER and a["agent"] != "codex":
            continue
        key = f"{a['agent']}:{a['alert_id']}"
        if key not in pending and key not in done:
            try:
                acknowledge_alert(agent_root(a["agent"]), a["agent"], a["alert_id"], by="mc")
            except OSError:
                continue                                   # not written, so not acked: production offers it again
        made.add(key)
    _remember("connection-ack-pending.json", pending, made, keep=2000)
    return sorted(k for k in (made | pending) - done if not CODEX_LEDGER or k.startswith("codex:"))[:MAX_CONNECTION_ACKS]


def notes_up(secret, now):
    """The agents' notes to Master Craftsman, to this sync's host: every register file's size, and the whole lines the
    host does not have yet. The register is only read. Called when a file grew, and at least every NOTES_EVERY_S; a call
    that failed, or a file the host will not take, waits as long, so an older portal is not asked on every pass."""
    try:
        state = json.loads((ROOT / "notes-sent.json").read_text())
        have = {k: v for k, v in state["have"].items() if type(v) is int and v >= 0}
        at, ok = float(state["at"]), state["ok"] is True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        have, at, ok = {}, 0.0, True
    files = [(p, p.stat().st_size) for p in sorted(NOTES.glob("notes-*.jsonl"))
             if _NOTES_NAME.match(p.name) and not p.is_symlink()] if NOTES.is_dir() else []
    grew = any(size != have.get(p.name, 0) for p, size in files)
    if not files or (0 <= now - at < NOTES_EVERY_S and not (ok and grew)):
        return {}
    out, room = [], NOTES_BYTES
    for path, size in files:
        offset, chunk = have.get(path.name, 0), b""
        if offset < size and room > 0:
            with open(path, "rb") as fh:
                fh.seek(offset)
                chunk = fh.read(min(room, size - offset))
            chunk = chunk[:chunk.rfind(b"\n") + 1]
            room -= len(chunk)
        out.append({"name": path.name, "size": size, "offset": offset, "text": chunk.decode("utf-8", "replace")})
    try:
        held = call({"phase": "notes", "files": out}, secret)["notes"]
        have = {f["name"]: held[f["name"]]["have"] for f in out}
        ok = not any(h["problem"] for h in held.values())
    except Exception:
        _publish(ROOT / "notes-sent.json", {"have": have, "at": now, "ok": False})
        raise
    _publish(ROOT / "notes-sent.json", {"have": have, "at": now, "ok": ok})
    if not ok:
        print(f"{_now()} supervision sync: the host's copy of the notes does not follow this register: "
              + ", ".join(sorted(n for n, h in held.items() if h["problem"])), file=sys.stderr)
    return {"notes": [f["name"] for f in out if f["text"]]} if any(f["text"] for f in out) else {}


def up(secret, now=None):
    now = now or time.time()
    stops, asks = ([], []) if RELAY_ONLY else (_pending("stops", 20), _pending("asks", 5))
    seen = _sent_keys()
    news = exchanges(seen, now) if EXCHANGES else []
    answer = {}
    if stops or asks or news:
        body = {"phase": "report", "stops": [json.loads(f.read_text()) for f in stops],
                "asks": [json.loads(f.read_text()) for f in asks], "exchanges": news}
        answer = call(body, secret)
        if answer.get("exchanges"):
            keep = sorted(seen | set(answer["exchanges"]))[-5000:]
            _publish(ROOT / SENT_FILE, keep)
        sent = ROOT / "sent"
        sent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in stops + asks:
            f.rename(sent / f.name)
        for a in answer.get("asks", []):
            _publish(ROOT / "asked" / f"{a['request_key']}.json", a)    # the D-code Robert sees, for the agent to quote
    try:
        answer.update(relay_up(secret, now))
    except Exception as exc:                           # e.g. a production without the relay yet: decisions still go down
        _failed(": relay up", exc)
    try:
        answer.update(connection_up(secret, now))
    except Exception as exc:                           # e.g. a production without #778 yet: everything else still syncs
        _failed(": connection up", exc)
    return answer


def down(secret):
    got = call({"phase": "pull"}, secret)
    acked = {"decisions": [], "nudges": []}
    for d in got.get("decisions", []):
        if d.get("session"):
            _publish(ROOT / "inbox" / d["session"] / f"decision-{d['request_key']}.json", dict(d, kind="decision"))
        acked["decisions"].append(d["request_key"])
    for n in got.get("nudges", []):
        _publish(ROOT / "inbox" / n["session"] / f"nudge-{n['id']}.json", dict(n, kind="nudge", nudge=n["kind"]))
        acked["nudges"].append(n["id"])
    made = []
    for r in (got.get("requests") or [])[:MAX_PULL]:
        try:
            if isinstance(r, dict) and r.get("to") == "grok" and GROK_BROKEN:
                continue                               # not created, so not acked: the server offers it again
            if isinstance(r, dict) and create_relayed(agent_root(r.get("to")), r):
                made.append(r["request_id"])
        except OSError:
            continue                                   # not created, so not acked: production offers it again
    # Created here, so recorded as "relayed, ack pending" on disk BEFORE the ack: production stops offering a request
    # once it has marked it, so a lost answer (or a crash before saving it) must never lose track of it. Pending ids
    # count as relayed for the replies going up, and their ack is sent again (production's ack is write-once).
    confirmed = _keys("relayed.json")
    pending = (_keys("relay-pending.json") | set(made)) - confirmed
    _remember("relay-pending.json", _keys("relay-pending.json"), set(made), keep=2000)
    to_ack = (made + sorted(pending - set(made)))[:MAX_PULL]
    # #778: Master Craftsman's acknowledgements, into alerts-ack.jsonl before production hears they arrived.
    conn = connection_acks(got.get("connection_acks")) if CONNECTIONS else []
    if acked["decisions"] or acked["nudges"] or to_ack or conn:
        answer = call({"phase": "ack", **acked, **({"requests": to_ack} if to_ack else {}),
                       **({"connection_acks": [dict(zip(("agent", "alert_id"), k.split(":"))) for k in conn]} if conn else {})},
                      secret)
        ok = {rid for rid in answer.get("requests", []) if isinstance(rid, str) and rid in to_ack}
        _remember("relayed.json", confirmed, ok, keep=2000)
        # An answer settles every id it was asked about: confirmed, or refused by production for good.
        _publish(ROOT / "relay-pending.json", sorted(_keys("relay-pending.json") - set(to_ack)))
        if conn:
            _remember("connection-acked.json", _keys("connection-acked.json"), set(conn), keep=2000)
            _publish(ROOT / "connection-ack-pending.json", sorted(_keys("connection-ack-pending.json") - set(conn)))
    return dict(acked, requests=made, **({"connection_acks": conn} if conn else {}))


def main():
    secret = token()
    try:                                               # first and apart: a report the host refuses must not hold the notes
        notes = notes_up(secret, time.time())
    except Exception as exc:                           # e.g. a portal without section 17 yet: everything else still syncs
        notes = {}
        _failed(": notes up", exc)
    sent = dict(up(secret), **notes)
    got = down(secret)
    if any(v for k, v in sent.items() if k != "listeners") or any(got.values()):
        print(json.dumps({"up": {k: len(v) for k, v in sent.items()},
                          "down": {k: len(v) for k, v in got.items()}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        _failed("", exc)
        sys.exit(1)
