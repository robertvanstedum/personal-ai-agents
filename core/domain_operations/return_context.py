"""Immutable provenance for INIT-2026-0036 returns, INIT-2026-0037 §1a. No authorization or storage."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json


@dataclass(frozen=True)
class Conversation:
    installation: str
    environment: str
    principal: str
    partner: str
    conversation_id: str

    def __post_init__(self):
        if self.partner not in ("mc", "cos") or not all(
            isinstance(v, str) and v.strip() for v in vars(self).values()
        ):
            raise ValueError("Missing partner context")


@dataclass(frozen=True)
class Reference:
    installation: str
    environment: str
    domain: str
    kind: str
    platform_id: str


def intent_fingerprint(request):
    """Compare full immutable requests on retry. This digest is never an ID or a permission."""
    encoded = json.dumps(asdict(request), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode()).hexdigest()
