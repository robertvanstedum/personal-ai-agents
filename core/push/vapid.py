"""The VAPID key pair (#787): one P-256 pair per environment.

The private key is a PEM file named by ``MINIMOI_PUSH_VAPID_KEY_FILE`` (projected from Parameter Store on EC2, from
Keychain on the Mac). A file that group or others may read is refused, as the notices bot token is
(``minimoi_portal.action_waiting.sender.load_bot``). The public key comes from the environment
(``MINIMOI_PUSH_VAPID_PUBLIC``) and must be the private key's own: a mismatch is refused, because a subscription made
with one public key never accepts pushes signed by another.

Nothing here logs or returns the private key. Refusals are fixed codes.
"""
from __future__ import annotations

import base64
import os
import stat
from dataclasses import dataclass

KEY_MAX = 4096


class KeyRefused(RuntimeError):
    """The key cannot be used; ``code`` is fixed vocabulary."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Key:
    private: object        # cryptography EllipticCurvePrivateKey (P-256)
    public: str            # base64url, uncompressed point, no padding: the browser's applicationServerKey


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_of(private) -> str:
    from cryptography.hazmat.primitives import serialization
    raw = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64url(raw)


def load_key(settings) -> Key:
    """The usable key, or KeyRefused. Read on every send, so a fixed file is picked up without a restart."""
    path = settings.key_file
    if not path:
        raise KeyRefused("key_file_unset")
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise KeyRefused("key_file_missing") from None
    except OSError:
        raise KeyRefused("key_file_unreadable") from None
    if not stat.S_ISREG(info.st_mode):
        raise KeyRefused("key_file_not_a_file")
    if info.st_mode & 0o077:
        raise KeyRefused("key_file_permissions")
    if info.st_size > KEY_MAX:
        raise KeyRefused("key_invalid")
    try:
        with open(path, "rb") as fh:
            pem = fh.read(KEY_MAX + 1)
    except OSError:
        raise KeyRefused("key_file_unreadable") from None
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        private = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError):
        raise KeyRefused("key_invalid") from None
    if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
        raise KeyRefused("key_not_p256")
    public = public_of(private)
    if not settings.public_key:
        raise KeyRefused("public_key_unset")
    if public != settings.public_key:
        raise KeyRefused("public_key_mismatch")
    if not settings.contact_ok:
        raise KeyRefused("contact_not_role_address")
    return Key(private=private, public=public)
