"""Durable refusal diagnostics, including calls refused before admission (#681).

No arguments, session keys, provider output or proposed public text are retained.
Only a freshly resolved live binding may receive a platform note. This never
admits a call, consumes quota, creates a proposal, or invokes a tool again.
"""
from __future__ import annotations

import logging
from uuid import uuid4

from . import binding, catalogue

_log = logging.getLogger("mc_tools")


def _identifier(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def record(service, name, answer, **context):
    from .service import REFUSED_WORDS

    code = answer.get("code")
    code = code if code in REFUSED_WORDS else "tool_refused"
    tool = name if isinstance(name, str) and name in catalogue.TOOLS else "unknown"
    reason = REFUSED_WORDS.get(code, "MiniMoi refused that safely. Nothing was done.")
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
    except Exception:
        # A diagnostic failure cannot turn a safe refusal into an unknown action outcome.
        _log.warning("mc tools: pre-admission refusal not recorded")
        answer["data"] = {**answer.get("data", {}), "refusal_recorded": False}
        return
    answer["data"] = {**answer.get("data", {}), "refusal_recorded": True, "refusal_id": refusal_id}
    if live is not None and service.show is not None:
        try:
            service._show(live.conversation_id, "tool-refusal-" + refusal_id,
                          f"Tool request refused ({code}): {reason}", owner_turn=live.note_request_id)
        except Exception:
            _log.warning("mc tools: recorded refusal could not be shown")


def for_turn(conn, *, principal, environment, ledger_id, generation, conversation_id, note_id):
    """Fixed reasons for exactly one owner turn, never another turn or raw tool output."""
    from .service import REFUSED_WORDS
    with conn.cursor() as cur:
        cur.execute("""SELECT r.code FROM guild.mc_tool_refusals r
            JOIN guild.mc_tool_turns t ON t.ledger_id=r.ledger_id AND t.claim_generation=r.claim_generation
            WHERE r.principal=%s AND r.environment=%s AND r.ledger_id=%s AND r.claim_generation=%s
              AND t.principal=%s AND t.conversation_id=%s AND t.note_request_id=%s
            ORDER BY r.recorded_at, r.refusal_id LIMIT 20""",
            (principal, environment, ledger_id, generation, principal, conversation_id, note_id))
        codes = [row[0] for row in cur.fetchall()]
    return [f"Platform: in this reply, a tool request of MC's was refused ({code}): {REFUSED_WORDS[code]}"
            for code in dict.fromkeys(codes) if code in REFUSED_WORDS]
