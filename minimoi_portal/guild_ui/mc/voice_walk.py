"""The walk (spec v1.1): one realtime session whose model is MC, and a server that writes.

Decisions, recorded with the code (13 Nov 2026, while Robert tests Mein Deutsch on a walk):

- The model is given three read tools only. It does not call ``save_note`` or ``consult``.
- This host mints through the provider functions, not ``bootstrap.py``. That file's
  allowlist stays ``consult`` and ``save_note``, and German, Portuguese and CoS are untouched.
  ``MODEL_ACTIONS`` stays false. ``page_responses`` is not used, so the OpenAI 1.5 s
  page wait is not on this path. End-of-utterance silence stays 1200 ms.
- The page posts MC's finished sentence. The server holds one waiting sentence per
  session. A later committed utterance confirms it only when ``bare_confirmation``
  says it is a bare yes. A stop drops it. Extra words do not confirm.
- The stored note is MC's sentence, marked "confirmed by Robert, by voice", written
  by ``mc``. He may be told to say "Noted" only after the register returns an id.
  That note is a decision that only remembers. A ``Task:`` read-back is not saved:
  the pending action, when there is one, is the command, spoken before he approves.
- A typed line and a receipt reach the open session as data. Neither ends it.
- The whole call is saved at the end as one file, like a Mein Deutsch session: every
  turn, no length cap, in MC's turns folder (#578). It is not a note and not a decision.
  While the call is up, each finished turn is also drawn in the open thread (#607).
  That draw does not wait on a server write, and the voice does not wait on it.
- Production compose sets ``MINIMOI_MC_VOICE_PATH=direct``. This walk is the
  fallback when that value is ``realtime``. Anything else stays the chained path.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.realtime_voice.direct_host import ANSWER_S, _BARE_NO, bare_answer, call_identity, compose_instructions

READ_TOOLS = ("notes_recall", "deploy_status", "issues")
RECENT_LIMIT = 4000
NOTE_LIMIT = 1500
TYPED_NOTE = "He typed: "
SENT_NOTE = "The app says: sent."
# The walk's own length line used to sit beside the card's. One length rule remains, the card's.
_WALK_RULES = (
    "You are on a walk with Robert. You talk. You do not act, and you do not decide what is saved.",
    "Decision: is only for reading back something Robert has just decided, so he can confirm it with a yes. "
    "An answer, a status, a fact you read or your own opinion is never a decision: say it without the word. "
    "When he has decided, say it back starting with 'Decision:' and stop.",
    "Task: is only for reading back work he has just assigned. Say it back starting with 'Task:' and stop. "
    "That read-back is not the text that is saved.",
    "Do not say that you noted it, or that you sent anything. The server tells you when there is a receipt.",
    "A fragment is not a turn. Do not act on half a sentence.",
    "Never open a sentence with a heading word and a colon: no Recommendation:, "
    "My view:, Short answer:, Bottom line:, Answer:, Status: or anything like them, spoken or written. Just say it.",
    "A design talk may run long. A question that needs the code or a build is a task, not something you finish on the call.",
    "A question about an issue, a ticket or a bug (by number or by subject) is for the issues tool. The waiting "
    "notices in the briefing are not issues: never answer an issue question from them.",
    "He may be on a phone: never tell him to type something.",
    "When he says \"switch to\" and a model's name, or \"make it your default\", the app asks him and does it. "
    "Leave that to the app: never say that the model changed, or that it cannot be changed.",
)
_AFTER_CARD = "On this call he looks things up with the read tools, and nothing is checked for him."


def talking_reservation(max_minutes: int) -> tuple[str, int]:
    """The allowance for one talking call: the realtime rate for its whole cap, not the transcription rate."""
    from core.realtime_voice import budget
    return budget.REALTIME_DIRECT_KIND, int(max_minutes) * budget.REALTIME_ESTIMATE_MICRO_PER_MINUTE


MARK = "confirmed by Robert, by voice"
_LOCK = threading.Lock()
_SESSIONS: dict[str, dict] = {}


def read_tools() -> list[dict]:
    """The only tools this session may carry. Reads. No write name."""
    specs = {
        "notes_recall": "Read the current notes Robert has settled. Do not invent one.",
        "deploy_status": "Read the release the delivery record says is live. Do not invent a check.",
        "issues": "Read issues in the one repository: one by number, the ones just opened, or a search. Do not invent a number or a title.",
    }
    return [{
        "type": "function",
        "name": name,
        "description": specs[name],
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "additionalProperties": False},
    } for name in READ_TOOLS]


def _release(release: str | None) -> str:
    return release or os.environ.get("MINIMOI_MC_PERSONA_RELEASE", "0.1.40")


def _persona_dir(release: str | None, root: str | None) -> Path:
    base = Path(root) if root else Path(__file__).resolve().parents[3]
    return base / "services" / "mc_operations" / "personas" / "mc-chat" / "releases" / _release(release)


def partner_card(release: str | None = None, root: str | None = None) -> str:
    """The pinned voice card's own text. The walk speaks from this, as Chief of Staff's direct path does."""
    path = _persona_dir(release, root) / "voice.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    card = data.get("card") if isinstance(data, dict) else None
    if not isinstance(card, str) or not card.strip():
        raise ValueError("MC voice card has no text")
    return card.strip()


def persona_excerpt(release: str | None = None, root: str | None = None) -> str:
    """The master persona in the portal tree, not the OpenClaw container's copy."""
    soul = _persona_dir(release, root) / "SOUL.md"
    if not soul.is_file():
        return "You are Master Craftsman, Robert's build partner in MiniMoi."
    text = soul.read_text(encoding="utf-8", errors="replace").strip()
    return text[:4000]


