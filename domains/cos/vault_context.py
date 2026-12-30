"""Record status follows specs/partner-decision-memory-p2.md.
Chief of Staff's Vault search on demand (#841): the ``cos_vault`` tool, and the citation check on the reply that used it.

Nothing here runs before the agent. The agent asks through the bound listener when the conversation, its memory and the
current records do not answer. The platform decides which turns may ask, from the turn's binding and the chat's own record,
never from the model:

- a turn the owner started on the CoS page, typed or through direct voice; never Telegram or a relayed message;
- a meeting of the owner and his partners, with or without his approved workshop agents (``core.room_scope``), as Master
  Craftsman may. The binding exists only for such a room, and the listener drops the result if the room changed meanwhile;
- the chat is ``source_ref.conversation_id`` (``cosc-…``), never ``audience``, which is ``owner`` for the first chat;
- a UAT chat is refused;
- a Private chat, or one whose record cannot be read, asks with the private mark (#532): the service then logs the query
  without its words or record ids.

``TurnEvidence`` holds each search's result for the length of its turn. After the reply, ``call_with_citations`` checks
``[VAULT_SYNTHESIS]`` text against what this turn's searches returned, then drops them. Caller grants and transport belong to
the Ask consumer and service. The tool is off unless the Vault URL and token are both set.
"""
from __future__ import annotations

import dataclasses
import re
import threading
from types import SimpleNamespace

from core.decision_memory import RECORD_GUIDE
from core.room_scope import OWNER_PRIVATE, WORKSHOP

MAX_QUERY = 200
WAIT_S = 15.0                                  # as MC's search (#863); the agent's own limit for a tool call is 30 s
SYNTHESIS = re.compile(r"\[VAULT_SYNTHESIS\](.*?)\[/VAULT_SYNTHESIS\]", re.S)
SYNTHESIS_RULE = (
    "When synthesizing the retrieved Vault passages, wrap only that synthesis "
    "in [VAULT_SYNTHESIS]...[/VAULT_SYNTHESIS] and cite a retained file:line "
    "range for every claim sentence. Copy the retained passage file field exactly, "
    "including its directory prefix; do not shorten it to a basename. Keep "
    "each citation in the same sentence as its claim, at the end of that sentence: write "
    "'The notebook was indigo (sessions-raw/a/b.md:51).', never the claim in one sentence and "
    "'The source is ...' in the next; a sentence without its own citation is marked unsupported. "
    "Cite separate lines as separate references (b.md:51 and b.md:54) or as a range (b.md:51-54). "
    "Keep current tool/web answers and other reasoning "
    "outside this block. These markers are removed before the reply is shown."
)

HISTORY = ("These passages are history: what was said then, never the current state of anything. If a current record "
           "disagrees, the current record wins.")
UNAVAILABLE = ("The Vault could not be read, so nothing is known about what it holds. Say that the Vault could not be read; "
               "do not say that nothing was found.")
# What went wrong, by the consumer's fixed code: the tool's code, and the sentence said before UNAVAILABLE (#863). One code for
# every failure made a slow search look like a refused one.
KINDS = {
    "timeout": ("vault_timeout", f"The Vault was asked, but it did not answer within {WAIT_S:.0f} seconds: a timeout, not a refusal."),
    "connection_failed": ("vault_connection_failed", "The Vault service could not be reached, so nothing was searched."),
    "rate_limited": ("vault_rate_limited", "There were too many Vault searches this minute, so this one was not run."),
    **dict.fromkeys(("unauthorized", "tier_not_permitted"),
                    ("vault_unauthorized", "The Vault refused Chief of Staff's access, so nothing was searched.")),
    **dict.fromkeys(("registry_unavailable", "index_missing", "index_incompatible", "pin_mismatch"),
                    ("vault_index_unavailable", "The Vault is running, but its index or access list is not ready.")),
}
TIMED_OUT = SimpleNamespace(status="unavailable", code="timeout", built=None)
NOT_HERE = "The Vault is not available in this conversation, so nothing was searched."
NOT_CHECKED = "\n\nVault citations could not be checked for this synthesis."


