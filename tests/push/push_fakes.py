"""Fakes for the phone push tests (#787): a clock, a fake seal and a fake push service, keys made in a temp folder.

Nothing here contacts Apple or any push service, and no real key is read: every key pair is generated in the test's
own temporary folder. There is deliberately no conftest.py here (tests/cos does ``from conftest import …``).
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from core.push.service import PushService
from core.push.settings import Settings
from core.push.vapid import public_of

BASE = "https://dev.minimoi.test"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def subscription(n: int = 1, host: str = "web.push.apple.com") -> dict:
    """A browser PushSubscription.toJSON() shape, with key lengths a real one has (65-byte point, 16-byte secret)."""
    point = b"\x04" + bytes([n % 256]) * 64
    return {"endpoint": f"https://{host}/QG{n:04d}" + "x" * 40, "expirationTime": None,
            "keys": {"p256dh": b64(point), "auth": b64(bytes([n % 256]) * 16)}}


def make_key(folder: Path, mode: int = 0o600) -> tuple[Path, str]:
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "vapid-private.pem"
    path.write_bytes(pem)
    os.chmod(path, mode)
    return path, public_of(private)


class Clock:
    def __init__(self, now: float = 1_796_000_000.0):      # Dec 2026
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


class FakePushService:
    """Stands in for both ``seal`` and ``post``: records what would be sent, answers a chosen status per endpoint."""

    def __init__(self):
        self.sealed = []          # (endpoint, data bytes, headers)
        self.posted = []          # endpoints
        self.status = {}          # endpoint → status code or an exception to raise
        self.default = 201

    def seal(self, subscription, data, *, key, contact, headers, now=None):
        out = dict(headers, Authorization="vapid t=fake,k=" + key.public)
        self.sealed.append((subscription["endpoint"], data, out, contact))
        return subscription["endpoint"], out, b"sealed:" + bytes(len(data))

    def post(self, endpoint, headers, body):
        self.posted.append(endpoint)
        answer = self.status.get(endpoint, self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def payloads(self):
        import json
        return [json.loads(data) for _, data, _, _ in self.sealed]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def fake():
    return FakePushService()


@pytest.fixture
def keyed(tmp_path):
    path, public = make_key(tmp_path / "secrets")
    return path, public


def settings_for(tmp_path, keyed, **over) -> Settings:
    path, public = keyed
    values = dict(enabled=True, root=tmp_path / "push", key_file=str(path), public_key=public, base_url=BASE)
    values.update(over)
    return Settings(**values)


def navigate(partner, conversation_id):
    return {"master_craftsman": f"{BASE}/guild-next/guild/build?c={conversation_id}",
            "chief_of_staff": f"{BASE}/app/cos/?c={conversation_id}"}[partner]


@pytest.fixture
def service(tmp_path, keyed, clock, fake):
    return PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post, navigate=navigate)