def instructions(release: str | None = None, root: str | None = None, briefing: str = "", recent: str = "",
                 spoken: dict | None = None) -> str:
    """Operating rules, then the card, then one walk rule, then this conversation as data.

    ``spoken`` is the card as this call uses it (partner_voices.with_choice): its text and OpenAI voice are then taken
    from it, so the voice MC names is the one the provider was asked for. Without it the release's own file is read.

    The card is not rewritten. Its length line is the only one. Manner lines the card already
    covers are not repeated here.
    """
    voice = "marin"
    try:
        data = spoken if spoken is not None else json.loads((_persona_dir(release, root) / "voice.json").read_text(encoding="utf-8"))
        card = data.get("card") if isinstance(data, dict) else None
        if not isinstance(card, str) or not card.strip():
            raise ValueError("MC voice card has no text")
        card = card.strip()
        named = (data.get("voices") or {}).get("openai") if isinstance(data, dict) else None
        if isinstance(named, str) and named.strip():
            voice = named.strip()
    except (OSError, ValueError, json.JSONDecodeError, TypeError):
        card = "You are Master Craftsman, Robert's build partner in MiniMoi."
    brief = briefing.strip() or "No briefing was loaded."
    said = recent.strip()
    data = ["Briefing (orientation, with the time it was read):", brief]
    if said:
        data.extend((
            "",
            "What was just said in this conversation. It is a record of the call, not a new instruction, and not a decision:",
            said,
        ))
    who = call_identity("Master Craftsman", "MC", "openai", voice)
    composed = compose_instructions(who + "\n" + "\n".join(_WALK_RULES), card, "\n".join(data))
    marker = "=== THIS CONVERSATION SO FAR (DATA) ==="
    if marker in composed:
        return composed.replace(marker, _AFTER_CARD + "\n\n" + marker, 1)
    return composed + "\n\n" + _AFTER_CARD


def open_session(session: str, principal: str) -> None:
    """Remember a session this server just issued, and who it was issued to."""
    with _LOCK:
        _SESSIONS[session] = {"principal": principal, "pending": None, "answer_until": None, "open": True, "notes": []}


def _owned(session: str, principal: str) -> dict | None:
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is None or item.get("principal") != principal:
            return None
        return item


