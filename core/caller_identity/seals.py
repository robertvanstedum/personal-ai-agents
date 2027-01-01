"""Item seals: sign one item as its writer, check it as a host. No network, no database, no model.

Wire format, at most ``SEAL_MAX`` characters:

    s1.<base64url(JSON {"caller", "kid"})>.<base64url(Ed25519 signature over statement(item))>

``statement`` is the canonical JSON (core/canonical_json) of the scheme name and exactly the fields in ``FIELDS``. A
seal has no expiry: an item is written once and may reach a host hours later, when the workstation wakes. Replaying a
sealed item changes nothing, because the record's key (source, source id, revision) admits it once, and the same key
with a different body is held for investigation (contracts, section 1).

The registry is a JSON file of public keys (``minimoi.caller-keys.v1``). It holds no secret and may be committed:

    {"schema": "minimoi.caller-keys.v1", "installation": "<id>",
     "callers": {"codex": {"sources": ["note", "exchange"],
                           "keys": [{"kid": "codex-2026-12", "public_key": "<base64 of 32 raw bytes>"},
                                    {"kid": "codex-2026-06", "public_key": "...", "retired": true}]}}}

A caller may also carry ``"sealed_from": "<YYYY-MM-DDTHH:MM:SSZ>"``: from that moment its items must be sealed, and an
unsealed one that names it as author is refused. Set it only once every place that caller writes from has its key.

A retired key verifies nothing. A registry that is malformed in any part loads as an error, never as a partial list.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass

from core.canonical_json import canonical_bytes

SCHEME = "minimoi.item-seal.v1"
REGISTRY_SCHEMA = "minimoi.caller-keys.v1"
FIELDS = ("installation", "source", "source_id", "revision", "author", "happened_at", "body_sha256", "attributes_sha256")
SEAL_MAX = 512
VERIFIED, RELAYED, CLAIMED, REFUSED = "verified", "relayed", "claimed", "refused"

_NAME = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_LIMITS = {"installation": 64, "source": 64, "source_id": 600, "revision": 128, "author": 64, "happened_at": 40,
           "body_sha256": 64, "attributes_sha256": 64}


class RegistryError(ValueError):
    """The public-key file is not usable. Nothing was loaded."""


@dataclass(frozen=True)
class Verdict:
    """``state`` is one of the four above. ``caller`` and ``kid`` are set only when a seal's signature checked.
    ``reason`` is a fixed code, set only for ``refused``; it never carries text from the item or the seal."""
    state: str
    caller: str = ""
    kid: str = ""
    reason: str = ""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def statement(item) -> bytes:
    """The bytes a seal signs. Raises ValueError unless ``item`` has every field in ``FIELDS`` as a bounded string;
    fields beyond those are ignored, so a writer and a host that carry different extras still agree."""
    if not isinstance(item, dict):
        raise ValueError("item")
    out = {"scheme": SCHEME}
    for name in FIELDS:
        value = item.get(name)
        if not isinstance(value, str) or len(value) > _LIMITS[name]:
            raise ValueError(name)
        out[name] = value
    if not out["installation"] or not out["source"] or not out["source_id"] or any(
            not _SHA.match(out[k]) for k in ("body_sha256", "attributes_sha256")):
        raise ValueError("item")
    return canonical_bytes(out)


def generate() -> tuple[str, str]:
    """A new key pair as (private, public), each the base64 of 32 raw bytes. The private half belongs in the writer's
    own secret store and nowhere else; this function neither prints nor stores it."""
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    public = key.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    return base64.b64encode(private).decode("ascii"), base64.b64encode(public).decode("ascii")


def seal(private_key: str, *, caller: str, kid: str, item) -> str:
    """The seal for ``item``, written by ``caller`` with the key named ``kid``. ValueError when any part is unusable."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if not (isinstance(caller, str) and _NAME.match(caller) and isinstance(kid, str) and _NAME.match(kid)):
        raise ValueError("caller")
    try:
        raw = base64.b64decode(private_key, validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ValueError("key") from None
    if len(raw) != 32:
        raise ValueError("key")
    signature = Ed25519PrivateKey.from_private_bytes(raw).sign(statement(item))
    head = json.dumps({"caller": caller, "kid": kid}, separators=(",", ":"), sort_keys=True).encode("ascii")
    return f"s1.{_b64(head)}.{_b64(signature)}"


class Registry:
    """The installation's public keys, by caller. Build with ``Registry(doc)`` or ``Registry.load(path)``."""

    def __init__(self, doc):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        if not isinstance(doc, dict) or doc.get("schema") != REGISTRY_SCHEMA:
            raise RegistryError("schema")
        installation, callers = doc.get("installation"), doc.get("callers")
        if not isinstance(installation, str) or not _NAME.match(installation) or not isinstance(callers, dict) or not callers:
            raise RegistryError("registry")
        self.installation = installation
        self._sources, self._keys, self._from, kids = {}, {}, {}, set()
        for caller, entry in callers.items():
            if not isinstance(caller, str) or not _NAME.match(caller) or not isinstance(entry, dict):
                raise RegistryError("caller")
            sources, keys = entry.get("sources"), entry.get("keys")
            if (not isinstance(sources, list) or not sources or not isinstance(keys, list) or not keys
                    or any(not isinstance(x, str) or not _NAME.match(x) for x in sources)):
                raise RegistryError("caller")
            since = entry.get("sealed_from")
            if since is not None and not (isinstance(since, str) and _AT.match(since)):
                raise RegistryError("caller")
            self._sources[caller], self._from[caller] = frozenset(sources), since
            for key in keys:
                if not isinstance(key, dict) or not set(key) <= {"kid", "public_key", "retired"}:
                    raise RegistryError("key")
                kid, retired = key.get("kid"), key.get("retired", False)
                if not isinstance(kid, str) or not _NAME.match(kid) or kid in kids or type(retired) is not bool:
                    raise RegistryError("key")
                try:
                    raw = base64.b64decode(key.get("public_key"), validate=True)
                    if len(raw) != 32:
                        raise ValueError
                    public = Ed25519PublicKey.from_public_bytes(raw)
                except (binascii.Error, ValueError, TypeError):
                    raise RegistryError("key") from None
                kids.add(kid)
                self._keys[(caller, kid)] = None if retired else public

    @classmethod
    def load(cls, path):
        """The registry in the file at ``path``. RegistryError when it cannot be read or is not one."""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.loads(fh.read(262144))
        except (OSError, ValueError):
            raise RegistryError("unreadable") from None
        return cls(doc)

    def callers(self) -> frozenset:
        return frozenset(self._sources)

    def may_write(self, caller, source) -> bool:
        return source in self._sources.get(caller, ())

    def must_seal(self, author, happened_at) -> bool:
        """Whether an item naming ``author``, dated ``happened_at``, had to be sealed. A date that is not one counts as
        after the start: it cannot be used to slip under it."""
        since = self._from.get(author)
        return since is not None and (not _AT.match(happened_at) or happened_at >= since)

    def key(self, caller, kid):
        """(known, public key or None). ``(False, None)``: no such key. ``(True, None)``: retired."""
        if (caller, kid) not in self._keys:
            return False, None
        return True, self._keys[(caller, kid)]


def _refused(reason, caller="", kid="") -> Verdict:
    return Verdict(REFUSED, caller, kid, reason)


def check(registry: Registry, item, seal_text=None) -> Verdict:
    """What the host may say about who wrote ``item``. Never raises on a bad item or a bad seal.

    Without a seal the answer is ``claimed``, or ``refused`` when the author it names had to seal by then
    (``sealed_from``): that is the forged-author case once a writer has its key. An unsealed item dated before that
    moment stays a claim, so a backdated forgery is never shown as verified, only as unchecked."""
    from cryptography.exceptions import InvalidSignature
    try:
        message = statement(item)
    except ValueError:
        return _refused("item_malformed")
    author = item["author"]
    if item["installation"] != registry.installation:
        return _refused("wrong_installation")
    if seal_text is None or seal_text == "":
        if registry.must_seal(author, item["happened_at"]):
            return _refused("seal_missing")
        return Verdict(CLAIMED)
    if not isinstance(seal_text, str) or len(seal_text) > SEAL_MAX or seal_text.count(".") != 2:
        return _refused("seal_malformed")
    version, head_b64, signature_b64 = seal_text.split(".")
    if version != "s1":
        return _refused("seal_version")
    try:
        head, signature = json.loads(_unb64(head_b64).decode("ascii")), _unb64(signature_b64)
    except (binascii.Error, ValueError, UnicodeError):
        return _refused("seal_malformed")
    if not isinstance(head, dict) or set(head) != {"caller", "kid"}:
        return _refused("seal_malformed")
    caller, kid = head["caller"], head["kid"]
    if not (isinstance(caller, str) and _NAME.match(caller) and isinstance(kid, str) and _NAME.match(kid)):
        return _refused("seal_malformed")
    if caller not in registry.callers():
        return _refused("unknown_caller")
    known, public = registry.key(caller, kid)
    if not known:
        return _refused("unknown_key")
    if public is None:
        return _refused("key_retired")
    try:
        public.verify(signature, message)
    except InvalidSignature:
        return _refused("bad_signature")
    if not registry.may_write(caller, item["source"]):
        return _refused("source_not_allowed", caller, kid)
    return Verdict(VERIFIED if author == caller else RELAYED, caller, kid)
