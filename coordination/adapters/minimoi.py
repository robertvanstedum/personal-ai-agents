"""MiniMoi host adapter. Only the host can create a conversation binding."""
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid5


@dataclass(frozen=True)
class Seat:
    binding_id: str
    seat: str
    origin: str
    client: object
    actions: frozenset[str]


class ReviewRoute:
    """Use one configured route per authority boundary. Never pass DSNs to prompts."""

    def __init__(self, *, route, bindings, permitted, seats, environment, principal, scope):
        self.route = UUID(str(route))
        self.bindings = bindings
        self.permitted = permitted
        self.seats = {s.binding_id: s for s in seats}
        if len(self.seats) != len(seats):
            raise ValueError("Duplicate binding")
        self.environment, self.principal, self.scope = environment, principal, scope

    def execute(self, token, conversation, request, action, *, command=None, revision=None, **body):
        # conversation comes from the authenticated host context; request is a stable UUID.
        if not isinstance(conversation, str) or not conversation or conversation != conversation.strip():
            raise ValueError("Invalid conversation")
        work = uuid5(self.route, str(UUID(str(request))) + ":" + conversation)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        b = self.bindings().resolve(token, now)
        s = self.seats.get(b.binding_id) if b else None
        if (not s or (b.environment, b.principal, b.seat, b.origin) !=
                (self.environment, self.principal, s.seat, s.origin)
                or self.scope not in (b.read_scopes if action == "read" else b.scopes)
                or action not in s.actions or (action == "approve" and not b.is_owner)
                or self.permitted(b, conversation, work, action) is not True):
            raise PermissionError("Unavailable")
        if action == "read":
            return s.client.read(work)
        if action == "request":
            body["conversation"] = conversation
        if action in ("request", "offer"):
            if "route" in body:
                raise ValueError("Host selects route")
            body["route"] = str(self.route)
        return s.client.apply(work, UUID(str(command)), revision, action, **body)
