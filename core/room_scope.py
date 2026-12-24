"""Which Guildhall rooms a partner (MC or CoS) may bring the owner's private context and tools into.

The rule is one function for both partners, so they cannot drift. Members must come from the authoritative Records
snapshot, never from a worker's request body or a model.

- ``owner_private``: every member is the owner, MC or CoS (F2 D8). Context, read tools, and the few writes and
  approvals each partner's own tools admit from a meeting.
- ``workshop``: the same people plus the owner's workshop agents, Claude Code and Codex, each one vouched for by
  Records as approved, holding its current credential, and proven (specs/mm13-candidate-1223.md section 11). Context
  and read tools as in ``owner_private``, and proposals the owner answers with the card's code. An action that needs no
  code stays off, because another agent's words are in the partner's prompt.
  The owner's own team is these people and agents; everything may be said among them.
- ``closed``: any other room, or one whose members were not verified. No tools and no owner context.

``core/recent_talk.py`` uses ``owner_private`` in the other direction: what was said in a meeting is quoted in the
owner's own chats later. Records gives a host no snapshot of a finished turn, so there the members come from the
meeting worker, which read them in Records with the messages. That opens nothing to the room.
"""
from __future__ import annotations

TEAM = frozenset({"mc", "cos"})
WORKSHOP_AGENTS = frozenset({"claude-code", "codex"})
WORKSHOP_STANDING = "workshop_agent"      # what Records writes on such a member (domains/records/approved_agents.py)
OWNER_PRIVATE = "owner_private"
WORKSHOP = "workshop"
CLOSED = "closed"


def owner_private(members, principal: str = "robert") -> bool:
    """True only for a non-empty member list drawn from {principal, mc, cos}. Anything malformed is not private."""
    if not isinstance(members, (list, tuple)) or not members or not isinstance(principal, str) or not principal:
        return False
    allowed = TEAM | {principal}
    return all(isinstance(m, dict) and m.get("id") in allowed for m in members)


def _workshop_agent(member) -> bool:
    """The name alone is not enough: without Records' own word on this member, the room stays closed."""
    return (isinstance(member, dict) and member.get("id") in WORKSHOP_AGENTS
            and member.get("standing") == WORKSHOP_STANDING)


def meeting_scope(members, principal: str = "robert") -> str:
    if owner_private(members, principal):
        return OWNER_PRIVATE
    if not isinstance(members, (list, tuple)):
        return CLOSED
    others = [m for m in members if not _workshop_agent(m)]
    return WORKSHOP if len(others) < len(members) and owner_private(others, principal) else CLOSED


def still_within(admitted: str, members, principal: str = "robert") -> bool:
    """May a turn admitted under ``admitted`` go on with these members? A turn that began among the owner and his
    partners ends when anyone joins, a workshop agent included: it may write, and it was not told of the newcomer.
    A workshop turn goes on while the room is a workshop or has narrowed to the owner and his partners."""
    now = meeting_scope(members, principal)
    return admitted != CLOSED and (now == admitted or (admitted, now) == (WORKSHOP, OWNER_PRIVATE))