class _Search:
    """One admitted call. ``settled`` is set once, with the result or None; a result after that is dropped."""

    def __init__(self):
        self.settled = threading.Event()
        self.result = None


class TurnEvidence:
    """The searches of each live turn, by turn id. Only an open turn can search, and closing it drops everything it held."""

    def __init__(self):
        self._lock = threading.Lock()
        self._turns: dict[str, dict[str, _Search]] = {}

    def open(self, turn_id: str) -> None:
        with self._lock:
            self._turns[turn_id] = {}

    def is_open(self, turn_id: str) -> bool:
        with self._lock:
            return turn_id in self._turns

    def search(self, turn_id: str, call_id: str) -> tuple[_Search | None, bool]:
        """(the call's search, True when this caller must run it). None: the turn is not open. A repeated host call id gets
        the search already made for it."""
        with self._lock:
            calls = self._turns.get(turn_id)
            if calls is None:
                return None, False
            if call_id in calls:
                return calls[call_id], False
            calls[call_id] = _Search()
            return calls[call_id], True

    def settle(self, search: _Search, result) -> None:
        with self._lock:
            if not search.settled.is_set():
                search.result = result
                search.settled.set()

    def close(self, turn_id: str) -> list:
        """The turn's finished results that hold passages, in the order they were asked."""
        with self._lock:
            calls = self._turns.pop(turn_id, {})
            return [s.result.built for s in calls.values() if s.result is not None and _passages(s.result)]


def _passages(result) -> int:
    return result.built.report.get("passages_prepared", 0) if result.built is not None else 0


def _may_search(context: dict) -> bool:
    binding = context.get("binding") if isinstance(context.get("binding"), dict) else {}
    return ((binding.get("origin"), context.get("meeting_scope")) in (
                ("owner", None), ("meeting", OWNER_PRIVATE), ("meeting", WORKSHOP))
            and context.get("record_mode") != "off_record")


def call_with_citations(backend, prompt, context, tool_policy, *, evidence: TurnEvidence) -> str:
    """One agent turn. The prompt and system prompt pass through untouched; the Vault is asked only if the agent asks."""
    turn_id = (context.get("confer") or {}).get("receipt_id")
    built = []
    if isinstance(turn_id, str) and turn_id and _may_search(context):
        evidence.open(turn_id)
        try:
            reply = backend.call_backend(prompt, context, tool_policy)
        finally:
            built = evidence.close(turn_id)
    else:
        reply = backend.call_backend(prompt, context, tool_policy)
    return check_citations(reply, built)


def check_citations(reply: str, built: list) -> str:
    """The reply with its ``[VAULT_SYNTHESIS]`` text checked against every range this turn's searches returned. Other text is
    not a Vault synthesis and is not checked. Passages stay in the agent's session, so a later turn can write the marks
    without a search of its own: then there is nothing to check against, and only the marks are removed."""
    def mark(match):
        text = match.group(1).strip()
        if not built:
            return text
        try:
            # A sentence may cite both searches, so every range goes into one list; each adjacent passage too.
            ranges = [hit for b in built for hit in (*b.citations["keyword"], *b.citations["meaning"], b.citations["adjacent"])
                      if hit.get("file")]
            merged = {"keyword": ranges, "meaning": [], "adjacent": {"none": "merged"}}
            return dataclasses.replace(built[0], citations=merged).mark_synthesis(text)
        except Exception:
            return text + NOT_CHECKED
    return SYNTHESIS.sub(mark, reply).replace("[VAULT_SYNTHESIS]", "").replace("[/VAULT_SYNTHESIS]", "")


def ask(query: str, *, private: bool, retrieve=None):
    """One call to the Vault, as every search here makes it. ``vault_check`` uses it too, so a release tries the real path."""
    if retrieve is None:
        from core.memory_ask.consumer import retrieve
    return retrieve(query, max_chars=6000, max_bytes=12000, private=private)