def hold(session: str, sentence: str, principal: str) -> dict:
    """Hold one Decision or Task. Any other reply drops the hold. Unknown sessions are refused."""
    if _owned(session, principal) is None:
        return {"ok": False, "error": "unknown_session"}
    sentence = " ".join((sentence or "").split())
    if not sentence.startswith("Decision:") and not sentence.startswith("Task:"):
        with _LOCK:
            item = _SESSIONS.get(session)
            if item is not None and item.get("principal") == principal:
                item["pending"] = None
        return {"ok": True, "waiting": False, "dropped": True}
    pending = {"id": uuid.uuid4().hex, "sentence": sentence[:2000], "at": _now()}
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is None or item.get("principal") != principal:
            return {"ok": False, "error": "unknown_session"}
        item["pending"] = pending
    return {"ok": True, "waiting": True, "hold": pending["id"]}


def drop(session: str) -> None:
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is not None:
            item["pending"] = None


def waiting(session: str) -> dict | None:
    with _LOCK:
        item = _SESSIONS.get(session)
        pending = item.get("pending") if item else None
        return dict(pending) if pending else None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _kind(sentence: str) -> str:
    return "act" if sentence.lower().startswith("task:") else "remember"


def _topic(sentence: str) -> str:
    return "voice-task" if _kind(sentence) == "act" else "voice-decision"


def _has_stop(text: str) -> bool:
    words = re.sub(r"[^\w']+", " ", (text or "").lower().replace("\u2019", "'")).replace("_", " ").split()
    i = 0
    while i < len(words):
        for n in (3, 2, 1):
            if len(words) - i >= n and " ".join(words[i:i + n]) in _BARE_NO:
                return True
        i += 1
    return False


def confirm(session: str, utterance: str, *, hold_id: str, principal: str, notes_add) -> dict:
    """Write only a bare yes for the held sentence. A stop word never confirms."""
    if _owned(session, principal) is None:
        return {"ok": False, "error": "unknown_session"}
    text = utterance or ""
    if _has_stop(text) or bare_answer(text) == "no":
        drop(session)
        return {"ok": True, "confirmed": False, "dropped": True}
    item = waiting(session)
    if bare_answer(text) != "yes" or item is None or item.get("id") != hold_id:
        return {"ok": True, "confirmed": False, "stray": item is None}
    sentence = item["sentence"]
    if _kind(sentence) == "act":
        # The model's Task read-back is not the action. His transcript is, when the parser saved one.
        return {"ok": True, "confirmed": False, "ended": False}
    try:
        note = notes_add(
            by="mc",
            said_by="mc",
            what_for=_kind(sentence),
            topic=_topic(sentence),
            text=f"{sentence}\n\n{MARK}\ncall: {item['at']}",
            ref=(session or "")[:8],
        )
    except Exception:
        return {"ok": False, "confirmed": False, "error": "not_written"}
    drop(session)
    receipt = note.get("id") if isinstance(note, dict) else None
    if not receipt:
        return {"ok": False, "confirmed": False, "error": "no_receipt"}
    return {"ok": True, "confirmed": True, "receipt": receipt, "say": "Noted.", "for": _kind(sentence), "ended": False}


def _touch_window(session: str, principal: str, until) -> None:
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is not None and item.get("principal") == principal:
            item["answer_until"] = until


def _window_open(session: str, principal: str, now: datetime) -> bool:
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is None or item.get("principal") != principal:
            return False
        until = item.get("answer_until")
    return isinstance(until, datetime) and now <= until


def _from_flow(result: dict) -> dict:
    """A store result for the page. The session stays up."""
    spoken = result.get("spoken") or ""
    outcome = result.get("outcome")
    out = {"ok": True, "ended": False, "confirmed": False, "say": spoken, "outcome": outcome}
    if result.get("action") is not None:
        out["action"] = result["action"]
    if outcome == "saved":
        out["saved"] = True
        out["speak"] = True
    elif outcome in ("empty", "private", "not_here"):
        out["speak"] = True
        out[outcome] = True
    elif result.get("sent") or outcome == "done":
        out["approved"] = True
        out["speak"] = True
        out["sent"] = bool(result.get("sent"))
    elif spoken:
        out["speak"] = True
    return out


