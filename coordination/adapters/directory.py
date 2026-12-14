"""Operator-side assembly of one MiniMoi ReviewRoute. No dispatch or model calls."""
from uuid import UUID
from .minimoi import ReviewRoute, Seat

ACTIONS = {
    "approver": {"read", "approve"},
    "lead": {"read", "request", "stop", "accept"},
    "coordinator": {"read", "assign", "offer"},
    "reviewer": {"read", "claim", "return"},
    "verifier": {"read", "verify"},
}
KINDS = {"human", "cloud", "local", "python"}
MODES = {"interactive", "deferred", "always_on"}


def assemble(config, *, current_bindings, permitted, clients):
    """Resolve pre-provisioned operator aliases only. No DSN or policy from the user."""
    if set(config) != {"route","principal","scope","environment","seats"}:
        raise ValueError("Invalid route configuration")
    UUID(config["route"])
    if set(config["seats"]) != set(ACTIONS):
        raise ValueError("Exactly five positions required")
    if not all(isinstance(config[k],str) and config[k].strip()
               for k in ("environment","principal","scope")):
        raise ValueError("Invalid boundary")
    if not callable(current_bindings) or not callable(permitted):
        raise ValueError("Current host authority required")
    seats, labels = [], {}
    fields = {"binding","seat","origin","login","label","kind","mode"}
    seen = {k:set() for k in ("binding","seat","login","label")}
    for role, actions in ACTIONS.items():
        p = config["seats"][role]
        if set(p)!=fields or not all(isinstance(v,str) and v.isprintable()
                                     and v.strip()==v and 0<len(v)<=100 for v in p.values()):
            raise ValueError("Invalid participant")
        for key, values in seen.items():
            if p[key].casefold() in values:
                raise ValueError("Overlapping participant")
            values.add(p[key].casefold())
        if p["kind"] not in KINDS or p["mode"] not in MODES:
            raise ValueError("Unsupported participant")
        if role=="approver":
            if (p["origin"],p["kind"],p["mode"]) != ("owner_session","human","interactive"):
                raise ValueError("Require interactive owner")
        elif p["origin"] not in {"agent","peer","platform"}:
            raise ValueError("Invalid non-owner origin")
        client = clients[p["login"]]
        if any(s.client is client for s in seats):
            raise ValueError("Separate clients required")
        labels[p["login"]] = p["label"]
        seats.append(Seat(p["binding"],p["seat"],p["origin"],client,frozenset(actions)))
    return ReviewRoute(route=config["route"],bindings=current_bindings,permitted=permitted,
                       seats=seats,environment=config["environment"],
                       principal=config["principal"],scope=config["scope"]), labels
