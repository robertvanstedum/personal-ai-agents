"""The parties the ledger knows: one entry each, so a new one is one line, not an edit to several tuples.

INIT-2026-0026 spec section 11 (rules L1 and L7) and issue 784. A party is someone a request can be addressed to. The entry says how it
is reached, not who it is:

* ``session``   an automated session connection or MC direct contact: the ledger can wake it (Claude Code, Codex).
* ``plan_app``  the owner opens it on his own plan and it reads and writes the ledger itself (Claude Chat, Grok). Nothing here can wake
                it, so a request to it is "waiting for the party" until it picks the request up, and the wait is shown with its age.

Plan use comes first. An API route is a later addition to an entry; it stays off until the spend cap, a signer and the owner's word
allow it (spec rules S and E). Nothing in this module calls any model or any service.

To add a party (for example Gemini): one ``Party(...)`` line below, then the tests that read this file run unchanged. The sender
names ``mc`` and ``robert`` are not parties: they can send, but a request is never addressed to them.
"""
from __future__ import annotations

from dataclasses import dataclass

REACH = ("session", "plan_app")


@dataclass(frozen=True)
class Party:
    name: str                               # the ledger id: lower case, the same everywhere
    label: str                              # how people say it
    reach: str                              # one of REACH
    can_attend_meetings: bool = False       # can sit in a meeting room (issue 807); declared, not yet used by the ledger
    needs_connected_folder: bool = False    # reads and writes through a folder the owner connects (Claude Chat)

    def __post_init__(self):
        if not self.name or self.name != self.name.lower() or " " in self.name:
            raise ValueError("a party name is lower case with no spaces")
        if self.reach not in REACH:
            raise ValueError(f"reach must be one of {REACH}")

    @property
    def wakeable(self) -> bool:
        return self.reach == "session"


PARTIES = (
    Party("claude-code", "Claude Code", "session"),
    Party("codex", "Codex", "session"),
    Party("grok-build", "Grok Build", "session", can_attend_meetings=True),
    Party("grok", "Grok", "plan_app"),
    Party("claude-chat", "Claude Chat", "plan_app", needs_connected_folder=True),
)

# Senders that are not parties.
SENDERS_ONLY = ("mc", "robert")


def names() -> tuple[str, ...]:
    return tuple(p.name for p in PARTIES)


def get(name: str) -> Party | None:
    return next((p for p in PARTIES if p.name == name), None)


def recipients() -> tuple[str, ...]:
    return names()


def actors() -> tuple[str, ...]:
    """Everyone who may appear on a request: Master Craftsman first, the parties, then the owner (the order the ledger always had)."""
    return ("mc",) + names() + ("robert",)


def connected() -> tuple[str, ...]:
    return tuple(p.name for p in PARTIES if p.wakeable)


def not_wakeable() -> tuple[str, ...]:
    return tuple(p.name for p in PARTIES if not p.wakeable)
