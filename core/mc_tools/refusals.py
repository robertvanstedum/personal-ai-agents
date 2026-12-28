"""Durable refusal diagnostics, including calls refused before admission (#681).

No arguments, session keys, provider output or proposed public text are retained.
Only a freshly resolved live binding may receive a platform note. This never
admits a call, consumes quota, creates a proposal, or invokes a tool again.
"""
from __future__ import annotations

import logging
import re
from uuid import uuid4

from . import binding, catalogue

_log = logging.getLogger("mc_tools")


def _identifier(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


CODE = re.compile(r"[a-z0-9_]{1,64}")      # the table's own check on code
# A code with no words of its own is kept and named; the answer's text is not (it may hold provider output), so the room
# and the platform note say only this (chain break 72: a refused GitHub read showed only "tool_refused ... Nothing was
# done", and seven of eight staging refusals had lost their code).
OTHER_WORDS = "MiniMoi refused that safely; the code names the reason. Nothing was done."
# What the owner reads in the conversation: what happened, in words. The code follows as a reference, never as the message.
OWNER_WORDS = {
    "vault_timeout": "The Vault search timed out, so nothing is known about what the Vault holds.",
    "vault_connection_failed": "The Vault service could not be reached, so nothing was searched.",
    "vault_unavailable": "The Vault search did not answer.",
    "vault_rate_limited": "There were too many Vault searches in one minute.",
    "vault_index_unavailable": "The Vault's index is not ready, so nothing was searched.",
    "vault_unauthorized": "Master Craftsman has no access to the Vault here, so nothing was searched.",
    "vault_arguments_invalid": "The Vault did not accept the search words or dates.",
    "register_writer_domain_changed": "The work register belongs to another machine's start, so nothing was saved.",
    "register_busy": "The work register was busy, so nothing was saved.",
    "register_refused": "The work register did not accept it.",
    "build_log_refused": "The Build Log refused it, so nothing was added.",
    "thread_reference_invalid": "That is not a work thread reference, so nothing was read.",
    "thread_not_found": "Master Craftsman is on no work thread with that reference.",
    "thread_message_not_found": "The work thread has no message with that number.",
    "note_reference_invalid": "That is not a note's reference, so nothing was read.",
    "note_not_found": "The copy of the agents' notes here has no note with that reference.",
    "thread_not_lead": "Master Craftsman does not lead that work thread, so nothing was sent.",
    "thread_not_open": "That work thread is stopped or concluded, so nothing was sent.",
    "thread_ask_refused": "The work thread did not take the ask, so nothing was sent.",
    "thread_ask_unconfirmed": "It could not be confirmed whether the ask reached the work thread.",
    "escalations_off": "Escalations are not switched on here, so nothing was raised.",
    "escalation_limit": "Master Craftsman raised as many as he can in an hour, so this one was not raised.",
    "escalation_not_found": "There is no escalation with that number.",
    "escalation_closed": "That escalation is already settled.",
    "escalation_by_rule": "The platform raised that escalation and settles it itself.",
    "escalation_not_yours": "Master Craftsman can close or re-level only what he raised.",
    "escalation_refused": "The escalation record did not take it, so nothing changed.",
    "escalation_unconfirmed": "It could not be confirmed whether the escalation was recorded.",
    "next_steps_off": "Next steps are not switched on here, so nothing was sent.",
    "work_requests_off": "Work requests are switched off here, so an agent can only answer, and nothing was sent.",
    "work_request_unsuitable": "A reply to an agent's question and a paired check can't be a work request, so nothing was sent.",
    "agent_unavailable": "An agent it named can't be asked here, so nothing was sent.",
    "host_not_found": "Nothing exists at that path on the host; the read was not refused for any other reason.",
    "not_found": "What was asked for was not found.",
    "rate_limited": "The service's request limit is reached.",
    "unreachable": "The service could not be reached.",
    "not_permitted": "Master Craftsman has no access to that.",
    "unauthenticated": "The service did not accept the sign-in.",
    "unreadable": "The service's answer could not be read.",
    "artifact_id_unknown": "The save named a working document that does not exist, so that attempt saved nothing.",
    "artifact_id_missing": "The save did not say which working document to revise, so that attempt saved nothing.",
    "artifact_revision_conflict": "The save did not match the document's current revision, so that attempt saved "
                                  "nothing and the document is unchanged.",
    "tool_meeting_read_only": "Nothing is changed from a meeting. Ask for it in your private chat with MC, and confirm it there.",
    "source_changed": "What was asked for does not match what GitHub holds now, so nothing was read.",
}
# Refusals the model is told to correct in the same turn: their words speak of that attempt, never of the whole reply.
SAVE_WORDS = {code: OWNER_WORDS[code] for code in ("artifact_id_unknown", "artifact_id_missing",
                                                 "artifact_revision_conflict")}
# These end after something may already have been written: never "nothing was done" for them.
NOT_CONFIRMED = "It could not be confirmed that this was done; look before asking for it again."
_UNSURE_ENDS, _UNSURE_CODES = ("not_verified", "_unconfirmed"), ("artifact_readback_mismatch",)
UNWORDED = "MiniMoi did not accept it."


def owner_words(code):
    from .service import REFUSED_WORDS
    if "uncertain" in code or code.endswith(_UNSURE_ENDS) or code in _UNSURE_CODES:
        return NOT_CONFIRMED
    if code in OWNER_WORDS:
        return OWNER_WORDS[code]
    if code.startswith("register_"):
        return OWNER_WORDS["register_refused"]
    if code in REFUSED_WORDS:
        # Their first sentence says what happened; what follows is written to Master Craftsman, not to the owner.
        first = REFUSED_WORDS[code].split(". ")[0].rstrip(".")
        return first + "."
    return UNWORDED


def owner_line(code, name=None, arguments=None):
    label = catalogue.tool_label(name)
    which = f": {label}" if label else ""
    words = " ".join(w for w in (owner_words(code), catalogue.argument_words(arguments)) if w)
    return f"One of Master Craftsman's requests did not go through{which}. {words} (reference: {code})"


def again_line(code, name=None):
    label = catalogue.tool_label(name)
    which = f" ({label})" if label else ""
    return (f"Master Craftsman sent that request{which} again in this reply and it was refused again for the same "
            f"reason. Further repeats are not listed. (reference: {code})")


def reason_words(code):
    from .service import REFUSED_WORDS
    return SAVE_WORDS.get(code) or REFUSED_WORDS.get(code, OTHER_WORDS)


def record(service, name, answer, **context):
    code = _identifier(answer.get("code"), CODE) or "tool_refused"
    tool = name if isinstance(name, str) and name in catalogue.TOOLS else "unknown"
    refusal_id, live = str(uuid4()), None
    try:
        with service._tx() as conn:
            try:
                live = binding.resolve(conn, **context, allowed_agents=service.allowed_agents,
                                       principal=service.principal, environment=service.environment, wait_s=0)
            except binding.NotBound:
                pass  # Keep the refusal, but never attach it to an unverified conversation.
            run = _identifier(context.get("run_id"), binding.RUN_ID)
            call = _identifier(context.get("tool_call_id"), binding.TOOL_CALL_ID)
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO guild.mc_tool_refusals
                    (refusal_id, principal, environment, tool, code, run_id, tool_call_id,
                     ledger_id, claim_generation)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (principal, environment, run_id, tool_call_id, code) DO NOTHING
                    RETURNING refusal_id""",
                    (refusal_id, service.principal, service.environment, tool, code, run, call,
                     live.ledger_id if live else None, live.generation if live else None))
                row = cur.fetchone()
                if row is None:
                    cur.execute("""SELECT refusal_id FROM guild.mc_tool_refusals
                        WHERE principal=%s AND environment=%s AND run_id=%s AND tool_call_id=%s AND code=%s""",
                        (service.principal, service.environment, run, call, code))
                    row = cur.fetchone()
                refusal_id = str(row[0])
                first = refusal_id
                if live is not None:
                    # One line for the owner per tool and reason in a reply, however often the model repeats the call
                    # (issue 1019: nine identical lines). The lock makes calls sent at once agree on which was first.
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                                (f"mc-tool-refusal:{live.ledger_id}:{live.generation}:{tool}:{code}",))
                    cur.execute("""SELECT refusal_id FROM guild.mc_tool_refusals
                        WHERE principal=%s AND environment=%s AND ledger_id=%s AND claim_generation=%s AND tool=%s
                          AND code=%s ORDER BY recorded_at, refusal_id LIMIT 1""",
                        (service.principal, service.environment, live.ledger_id, live.generation, tool, code))
                    found = cur.fetchone()
                    first = str(found[0]) if found else refusal_id
    except Exception:
        # A diagnostic failure cannot turn a safe refusal into an unknown action outcome.
        _log.warning("mc tools: pre-admission refusal not recorded")
        answer["data"] = {**answer.get("data", {}), "refusal_recorded": False}
        return
    answer["data"] = {**answer.get("data", {}), "refusal_recorded": True, "refusal_id": refusal_id}
    if live is not None and service.show is not None:
        try:
            if first == refusal_id:
                service._show(live.conversation_id, "tool-refusal-" + refusal_id,
                              owner_line(code, tool, (answer.get("data") or {}).get("arguments")),
                              owner_turn=live.note_request_id)
            else:                                  # the same note key each time: the platform keeps one note
                service._show(live.conversation_id, "tool-refusal-again-" + first, again_line(code, tool),
                              owner_turn=live.note_request_id)
        except Exception:
            _log.warning("mc tools: recorded refusal could not be shown")


def for_turn(conn, *, principal, environment, ledger_id, generation, conversation_id, note_id):
    """Fixed reasons for exactly one owner turn, never another turn or raw tool output. When the same tool was done
    after its last such refusal, the line says so, or a true "Saved as ..." would stand beside a line that denies it. It
    never says the later call was the same request, which the record cannot show."""
    with conn.cursor() as cur:
        cur.execute("""SELECT r.tool, r.code, EXISTS (SELECT 1 FROM guild.mc_tool_admissions a
                WHERE a.ledger_id=r.ledger_id AND a.claim_generation=r.claim_generation AND a.tool=r.tool
                  AND a.result_status='done' AND a.admitted_at > r.recorded_at)
            FROM guild.mc_tool_refusals r
            JOIN guild.mc_tool_turns t ON t.ledger_id=r.ledger_id AND t.claim_generation=r.claim_generation
            WHERE r.principal=%s AND r.environment=%s AND r.ledger_id=%s AND r.claim_generation=%s
              AND t.principal=%s AND t.conversation_id=%s AND t.note_request_id=%s
            ORDER BY r.recorded_at, r.refusal_id LIMIT 20""",
            (principal, environment, ledger_id, generation, principal, conversation_id, note_id))
        rows = {(row[0], row[1]): row[2] for row in cur.fetchall()}      # in time order: the last refusal decides
    return [f"Platform: in this reply, a tool request of MC's was refused "
            f"({f'{tool}, ' if tool in catalogue.TOOLS else ''}{code}): {reason_words(code)}"
            f"{' A later request with the same tool in this reply was done.' if done_later else ''}"
            for (tool, code), done_later in rows.items() if _identifier(code, CODE)]