class CosVault:
    """``cos_vault``: one read-only operation, ``search``. ``serve`` answers {"status", "code", "message", "data"}."""

    def __init__(self, *, evidence: TurnEvidence, history, retrieve=None, wait_s: float = WAIT_S):
        self._evidence, self._history, self._retrieve, self._wait_s = evidence, history, retrieve, wait_s

    def serve(self, binding, operation: str, args: dict, *, call_id: str) -> dict:
        if operation != "search" or set(args) != {"query"}:
            return _refused("arguments_invalid", "Use search with a query, so nothing was searched.")
        query = args["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
            return _refused("arguments_invalid", f"The query must be 1 to {MAX_QUERY} characters, so nothing was searched.")
        private = self._private(binding)
        if private is None:
            return _refused("vault_not_here", NOT_HERE)
        search, mine = self._evidence.search(binding.turn_id, call_id)
        if search is None:
            return _refused("vault_not_here", NOT_HERE)
        if mine:
            threading.Thread(target=self._run, args=(search, query, private),
                             name="cos-vault-search", daemon=True).start()
        # The consumer refuses a late answer, but one blocked read can outlast its limit. The wait here is the limit the turn sees.
        if not search.settled.wait(self._wait_s):
            self._evidence.settle(search, TIMED_OUT)
        if not self._evidence.is_open(binding.turn_id):
            return _refused("turn_ended", "This turn has ended, so the search was dropped.")
        return _answer(search.result)

    def _private(self, binding):
        """Whether the query is marked private, or None: this turn may not search."""
        if (binding.origin, binding.scope) == ("meeting", "meeting"):
            return False                           # a meeting has no Private mode, and its room is the owner's own
        ref = binding.source_ref if isinstance(binding.source_ref, dict) else {}
        chat = ref.get("conversation_id")
        if (binding.origin, binding.scope) != ("owner", "owner") or not isinstance(chat, str) or not chat.startswith("cosc-"):
            return None
        try:
            record = self._history.conversation(chat)
        except Exception:
            record = None
        record = record if isinstance(record, dict) else {}
        return None if record.get("uat") else record.get("private") is not False

    def _run(self, search: _Search, query: str, private: bool) -> None:
        result = None
        try:
            result = ask(query, private=private, retrieve=self._retrieve)
            if result.status == "ok" and not isinstance(result.prompt_block, str):
                result = None
        except Exception:
            result = None                          # no detail: an error's text can hold the address or the query
        self._evidence.settle(search, result)


def _refused(code: str, message: str) -> dict:
    return {"status": "refused", "code": code, "message": message, "data": {}}


def _answer(result) -> dict:
    if result is None or result.status != "ok":
        code, why = KINDS.get(result.code if result is not None else "", ("vault_unavailable", ""))
        return _refused(code, f"{why} {UNAVAILABLE}".strip())
    found = _passages(result)
    if not found:
        return {"status": "done", "code": "no_passages", "data": {"passages": 0},
                "message": "The Vault returned no passage for this search.\n\n" + result.prompt_block}
    import os
    extra = ""
    if (os.getenv("MINIMOI_COS_FLOW") == "1" and os.getenv("MINIMOI_ENV") == "staging"
            and os.getenv("MINIMOI_ROLE") == "standby" and os.getenv("COS_STORE_ENVIRONMENT") == "dev"
            and os.getenv("BASE_URL") == "https://dev.minimoi.ai"):
        from core.partner_work.continuity import cos_guide
        extra = " " + cos_guide(result.prompt_block)
    return {"status": "done", "code": "ok", "data": {"passages": found},
            "message": f"{HISTORY} {RECORD_GUIDE} {SYNTHESIS_RULE}{extra}\n\n{result.prompt_block}"}


def from_environ(environ, *, evidence: TurnEvidence, history) -> CosVault | None:
    """The tool, when the Vault's URL and token are both set and CoS history is on. Otherwise None: the listener refuses it."""
    if history is None or not all(environ.get(k, "").strip() for k in ("MINIMOI_VAULT_ASK_URL", "MINIMOI_VAULT_ASK_TOKEN")):
        return None
    return CosVault(evidence=evidence, history=history)
