"""Speaker attribution from structure and positive owner evidence. A user role is not enough."""
from __future__ import annotations

INJECTED_ORIGINS = frozenset({
    "injected_notice", "platform_notice", "notice", "tool_handback", "tool_result",
    "coordination", "forwarded", "worker_assignment",
})
# Another agent's words placed in this chat. Never the owner's, and never this chat's assistant's own.
COPIED_ORIGINS = frozenset({"agent_copy", "copied_agent"})
# The only origins that count as positive evidence that the owner wrote a line. Anything else, including a missing or
# blank origin, proves nothing about authorship (Codex's independent check, 29 Dec: both became "human").
OWNER_ORIGINS = frozenset({"owner", "local_top_level_user_line"})
WORKER_CLASSES = frozenset({"subagent", "worker", "side"})
INJECTED_PREFIXES = (
    "<system_notification>",
    "<system_reminder>",
    "<user_query>",  # not injected; listed only so the scanner can skip the name
    "SYSTEM NOTICE:",
    "[platform notice]",
)

HUMAN = "human"
ASSISTANT = "assistant"
SYSTEM = "system"
COORDINATION = "coordination"
REPORTED = "reported"
UNVERIFIED = "unverified"      # a user-role line whose author the source does not establish


def _leading_injected(text: str) -> bool:
    head = text.lstrip()
    return any(head.startswith(p) for p in (
        "<system_notification>",
        "<system_reminder>",
        "SYSTEM NOTICE:",
        "[platform notice]",
        "<tool_handback>",
    ))


def attribute_turn(*, role: str | None, origin: str | None, session_class: str | None,
                   top_level: bool, text: str, reported: bool = False) -> tuple[str, str]:
    """Return (speaker, speaker_basis).

    ``human`` needs positive evidence from the source: an explicit owner origin, on a top-level line, in a session whose
    class the source itself gives as dialogue. No default stands in for any of the three. A user-role line that lacks
    one of them is kept, as ``unverified`` with the reason as its basis: it is never counted as an owner turn and never
    clears the missing-owner-messages gap. A human label by itself authorises nothing downstream."""
    origin_blank = isinstance(origin, str) and not origin.strip()
    origin_l = (origin or "").strip().lower() or None if isinstance(origin, str) or origin is None else "unreadable"
    role_l = (role or "").strip().lower() or None if isinstance(role, str) or role is None else None
    klass = (session_class or "").strip().lower() or None if isinstance(session_class, str) or session_class is None else None
    if klass == "unknown":
        klass = None

    if reported or origin_l == "reported":
        return REPORTED, "reported_decision"
    if origin_l in COPIED_ORIGINS:
        return COORDINATION, "copied_agent_words"
    if origin_l in INJECTED_ORIGINS or _leading_injected(text or ""):
        if origin_l in {"coordination", "worker_assignment"} or klass in WORKER_CLASSES:
            return COORDINATION, origin_l or "worker_assignment"
        if origin_l == "forwarded":
            return SYSTEM, "forwarded_text"
        if origin_l in {"tool_handback", "tool_result"}:
            return SYSTEM, "tool_handback"
        # The basis never repeats an origin that the text contradicts ("owner" on a line that opens as a notice).
        return SYSTEM, origin_l if origin_l in INJECTED_ORIGINS else "injected_notice"
    if role_l == "assistant":
        return ASSISTANT, "role:assistant"
    if role_l == "system":
        return SYSTEM, "role:system"
    if klass in WORKER_CLASSES:
        if role_l == "user":
            return COORDINATION, "worker_assignment"
        return COORDINATION, f"session_class:{klass}"
    if role_l == "user":
        if klass is None:
            return UNVERIFIED, "user_role_session_class_missing"
        if klass != "dialogue" or not top_level:
            return COORDINATION, "user_role_without_owner_evidence"
        if origin_blank:
            return UNVERIFIED, "user_role_origin_blank"
        if origin_l is None:
            return UNVERIFIED, "user_role_origin_missing"
        if origin_l in OWNER_ORIGINS:
            return HUMAN, "local_top_level_user_line"       # the rule C9 names: top level, dialogue, owner origin, all explicit
        return UNVERIFIED, "user_role_origin_not_owner"
    return SYSTEM, "unknown_role"
