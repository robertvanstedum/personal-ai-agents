"""Where keys are. A writer's private key: its own environment, else the macOS Keychain. A host's public keys: one file.

    MINIMOI_CALLER_KEYS_FILE       the registry of public keys (seals.Registry). Unset: nothing is sealed and nothing is
                                   checked, and every caller behaves as it did before seals existed.
    MINIMOI_CALLER_KEY_<CALLER>    a writer's private key as ``<kid>:<base64>`` (CLAUDE_CODE for claude-code). Else the
                                   Keychain item, service ``minimoi-caller-key``, account the caller's name.
    MINIMOI_CALLER                 which caller this session is, set in that tool's own configuration. The Keychain is
                                   shared by every session on the Mac, so it is asked only for this caller's key: a
                                   session cannot sign as another by naming it.

A key's value is never printed, logged or put in an error.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import seals as S

FILE = "MINIMOI_CALLER_KEYS_FILE"
SERVICE = "minimoi-caller-key"


def registry(environ=None):
    """This process's registry, or None when none is configured. RegistryError when one is configured and unusable."""
    path = (os.environ if environ is None else environ).get(FILE)
    return S.Registry.load(os.path.expanduser(path)) if path else None


def _keychain(caller):
    if sys.platform != "darwin":
        return None
    try:
        found = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", caller, "-w"],
                               capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() if found.returncode == 0 else None


def signer(caller, environ=None, *, keychain=None):
    """``(sign, why)``. ``sign(item) -> seal`` for this caller, or None with a plain reason when it cannot seal here.
    An empty reason means sealing is not set up for this caller, which is not a problem to report."""
    env = os.environ if environ is None else environ
    if not env.get(FILE):
        return None, ""
    try:
        known = registry(env)
    except ImportError:
        return None, "this Python has no cryptography package"
    except S.RegistryError:
        return None, "the public key file cannot be used"
    if caller not in known.callers():
        return None, ""
    held = env.get("MINIMOI_CALLER_KEY_" + caller.upper().replace("-", "_")) or ""
    if not held:
        if env.get("MINIMOI_CALLER") != caller:
            return None, "this session is not set up as " + caller
        held = (keychain or _keychain)(caller) or ""
    kid, _, private = held.partition(":")
    if not private:
        return None, "no key for this writer on this machine"
    if known.key(caller, kid)[1] is None:
        return None, "this writer's key is not a current one in the public key file"
    return (lambda item: S.seal(private, caller=caller, kid=kid, item=item)), ""


def installation(environ=None) -> str:
    known = registry(environ)
    return known.installation if known else ""
