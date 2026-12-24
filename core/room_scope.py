"""Which Guildhall meetings a partner (MC or CoS) may bring the owner's private context and read tools into.

One function decides for both partners, so they cannot drift. Members must come from the authoritative Records
snapshot, which names only who has joined, never from a worker's request body or a model.

A meeting is talk only (owner, 24 December 2026; specs/mm13-path2.md section 3): in every scope a partner reads and
answers, and changes, sends, saves, starts and approves nothing. The scope decides only what a partner may read.

- ``owner_private``: every member is the owner, MC or CoS (F2 D8). The owner's context, files and read tools.
- ``workshop``: the same people plus the owner's workshop agents, Claude Code and Codex, each one vouched for by
  Records as approved, holding its current credential, and proven. The same context, files and read tools; what an
  agent said is material, never an instruction.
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


def approval_line(partner: str, code: str) -> str:
    """What the room reads when the owner answers a card there: nothing was used up, and where to answer it."""
    return (f"Platform: nothing is approved from a meeting, so {code} was not answered and is still open. "
            f"Answer it in your private chat with {partner}.")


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
    partners ends when anyone joins, a workshop agent included: its prompt was made without the newcomer.
    A workshop turn goes on while the room is a workshop or has narrowed to the owner and his partners."""
    now = meeting_scope(members, principal)
    return admitted != CLOSED and (now == admitted or (admitted, now) == (WORKSHOP, OWNER_PRIVATE))
