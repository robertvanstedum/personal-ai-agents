"""INIT-2026-0036. Short-lived source answers and durable Stop notes for the two tutors."""
from concurrent.futures import ThreadPoolExecutor
from core import platform_ids
from hashlib import sha256
import json
import time

from .session_files import read_document, write_document


class StopNotes:
    """Access only under the tutor rights lock. One receiver owns this tutor."""
    def __init__(self, directory, clock=time.time):
        self.path = directory / ".tutor-stops.json"
        self.clock = clock
        self.active = {}

    @staticmethod
    def key(ctx):
        p, o = ctx.profile, ctx.origin
        scope = [p.installation, p.environment, p.domain, p.principal, p.numeric_user_id,
                 p.actor, o.conversation_id, o.turn_id]
        return sha256(json.dumps(scope).encode()).hexdigest()

    def _notes(self):
        try:
            return read_document(self.path)
        except FileNotFoundError:
            return {}

    def stop(self, ctx):
        now = self.clock()
        notes = {k: t for k, t in self._notes().items() if k in self.active or t > now}
        notes[self.key(ctx)] = now + 60
        write_document(self.path, notes)

    def live(self, ctx):
        key = self.key(ctx)
        until = self._notes().get(key)
        return until is None or (key not in self.active and until <= self.clock())

    def start(self, ctx):
        key = self.key(ctx)
        self.active[key] = self.active.get(key, 0) + 1

    def finish(self, ctx):
        key = self.key(ctx)
        self.active[key] -= 1
        if not self.active[key]:
            del self.active[key]


class SourceAnswers:
    """Ask outside all locks. Use immutable per-request decisions inside the disclosure guard."""
    names = {"cos": "Chief of Staff", "mc": "Master Craftsman"}

    def __init__(self, hosts, reader, clock=time.monotonic):
        self.hosts, self.reader, self.clock = hosts, reader, clock
        self.down = set()
        self.allowed = set()
        self.until = 0

    def _ask(self, seat, group):
        ask = self.hosts.get(seat)
        if ask is None:
            return None
        allowed, until = set(), None
        started = self.clock()
        for start in range(0, max(1, len(group)), 100):
            if self.clock() - started >= 2:
                return None
            batch = group[start:start+100]
            queries = [dict(conversation_id=r.request.origin.conversation_id,
                            requesting_turn=r.request.requesting_turn,
                            turns=[t.turn_id for t in r.request.turns]) for r in batch]
            if not queries:
                # The signed protocol requires a nonempty batch. Never leak whether
                # this host had matches through the presence of an outage warning.
                queries.append(dict(conversation_id=platform_ids.make("cnv"),
                                    requesting_turn=platform_ids.make("trn"), turns=[platform_ids.make("trn")]))
            try:
                result = ask(self.reader, queries)
            except Exception:
                return None
            if until is None:
                until = self.clock() + 5
            if (type(result) is not list or len(result) != len(queries)
                    or any(type(v) is not bool for v in result)):
                return None
            allowed.update((r.exchange_id, r.fingerprint) for r, ok in zip(batch, result) if ok)
        return allowed, until

    def refresh(self, records):
        """Ask both hosts concurrently outside all tutor locks. Expire at the earliest answer."""
        self.down.clear()
        self.allowed.clear()
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = {seat: pool.submit(self._ask, seat, [r for r in records if r.request.origin.partner == seat])
                     for seat in self.names}
            results = {seat: call.result() for seat, call in calls.items()}
        self.until = self.clock() + 5
        for seat, result in results.items():
            if result is None:
                self.down.add(seat)
            else:
                allowed, until = result
                self.allowed.update(allowed)
                self.until = min(self.until, until)

    def permits(self, record):
        return (self.clock() < self.until and record.request.origin.partner not in self.down
                and (record.exchange_id, record.fingerprint) in self.allowed)

    def notice(self, value):
        if "exchange" in value or not self.down:
            return value
        warnings = [name + "'s saves cannot be checked right now." for seat, name in self.names.items()
                    if seat in self.down]
        return dict(value, message=" ".join([value["message"], *warnings]))
