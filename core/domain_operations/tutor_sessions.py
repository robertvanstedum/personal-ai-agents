"""INIT-2026-0036 Language. CoS and MC exchange records inside native tutor JSON sessions.

No default data path or live partner registration. Construct only from a trusted
domain binding with its numeric user, current access callback and tutor router.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from core import platform_ids

from .first_save import tutor_record
from .return_context import Conversation, Reference
from .session_files import read_document, write_document
from .tutor_history import Record, Request, later_question, requested_review, resolve_exchange
from .tutor_returns import QUESTIONS, Correction, Review, Turn, TutorFeedback


@dataclass(frozen=True)
class Selection:
    """A partner supplies its own turn references and operation, never tutor-assigned IDs."""
    origin: Conversation
    language: str
    operation_id: str
    requesting_turn: str
    turns: tuple[Turn, ...]
    topic: str | None = None
    target: str | None = None
    reason: str | None = None
    work_id: str | None = None
    review_requested: bool = False
    cleaned: bool = False
    word: str | None = None
    word_meaning: str | None = None
    word_example: str | None = None


def _wording(turns):
    # Preserve authorship. A partner's example must not become the owner's own attempt.
    return tuple((turn.speaker, turn.text) for turn in turns)


class MissingSave(ValueError):
    """A read-only reconciliation found no record in the locked native history."""


@dataclass(frozen=True)
class Return:
    reference: Reference
    session_id: str
    review: Review | str | None
    recorded_at: str
    replayed: bool = field(compare=False)
    word: str | None = None
    word_outcome: str | None = None


def _decode(row):
    data = dict(row["partner_record"])
    fields = dict(data.pop("request"))
    fields["origin"] = Conversation(**fields["origin"])
    fields["turns"] = tuple(Turn(**turn) for turn in fields["turns"])
    if data["feedback"] is not None:
        feedback = data["feedback"]
        data["feedback"] = TutorFeedback(feedback["summary"], tuple(feedback["strengths"]),
                                         tuple(Correction(**c) for c in feedback["corrections"]))
    record = Record(request=Request(**fields), **data)
    if record.review_outcome is not None and (record.review_outcome not in ("stopped", "refused")
            or record.feedback is not None or not record.review_finished or not record.request.review_requested):
        raise ValueError("Invalid correction outcome")
    if record.word_outcome not in ((None,) if record.request.word is None else ("added", "already_there")):
        raise ValueError("Invalid word outcome")
    # Validate persisted kinds and request fingerprint before recovery.
    return tutor_record(record.request, record, saved_at=record.saved_at)


def _attach(row, record):
    row["partner_record"] = asdict(record)
    # German's separate batch reviewer treats null as an instruction to review.
    # A save-only exchange must never trigger that provider.
    feedback = record.feedback
    row["reviewer_output"] = {} if feedback is None else {
        "overall_summary": feedback.summary, "strengths": list(feedback.strengths),
        "errors": [{"original": c.original, "correction": c.correction,
                    "explanation": c.explanation} for c in feedback.corrections],
    }


def _session(record, uid, model, session_id):
    req = record.request
    transcript = "\n".join(f"{t.speaker}: {t.text}" for t in req.turns)
    duration = max(1, len(transcript) // 300)
    row = dict(user_id=uid, date=record.saved_at[:10], created_at=record.saved_at,
               persona=req.origin.partner, scenario="Everyday conversation", source="partner", partner_version=1,
               model=model if req.review_requested else None)
    if req.language == "german":
        row.update(raw_transcript=[{"speaker": t.speaker, "text": t.text} for t in req.turns],
                   duration_estimate_min=duration, anki_generated=False, next_lesson_generated=False)
    else:
        # The page's second-resolution ID collides on two saves in the same second.
        row.update(id=session_id, raw_transcript=transcript, duration_min=duration)
    _attach(row, record)
    return row


@dataclass(frozen=True)
class TutorSessions:
    root: Path
    language: str
    user_id: int
    installation: str
    environment: str
    principal: str
    authorize: Callable
    router: Callable
    model: str
    admission: Callable = nullcontext
    credential_name: str | None = None
    guarded: Callable | None = None
    complete_review: Callable | None = None
    inserted: Callable | None = None
    wait_review: Callable | None = None
    word_list: object | None = None     # the tutor's own list: add(...) and remove(owner, operation)

    def __post_init__(self):
        if type(self.user_id) is not int or self.user_id <= 0:
            raise ValueError("Numeric tutor identity required")
        if self.language not in ("german", "portuguese") or not self.root.is_absolute():
            raise ValueError("Explicit tutor and data directory required")

    @property
    def _native(self):
        # The scheduler and portal import Selection without either specialist image.
        if self.language == "german":
            from domains.german import session_files
        else:
            from domains.portuguese import session_files
        return session_files

    def _scope(self, caller):
        return (caller.installation, caller.environment, caller.principal) == (
            self.installation, self.environment, self.principal)

    def _allows(self, caller, action, item=None):
        return self._scope(caller) and self.authorize(caller, action, item) is True

    @contextmanager
    def _history(self):
        # Read while locked so a missing or broken file cannot look like permission
        # to allocate another exchange. Never use the page's best-effort DB merge.
        if self.language == "german":
            folder = self.root / "sessions"
            with self._native.session_lock(folder):
                yield None, [(p, read_document(p)) for p in folder.glob("*.json")]
        else:
            path = self._native.history_path(self.root, self.user_id)
            with self._native.history_lock(path):
                data = self._native.history(path)
                yield data, [(path, row) for row in data["sessions"]]

    def _entries(self, rows):
        for path, row in rows:
            if type(row.get("user_id")) is not int or row["user_id"] != self.user_id:
                continue
            if "partner_record" not in row:
                if row.get("source") == "partner" and row.get("partner_version") == 1:
                    raise ValueError("Incomplete partner session")
                continue
            record = _decode(row)
            if self.language == "german" and row.get("session_id") != "session_" + path.stem:
                raise ValueError("Mismatched German session")
            if self.language == "portuguese" and not row.get("id"):
                raise ValueError("Missing Portuguese session ID")
            if record.request.language == self.language and self._scope(record.request.origin):
                yield path, row, record

    def close_interrupted_reviews(self):
        """Run only after acquiring the exclusive receiver lock, before accepting any requests.

        A previous worker cannot return. Keep that save, terminate its correction
        and never send its wording to a provider again.
        """
        with self.admission(), self._history() as (data, rows):
            pending = [(path, row, record) for path, row, record in self._entries(rows)
                       if record.request.review_requested and not record.review_finished]
            for path, row, record in pending:
                _attach(row, replace(record, review_finished=True))
                if data is None:
                    write_document(path, row, mode=None)
            if data is not None and pending:
                write_document(pending[0][0], data, mode=None)
            return len(pending)

    def end_review(self, pending, mark):
        """Mark only the matching pending insert. Never attach words on denial."""
        with self.admission(), self._history() as (data, rows):
            matches = [(p, row) for p, row, record in self._entries(rows) if record == pending]
            if len(matches) != 1 or pending.review_finished:
                return
            path, row = matches[0]
            def finish(outcome):
                _attach(row, replace(pending, review_finished=True, review_outcome=outcome))
                write_document(path, row if data is None else data, mode=None)
            mark(finish)

    def _finish(self, pending, completed):
        caller = pending.request.origin
        if not self.complete_review and not self._allows(caller, "review", pending):
            return False
        with self.admission(), self._history() as (data, rows):
            matches = [(p, row) for p, row, record in self._entries(rows) if record == pending]
            if len(matches) != 1 or (not self.complete_review and not self._allows(caller, "review", pending)):
                return False
            path, row = matches[0]
            _attach(row, completed)
            def finish():
                write_document(path, row if data is None else data, mode=None)
            if self.complete_review:
                self.complete_review(pending, finish)
            elif self.guarded:
                self.guarded("review", pending, finish)
            else:
                finish()
            return True

    def submit(self, caller: Conversation, selection: Selection, *, recover_only=False) -> Return | None:
        """Save or recover selected wording in the originating partner. Denial returns nothing.

        Only the winning insert calls the tutor, outside the lock. A retry replays
        the stored judgement or reports an unfinished review. No item ID is required.
        """
        if (caller != selection.origin or selection.language != self.language
                or not self._allows(caller, "save", selection)):
            return None
        if selection.review_requested and not self._allows(caller, "review", selection):
            return None
        if selection.word is not None and self.word_list is None:
            raise ValueError("No word list")
        with self.admission(), self._history() as (data, rows):
            op = selection.operation_id
            if any(m["partner"] == caller.partner and m["operation_id"] == op
                   for m in self._withdrawals(data, rows)):
                raise ValueError("Exchange withdrawn")
            expired = data.get("expired_partner_operations", []) if data else []
            # Legacy markers lack the partner and must still block recreation.
            if op in expired or {"partner": caller.partner, "operation_id": op} in expired:
                raise ValueError("Exchange no longer available")
            entries = list(self._entries(rows))
            matches = [(row, r) for _, row, r in entries
                       if r.request.origin.partner == caller.partner and r.request.operation_id == op]
            if recover_only and not matches:
                raise MissingSave()
            if len(matches) > 1:
                raise ValueError("Ambiguous tutor operation")
            stamp = datetime.now(timezone.utc).isoformat()
            if matches:
                row, prior = matches[0]
                if not self._allows(caller, "read", prior):
                    return None
                local_id, item_id = prior.request.local_id, prior.request.item_id
                session_id = row["session_id" if data is None else "id"]
            else:
                prior = None
                # In a conversation history the first native session names the
                # selected text. No vocabulary or phrasebook row is invented.
                session_id = ("session_" + self._native.next_session_id(stamp[:10], self.root / "sessions")
                              if data is None else "pt_cs_" + uuid4().hex)
                items = {(r.request.local_id, r.request.item_id) for _, _, r in entries
                         if _wording(r.request.turns) == _wording(selection.turns)
                         and self._allows(caller, "read", r)}
                if len(items) > 1:
                    raise ValueError("Ambiguous tutor item")
                local_id, item_id = next(iter(items)) if items else (session_id, platform_ids.make("itm"))
            request = Request(**vars(selection), local_id=local_id, item_id=item_id)
            record = tutor_record(request, prior, saved_at=stamp)
            if prior is None:
                row = _session(record, self.user_id, self.model, session_id)
                # Audit the original authenticated key name, never its secret or a retry key.
                row["partner_credential"] = self.credential_name
                # Allocate under the native history lock, independent of clock ties or rollback.
                row["partner_order"] = 1 + max((old.get("partner_order", 0) for _, old, _ in entries), default=0)
                if not self._allows(caller, "save", selection):
                    return None
                def insert():
                    # The word goes first and carries this operation, so a save on record always tells what became of it.
                    nonlocal record
                    if request.word is not None:
                        outcome = self.word_list.add(self.user_id, request.word, request.word_meaning,
                                                     request.word_example, caller.partner, op)
                        record = replace(record, word_outcome=outcome)
                        _attach(row, record)
                    try:
                        if data is None:
                            self._native.append_locked(self.root / "sessions", row)
                        else:
                            self._native.append_locked(self._native.history_path(self.root, self.user_id), data, row)
                    except Exception:
                        if record.word_outcome == "added":
                            self.word_list.remove(self.user_id, op)
                        raise
                if self.guarded:
                    self.guarded("save", selection, insert)
                else:
                    insert()
        if self.inserted and prior is None and request.review_requested:
            self.inserted(record, Return(record.reference, session_id, "review pending", record.saved_at, False,
                                         request.word, record.word_outcome))

        def finished(_exchange):
            with self.admission():
                return self.complete_review(record, lambda: True)

        def review_once():
            return requested_review(caller, record, created=prior is None, finish=self._finish,
                                    allowed=lambda c, r: self._allows(c, "review", r) and self._allows(c, "read", r),
                                    routers={self.language: self.router}, model=self.model,
                                    completion=finished if self.complete_review else None)

        if prior is None and request.review_requested and self.wait_review:
            review = self.wait_review(record, review_once)
        else:
            review = review_once()
        if request.review_requested and review is None:
            return None
        if not self._allows(caller, "read", record):
            return None
        return Return(record.reference, session_id, review, record.saved_at, prior is not None,
                      request.word, record.word_outcome)

    def _withdrawals(self, data, rows):
        markers = (data.get("partner_withdrawals", []) if data is not None else
                   [row["partner_withdrawal"] for _, row in rows if "partner_withdrawal" in row])
        for marker in markers:
            if not isinstance(marker, dict):
                raise ValueError("Invalid withdrawal")
            if marker["scope"] == [self.user_id, self.installation, self.environment, self.principal, self.language]:
                yield marker

    def receipts(self):
        """Owner page only. Return this tutor's saves and content-free withdrawal receipts."""
        with self.admission(), self._history() as (data, rows):
            return ([record for _, _, record in self._entries(rows)], list(self._withdrawals(data, rows)))

    def withdraw(self, exchange_id):
        """Owner page only. Replace exactly one save and block replay in the same native transaction."""
        with self.admission(), self._history() as (data, rows):
            matches = [(p, row, record) for p, row, record in self._entries(rows)
                       if record.exchange_id == exchange_id]
            if len(matches) != 1:
                return False
            path, row, record = matches[0]
            if record.word_outcome == "added":
                # First, and safe to repeat: a word must not outlive the receipt that could take it back.
                self.word_list.remove(self.user_id, record.request.operation_id)
            marker = dict(scope=[self.user_id, self.installation, self.environment, self.principal, self.language],
                          partner=record.request.origin.partner, operation_id=record.request.operation_id,
                          saved_at=record.saved_at, withdrawn_at=datetime.now(timezone.utc).isoformat())
            if data is None:
                # Keep the filename reserved for German numbering, with no visible practice session.
                write_document(path, {"partner_withdrawal": marker, "reviewer_output": {}}, mode=None)
            else:
                data["sessions"].remove(row)
                data.setdefault("partner_withdrawals", []).append(marker)
                write_document(path, data, mode=None)
            return True

    def source_candidates(self):
        """Snapshot before calling a host. The host receives only its own source IDs."""
        with self.admission(), self._history() as (_, rows):
            return [record for _, _, record in self._entries(rows)]

    def visible_history(self, caller):
        """Filter before matching. Refuse an uncertain order instead of guessing first or latest."""
        if not self._allows(caller, "read"):
            return []
        with self.admission(), self._history() as (_, rows):
            visible = [(row.get("partner_order"), r) for _, row, r in self._entries(rows)
                       if self._allows(caller, "read", r)]
            if (any(type(n) is not int or n <= 0 for n, _ in visible)
                    or len({n for n, _ in visible}) != len(visible)):
                raise ValueError("unavailable save order")
            return [record for _, record in sorted(visible)]

    def lookup(self, caller: Conversation, reference: Reference) -> Record | None:
        """Return only an exact accessible exchange. Missing, expired and denied references stay silent."""
        if not self._allows(caller, "read"):
            return None
        with self.admission(), self._history() as (_, rows):
            return resolve_exchange(caller, reference, (r for _, _, r in self._entries(rows)),
                                    allowed=lambda c, r: self._allows(c, "read", r))

    def invite(self, caller: Conversation, topic: str) -> str | None:
        """Find a practice opportunity in this tutor without an ID. Never return the target or transcript."""
        if not self._allows(caller, "read"):
            return None
        with self.admission(), self._history() as (_, rows):
            return later_question(caller, (r for _, _, r in self._entries(rows)), language=self.language,
                                  topic=topic, questions=QUESTIONS,
                                  allowed=lambda c, r: self._allows(c, "read", r))