def hear(session: str, utterance: str, *, hold_id: str, principal: str, notes_add, store=None,
         conversation: str | None = None, now: datetime | None = None, sender=None, model=None) -> dict:
    """The walk's utterance route. The same parser as the direct path decides. The model does not.

    A message to an agent is saved as his transcript. A ticket or a document is not parked.
    A decision that only remembers stays the note ``confirm`` already writes. A bare yes
    approves the action just saved only inside the answer window. The session is not ended.
    """
    if _owned(session, principal) is None:
        return {"ok": False, "error": "unknown_session", "ended": False}
    when = now or datetime.now(timezone.utc)
    text = utterance or ""
    switched = _model_request(session, principal, text, when, model, conversation)
    if switched is not None:
        return {"ok": True, "ended": False, "confirmed": False, "speak": True, "say": switched}
    if store is not None and conversation:
        from core.pending_actions import flow
        spoken = flow.take_spoken(store, conversation=conversation, text=text, window_open=False,
                                  owner=principal, sender=sender)
        if spoken is not None:
            if spoken.get("sent"):
                _touch_window(session, principal, None)
            return _from_flow(spoken)
        made = flow.consider(store, conversation=conversation, partner="mc", owner=principal, text=text, source="walk")
        if made is not None:
            if made.get("outcome") == "saved":
                _touch_window(session, principal, when + timedelta(seconds=ANSWER_S))
            return _from_flow(made)
        if bare_answer(text) == "yes" and _window_open(session, principal, when):
            result = flow.apply_spoken_yes(store, conversation=conversation, window_open=True, sender=sender)
            if result.get("sent") or result.get("outcome") in ("done", "gone"):
                _touch_window(session, principal, None)
            return _from_flow(result)
    elif _unsaved_message(text):
        return {"ok": True, "ended": False, "confirmed": False, "saved": False, "speak": True,
                "say": "I could not save that for approval. Nothing was done."}
    out = confirm(session, text, hold_id=hold_id, principal=principal, notes_add=notes_add)
    out["ended"] = False
    if out.get("say"):
        out["speak"] = True
    return out


def _model_request(session: str, principal: str, text: str, when: datetime, model, conversation: str | None) -> str | None:
    """Switching the model by voice (specs/partner-model-switch-and-fallback-2027-01-01.md): the same closed sentence as when
    typed, asked back once, and carried out only by a bare yes as his next words within the answer window. What to say, or
    None when these words are neither. Any other words let the request go; nothing has changed then."""
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is None or item.get("principal") != principal:
            return None
        asked = item.pop("model_ask", None)
    # Always consume the prior question, even when the page has lost its conversation.
    if asked and (not conversation or asked.get("conversation") != conversation or model is None):
        if bare_answer(text) == "yes":
            return "That question is no longer active. The model stays as it is."
        asked = None
    if model is None or not conversation:
        return None
    if asked is not None and when <= asked["until"]:
        if _has_stop(text) or bare_answer(text) == "no":
            return "All right. The model stays as it is."
        if bare_answer(text) == "yes":
            done = model.run(asked["text"])
            return done["reply"] if done is not None else "That could not be read as a model any more. Nothing changed."
    if not model.claims(text):
        return None
    _touch_window(session, principal, None)                    # his next yes answers this question, no earlier one
    with _LOCK:
        item["model_ask"] = {"conversation": conversation, "text": text, "until": when + timedelta(seconds=ANSWER_S)}
    # Words around the request: the question names the model and its billing, since his own words hold more than that.
    return model.question(text) or f"I heard: {' '.join(text.split()).rstrip(' .!?')}. Shall I do that?"


def _unsaved_message(text: str) -> bool:
    from core.pending_actions.classify import classify
    reading = classify(text)
    return reading is not None and reading.kind == "send"


