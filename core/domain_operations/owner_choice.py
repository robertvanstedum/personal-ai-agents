"""What the owner chose, for one tutor call. Serves DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION v0.2 §2.

The partner points and never supplies words. It quotes a piece of each turn it
means, and of the owner's asking turn for a reason or a question. The host finds
each quote in the stored conversation and builds the choice from that text. A
choice grants nothing: the live turn, rights and record checks still apply.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path

from .partner_selection import ExchangeRead, NativeSelection, clean
from .return_context import WORD_FIELDS, Reference
from .session_files import read_document, session_lock, write_document
from .tutor_returns import Turn
from .tutor_words import check_word

LANGUAGES = ("german", "portuguese")
MAX_SAVES = 5    # for one owner request
MAX_TURNS = 10   # in one save
MAX_BACK = 40    # stored turns searched for a quote
MIN_QUOTE = 3    # characters
MIN_CORRECTION = 5    # a shorter piece could come from any message and would send his words to a model unasked
_FIELDS = {
    "save": ({"language", "turn_quotes"}, {"reason_quote", "correction_quote", "word_quote", "word_meaning",
                                                "word_example"}),
    "find": ({"language", "query_quote"}, {"which"}),
    "open": ({"language", "reference"}, set()),
    "word": ({"language", "word_quote"}, set()),
}
_REFERENCE = {"installation", "environment", "domain", "kind", "platform_id"}


class ChoiceRefused(ValueError):
    """The pointers do not lead to the owner's own request. ``message`` is safe to show the partner."""

    def __init__(self, code, message):
        super().__init__(code)
        self.code, self.message = code, message


