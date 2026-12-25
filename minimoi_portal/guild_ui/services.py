"""The service bundle the real Shop floor is registered with, and its ready() check.

ready() checks configuration only (review S9): the queue path is set, its
folder may be written by this process (the queue store's own rule, M2), and
the folder is writable for the journal and lock. Whether the queue file can
be read right now is a run-time question, answered on every read as live or
unknown, so a bad file shows *unknown* instead of taking the page down.

The floor store (notes, post-its, Continue) is never touched here: a
database that is down or not yet migrated makes those zones read
"unavailable" at run time, and the rest of the floor, Save included, keeps
working.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable

from domains.guild import queue_store as qs

from .adapters import DbHistory, LiveBuildQueue, LiveSessions, NotInstrumented, OperationsProbe
from .mc import CachedHealth, MasterCraftsmanBackend, OffBackend
from .stores import DEFAULT_FLOOR, FloorStores

GREY_SOURCES = ("agents", "usage", "rollouts")


@dataclass
class Services:
    store: "qs.QueueStore"
    queue: LiveBuildQueue
    history: DbHistory
    systems: OperationsProbe
    sessions: LiveSessions
    floor: FloorStores | None = None
    not_instrumented: dict = field(default_factory=dict)
    audit: Callable | None = None   # (item_id, old, new, note) -> "ok" | "skipped"; may raise
    # Master Craftsman (MINIMOI_GUILD_MC). ready() never checks it: an MC
    # problem shows as "unavailable" on the floor and never fails the mount.
    mc: MasterCraftsmanBackend = field(default_factory=OffBackend)
    mc_health: CachedHealth | None = None
    mc_turns: bool = False      # the environment's turn gate (MINIMOI_GUILD_MC_TURNS); off by default
    mc_stream: bool = False     # the streaming switch (MINIMOI_GUILD_MC_STREAM); code default off, staging on
    # The Chief of Staff's operation client for owner notes and reminders (mc/cos.py operations_from_env; A4-3): built from
    # COS_BACKEND at mount, whichever backend MC chats through; None where CoS is not configured. owner_actions.cos_for
    # chooses: MC on CoS keeps using that backend, so this is read only when MC chats through another runtime.
    cos_operations: object = None
    # The Media library's files (Guild 1.1 slice 3): MINIMOI_MEDIA_DIR, a host
    # bind mount on staging. A missing folder makes uploads "unavailable";
    # it never fails the mount.
    media_dir: str | None = None
    # The durable MC turn ledger (issue #346; mc/turn_ledger.py). Used only when the mount's
    # MINIMOI_MC_TURN_LEDGER is "1" (mc/ledger_gate.py); otherwise never touched.
    turn_ledger: object = None

    def __post_init__(self):
        if self.mc_health is None or self.mc_health.backend is not self.mc:
            self.mc_health = CachedHealth(self.mc)

    def ready(self) -> list[str]:
        problems = []
        if not self.store.path:
            return ["GUILD_QUEUE_PATH is not set"]
        problem = self.store.write_problem()
        if problem:
            problems.append(problem)
        elif not os.access(self.store.folder, os.W_OK):
            problems.append("the queue folder is not writable (journal and lock)")
        for name in GREY_SOURCES:
            if name not in self.not_instrumented:
                problems.append(f"no source bound for the {name} light")
        if self.floor is None:
            problems.append("no floor store bound (notes, post-its, Continue)")
        return problems


def build_services(*, queue_path: str | None, operations_status_url: str | None = None,
                   records_db: str | None = None, database_url: Callable[[], str | None] = lambda: None,
                   audit: Callable | None = None, http_get: Callable | None = None,
                   db_connect: Callable | None = None, store: "qs.QueueStore | None" = None,
                   floor: FloorStores | None = None, floor_key: str = DEFAULT_FLOOR,
                   mc: MasterCraftsmanBackend | None = None, mc_turns: bool = False,
                   mc_stream: bool = False, media_dir: str | None = None, cos_operations: object = None) -> Services:
    store = store or qs.QueueStore(queue_path)
    return Services(
        store=store,
        queue=LiveBuildQueue(store),
        history=DbHistory(database_url, connect=db_connect),
        systems=OperationsProbe(operations_status_url, http_get=http_get),
        sessions=LiveSessions(records_db),
        floor=floor or FloorStores(database_url, connect=db_connect, floor=floor_key),
        not_instrumented={name: NotInstrumented(name) for name in GREY_SOURCES},
        audit=audit,
        mc=mc or OffBackend(),
        mc_turns=bool(mc_turns),
        mc_stream=bool(mc_stream),
        cos_operations=cos_operations,
        media_dir=media_dir or os.environ.get("MINIMOI_MEDIA_DIR") or "/app/runtime/media",
        turn_ledger=_turn_ledger(database_url, db_connect),
    )


def _turn_ledger(database_url, db_connect):
    """The ledger shares the floor's database; its worker name is diagnostics only (never authority)."""
    import secrets
    import socket
    from .mc.turn_ledger import TurnLedger
    worker = f"{socket.gethostname()[:40]}/{os.getpid()}/{secrets.token_hex(4)}"
    from core.lead_wake.admission import configured_split
    split = configured_split(os.environ, "mc")
    pair = os.environ.get("MC_RELAY_CHAT_PAIR", "0")
    if pair not in ("0", "1") or (pair == "1" and not split):
        raise RuntimeError("MC chat pair requires staging standby split admission")
    return TurnLedger(database_url, connect=db_connect, worker=worker,
                      split=split, pair=pair == "1")