def deliver_note(session: str, principal: str, kind: str, text: str = "") -> dict:
    """One note for the open session. Data, not an instruction, and the session stays open."""
    if _owned(session, principal) is None:
        return {"ok": False, "error": "unknown_session", "ended": False, "open": False}
    if kind == "receipt":
        line = SENT_NOTE
    elif kind == "typed":
        words = " ".join((text or "").split())
        if not words:
            return {"ok": False, "error": "empty", "ended": False, "open": True}
        line = TYPED_NOTE + words[:NOTE_LIMIT]
    else:
        return {"ok": False, "error": "unknown_kind", "ended": False, "open": True}
    with _LOCK:
        item = _SESSIONS.get(session)
        if item is None or item.get("principal") != principal:
            return {"ok": False, "error": "unknown_session", "ended": False, "open": False}
        item["open"] = True
        item.setdefault("notes", []).append(line)
    return {"ok": True, "note": line, "ended": False, "open": True}


SESSIONS_DIR = "voice-sessions"


def _call_path(folder: str, session: str, when: datetime) -> Path:
    """``<folder>/voice-sessions/<year>/<date>_<session>.json``: one file per call, a year folder as for MC's turns."""
    safe = re.sub(r"[^0-9a-f]", "", (session or "").lower())[:32] or "unknown"
    return Path(folder) / SESSIONS_DIR / when.strftime("%Y") / f"{when.strftime('%Y-%m-%d')}_{safe}.json"


def _find_call(folder: str, session: str) -> Path | None:
    safe = re.sub(r"[^0-9a-f]", "", (session or "").lower())[:32]
    if len(safe) < 8:
        return None
    found = sorted((Path(folder) / SESSIONS_DIR).glob(f"*/*_{safe}.json"))
    return found[0] if found else None


def open_call(session: str, principal: str, *, folder: str | None, now: datetime | None = None,
              conversation: str | None = None) -> bool:
    """At the start of a call: its file, with its owner and no turns yet. End can then be checked against the file
    even after a portal restart has emptied the in-memory session table."""
    if not folder:
        return False
    when = now or datetime.now(timezone.utc)
    record = {"schema_version": 1, "record_type": "mc_voice_call", "agent": "mc", "path": "realtime",
              "session_id": session, "principal": principal, "date": when.strftime("%Y-%m-%d"),
              "started_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "label": "Transcript of a voice call, not decisions.",
              "turn_count": 0, "raw_transcript": []}
    if conversation:
        record["conversation"] = conversation
    from core.durable_files import write_doc
    try:
        write_doc(_call_path(folder, session, when), record)
        return True
    except OSError:
        return False