def _need(ok, code, message):
    if not ok:
        raise ChoiceRefused(code, message)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class OwnerChoices:
    """Check and keep choices in the asking partner's private folder.

    ``read_turn`` is the host's own reader. ``recent(conversation, asking)``
    returns the native keys before the asking turn, newest first. A key the
    reader will not read is passed over.
    """

    def __init__(self, folder, installation, read_turn, recent):
        self.folder = Path(folder) / "choices"
        self.installation = installation
        self.read_turn = read_turn
        self.recent = recent
        self._active = ContextVar("owner_choice", default=None)

    def choose(self, source, asking, operation, pointers):
        """Turn the partner's pointers into a choice. A save is written down before anything is sent."""
        # A save keeps no practice topic yet, so a tutor could only ever stay silent.
        _need(operation != "practice", "practice_unavailable",
              "Practice questions from saved exchanges are not available yet. Nothing was sent to the tutor.")
        _need(operation in _FIELDS, "operation_unknown", "Tutor access offers save, find, open and word.")
        required, optional = _FIELDS[operation]
        _need(type(pointers) is dict and required <= pointers.keys() <= required | optional,
              "pointers_invalid", "Send only the fields this operation takes.")
        language = pointers["language"]
        _need(language in LANGUAGES, "language_unknown", "Name german or portuguese.")
        request = self._turn(source, asking, asking)
        _need(request is not None and request.speaker == "owner", "request_missing",
              "There is no request from the owner to act on.")
        if operation == "save":
            return self._save(source, asking, request, language, pointers)
        if operation == "find":
            which = pointers.get("which", "all")
            _need(which in ("all", "first", "latest"), "pointers_invalid", "Ask for all, first or latest.")
            query = self._quote(request, pointers["query_quote"])
            _need(len(query) <= 300, "quote_too_long", "Quote a shorter part of the question.")
            return ExchangeRead(self.installation, language, "find", query=query, which=which)
        if operation == "word":
            # One entry of his list, copied from his own message. The tutor compares it whole.
            word = self._quote(request, pointers["word_quote"])
            _need(len(word) <= 300 and word.isprintable(), "word_invalid", "Quote one word or phrase, on one line.")
            return ExchangeRead(self.installation, language, "word", query=word)
        ref = pointers["reference"]
        _need(type(ref) is dict and set(ref) == _REFERENCE
              and all(isinstance(v, str) and 0 < len(v) <= 200 for v in ref.values())
              and ref["domain"] == language, "reference_invalid", "Use a reference exactly as Find returned it.")
        return ExchangeRead(self.installation, language, "open", reference=Reference(**ref))

    @contextmanager
    def using(self, source, choice):
        """Make ``choice`` the one ``lookup`` returns, in this call only. Two calls never see each other's."""
        token = self._active.set((tuple(source), choice))
        try:
            yield
        finally:
            self._active.reset(token)

    def lookup(self, *source):
        active = self._active.get()
        return active[1] if active is not None and active[0] == source else None

    def settle(self, source, choice):
        """Drop the owner's words once the tutor has confirmed or refused. The save's number stays."""
        key = self._key(source)
        with session_lock(self.folder, key):
            path = self.folder / (key + ".json")
            data = read_document(path)
            for field in ("reason", *WORD_FIELDS):
                data["saves"][choice.slot].pop(field, None)
            write_document(path, data)

    def _save(self, source, asking, request, language, pointers):
        keys = self._find_turns(source, asking, request, pointers["turn_quotes"])
        reason = correction = None
        if pointers.get("reason_quote") is not None:
            reason = self._quote(request, pointers["reason_quote"])
        if pointers.get("correction_quote") is not None:
            correction = self._quote(request, pointers["correction_quote"])
            _need(len(correction) >= MIN_CORRECTION, "quote_too_short",
                  f"Quote {MIN_CORRECTION} characters or more of the words that ask for a correction.")
        word = self._word(source, asking, request, keys, pointers)
        # Which words asked for a correction is not part of the save. Quoting them differently is the same request.
        entry = dict(language=language, turns=keys, reason=reason, correction=correction is not None, **word)
        fingerprint = _digest(entry)
        key = self._key(source)
        with session_lock(self.folder, key):
            path = self.folder / (key + ".json")
            try:
                data = read_document(path)
            except FileNotFoundError:
                data = {"source": _digest(list(source)), "saves": []}
            _need(data["source"] == _digest(list(source)), "choice_damaged", "The stored request cannot be used.")
            slot = next((i for i, s in enumerate(data["saves"]) if s["fingerprint"] == fingerprint), None)
            if slot is None:
                slot = len(data["saves"])
                _need(slot < MAX_SAVES, "too_many_saves", f"One request can make {MAX_SAVES} saves.")
                data["saves"].append(dict(entry, fingerprint=fingerprint))
                write_document(path, data)
        return NativeSelection(self.installation, language, tuple(keys), reason,
                               review_requested=correction is not None, slot=slot, **word)

    def _word(self, source, asking, request, keys, pointers):
        """The word to add, or nothing. The word is quoted. Its meaning and example are the partner's, and are shown as such."""
        word, meaning, example = (v.strip() if isinstance(v, str) else v for v in
                                  (pointers.get(k) for k in ("word_quote", "word_meaning", "word_example")))
        if word is None and meaning is None and example is None:
            return {}
        _need(word is not None and meaning is not None, "word_incomplete",
              "To add a word, send word_quote and a short word_meaning. word_example is optional.")
        try:
            check_word(word, meaning, example)
        except ValueError:
            raise ChoiceRefused("word_invalid", "Send one word or phrase, a short meaning and at most one example, "
                                                "each on one line.") from None
        texts = [request.text] + [turn.text for turn in (self._turn(source, asking, k) for k in keys) if turn]
        _need(any(word in text for text in texts), "word_not_found",
              "The word is not in the owner's message or in the turns you quoted. Quote it exactly as written there.")
        _need(clean(word) == word, "word_invalid", "This cannot be kept as a word.")
        return dict(word=word, word_meaning=meaning, word_example=example)

    def _find_turns(self, source, asking, request, quotes):
        """The native keys the quotes lead to, oldest first. Two different turns for one quote is not an answer."""
        _need(type(quotes) is list and 0 < len(quotes) <= MAX_TURNS
              and all(isinstance(q, str) and len(q.strip()) >= MIN_QUOTE for q in quotes), "turns_invalid",
              f"Quote a piece of each turn to save, {MIN_QUOTE} characters or more, up to {MAX_TURNS} turns.")
        earlier = []
        for local in self.recent(source[3], asking):
            turn = self._turn(source, asking, local)
            if turn is not None and turn.speaker in ("owner", source[0]) and turn.text.strip():
                earlier.append(turn)
        order = [turn.turn_id for turn in reversed(earlier)] + [asking]
        found = set()
        for quote in quotes:
            matches = [turn for turn in earlier if quote.strip() in turn.text]
            # His request often repeats the sentence. It is the source only when no earlier turn holds it.
            if not matches and quote.strip() in request.text:
                matches = [request]
            _need(matches, "turn_not_found", "One quote is not in this conversation. Quote the turn exactly.")
            _need(len({(turn.speaker, turn.text) for turn in matches}) == 1, "turn_unclear",
                  "One quote fits more than one turn. Quote more of it, or ask the owner which one he means.")
            found.add(matches[0].turn_id)
        _need(len(found) == len(quotes), "turns_invalid", "Quote each turn once.")
        return [local for local in order if local in found]

    def _turn(self, source, asking, local):
        turn = self.read_turn(*source[:4], asking, local)
        return turn if isinstance(turn, Turn) and turn.turn_id == local and isinstance(turn.text, str) else None

    @staticmethod
    def _quote(request, quote):
        _need(isinstance(quote, str) and quote.strip() and quote.strip() in request.text, "not_his_words",
              "Quote the owner's own message exactly, or leave it out.")
        return quote.strip()

    def _key(self, source):
        return _digest([self.installation, *source])


def cos_recent(history):
    """Chief of Staff's turns before the asking one, newest first. One stored turn holds both speakers."""
    def recent(conversation, asking):
        boundary = history.turn(conversation, asking)
        if not boundary:
            return ()
        rows = history.turns(conversation, before_seq=boundary["seq"], limit=MAX_BACK)["items"]
        keys = []
        for row in sorted(rows, key=lambda r: r["seq"], reverse=True):
            if row.get("reply_text"):
                keys.append("reply/" + row["turn_id"])
            keys.append(row["turn_id"])
        return tuple(keys)
    return recent


def mc_recent(turns):
    """Master Craftsman's notes before the asking one, newest first. ``turns`` is the host's ``McTurns``.

    Only the keys are taken here. ``McTurns`` decides which of them may be read.
    """
    def recent(conversation, asking):
        floor = turns.floor.for_floor(turns.floor.floor + "/" + conversation)
        boundary = floor.get_owner_note(asking, turns.owner)
        if not boundary:
            return ()
        page = floor.list_notes(before=boundary["id"], limit=MAX_BACK)
        if not page.ok:
            raise OSError("notes unavailable")
        return tuple(note["request_id"] for note in reversed(page.data["notes"]) if note.get("request_id"))
    return recent