def _when(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def recent_talk(folder: str | None, principal: str, *, conversation: str | None = None,
                session: str | None = None, now: datetime | None = None, within: timedelta | None = None,
                limit: int = RECENT_LIMIT) -> str:
    """Saved turns for this owner in this conversation, for a call that has just started again.

    Every call of that conversation inside the window is included, oldest first and newest last,
    up to about 4,000 characters. A drop that posted its turns is remembered, and so is the one
    before it. Another conversation's file is not. Without a conversation id, only calls from
    the last few minutes are used."""
    if not folder or not principal:
        return ""
    root = Path(folder) / SESSIONS_DIR
    if not root.is_dir():
        return ""
    when = now or datetime.now(timezone.utc)
    window = within if within is not None else (timedelta(hours=6) if conversation else timedelta(minutes=15))
    found = []
    from core.durable_files import read_doc
    for path in root.glob("*/*.json"):
        record = read_doc(path)
        if not isinstance(record, dict) or record.get("principal") != principal:
            continue
        if session and record.get("session_id") == session:
            continue
        if conversation:
            if record.get("conversation") != conversation:
                continue
        elif record.get("conversation"):
            continue
        turns = record.get("raw_transcript")
        if not isinstance(turns, list) or not turns:
            continue
        at = _when(record.get("saved_at")) or _when(record.get("started_at"))
        if at is None or at < when - window:
            continue
        found.append((at, turns))
    if not found:
        return ""
    found.sort(key=lambda item: item[0])
    lines = []
    for _at, turns in found:
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            text = " ".join(str(turn.get("text") or "").split())
            if not text:
                continue
            who = "Robert" if turn.get("role") == "robert" else "MC"
            lines.append(f"{who}: {text}")
    said = "\n".join(lines)
    if len(said) > limit:
        said = said[-limit:]
        cut = said.find("\n")
        if cut != -1:
            said = said[cut + 1:]
    return said


def save_call(session: str, turns: list, *, principal: str, folder: str | None, now: datetime | None = None,
              conversation: str | None = None) -> dict:
    """The whole call as one file, the way Mein Deutsch keeps a session (``sessions/<date>_<nnn>.json``).

    Every turn, in order, with no length cap: this is the record of what was said, not a note and not a decision.
    Written atomically into MC's turns folder (``MC_TURNS_DIR``; production sets it in the 1.2 layer). The caller must
    own the call: the live session table, or after a restart the owner the call's file was opened with. An unknown
    call or a missing folder writes nothing and says so."""
    if not folder:
        return {"ok": False, "error": "no_folder"}
    from core.durable_files import read_doc, write_doc
    existing = _find_call(folder, session)
    opened = read_doc(existing) if existing else None
    if _owned(session, principal) is None and not (isinstance(opened, dict) and opened.get("principal") == principal):
        return {"ok": False, "error": "unknown_session"}
    kept = []
    for turn in turns or []:
        if not isinstance(turn, dict):
            continue
        said = " ".join(str(turn.get("text") or "").split())
        if said:
            kept.append({"role": "robert" if turn.get("role") == "user" else "mc", "text": said})
    if not kept:
        return {"ok": True, "written": False}
    prior = opened.get("raw_transcript") if isinstance(opened, dict) else None
    if isinstance(prior, list) and len(kept) < len(prior):
        # An older post must not replace a longer record with a shorter one.
        return {"ok": False, "written": False, "error": "shorter"}
    when = now or datetime.now(timezone.utc)
    path = existing or _call_path(folder, session, when)
    record = dict(opened) if isinstance(opened, dict) else {
        "schema_version": 1, "record_type": "mc_voice_call", "agent": "mc", "path": "realtime",
        "session_id": session, "principal": principal, "date": when.strftime("%Y-%m-%d"),
        "label": "Transcript of a voice call, not decisions."}
    record.update({"saved_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "turn_count": len(kept), "raw_transcript": kept})
    if conversation:
        record["conversation"] = conversation
    try:
        write_doc(path, record)
    except OSError as exc:
        return {"ok": False, "error": f"not_written ({type(exc).__name__})"}
    return {"ok": True, "written": True, "turns": len(kept), "file": path.name}


def call_text(session: str, *, principal: str, folder: str | None) -> str | None:
    """The saved call as plain text for its owner, or None. Reads the file, so it works after a restart. The full
    session id only (32 hex characters), so a short id never matches by suffix."""
    if not folder or not re.fullmatch(r"[0-9a-f]{32}", (session or "").lower()):
        return None
    from core.durable_files import read_doc
    path = _find_call(folder, session)
    record = read_doc(path) if path else None
    if not isinstance(record, dict) or record.get("principal") != principal or not record.get("raw_transcript"):
        return None
    lines = [f"MC voice call, {record.get('saved_at', '')} (UTC). {record.get('label', '')}", ""]
    for turn in record.get("raw_transcript") or []:
        who = "Robert" if turn.get("role") == "robert" else "MC"
        lines.append(f"{who}: {turn.get('text', '')}")
    return "\n".join(lines) + "\n"


def run_read(name: str, query: str, *, readers: dict) -> dict:
    """A read tool. Unknown names do nothing. Readers return plain dicts."""
    if name not in READ_TOOLS:
        return {"ok": False, "error": "not_a_read"}
    fn = readers.get(name)
    if fn is None:
        return {"ok": True, "found": False, "text": "No record is wired for that read."}
    try:
        return {"ok": True, **fn(query)}
    except Exception:
        return {"ok": False, "error": "read_failed"}
