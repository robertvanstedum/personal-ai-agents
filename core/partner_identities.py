"""INIT-2026-0037 piece E. Host-owned first-reference identities shared across domains.

One native key identifies one message from one speaker. The forward record and
reverse locator live outside the map directory so its loss cannot silently rekey
a conversation. No domain, permission or transcript is stored here.
"""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets

from core import names, platform_ids
from core.domain_operations.session_files import read_document, session_lock, write_document


class IdentityUnavailable(ValueError):
    """The host must restore or repair the original record before assigning more IDs."""


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def message_digest(salt, speaker, text):
    """Compare native wording across privacy-filter revisions without retaining the wording."""
    return _digest([salt, speaker, text])


def _check(data, key):
    if _digest(data["scope"]) != key:
        raise IdentityUnavailable("scope mismatch")
    platform_ids.parse(data["conversation"], "cnv")
    ids = set()
    for row in data["turns"].values():
        platform_ids.parse(row["id"], "trn")
        if row["id"] in ids:
            raise IdentityUnavailable("duplicate message")
        ids.add(row["id"])


def _complete(root, key, pending):
    """Finish only the recorded transition under the identity lock, never an arbitrary replacement."""
    data = pending["data"]
    _check(data, key)
    cid = data["conversation"]
    final = {"conversation": cid, "digest": _digest(data), "data": data}
    previous = pending["previous"]
    if pending != dict(final, previous=previous, transition=_digest([key, previous, final["digest"]])):
        raise IdentityUnavailable("damaged transition")
    path = root / "identities" / (key + ".json")
    try:
        current = read_document(path)
    except FileNotFoundError:
        current = None
    if current != data:
        if previous is None:
            if current is not None:
                raise IdentityUnavailable("unexpected first map")
        elif current is None or _digest(current) != previous:
            raise IdentityUnavailable("unexpected previous map")
    # A later update never owns the links. Only first publication may create them.
    links = root / "identity-links"
    for link, expected in ((links / (cid + ".json"), {"key": key}),
                           (links / ("native-" + key), {"conversation": cid})):
        try:
            if read_document(link) != expected:
                raise IdentityUnavailable("conflicting identity link")
        except FileNotFoundError:
            if previous is not None:
                raise IdentityUnavailable("missing prior link")
            write_document(link, expected)
    if current != data:
        write_document(path, data)
    # The durable final record removes authority to repair a later lost map.
    write_document(root / "identity-records" / (key + ".json"), final)
    return data


def _load(root, key):
    try:
        anchor = read_document(root / "identity-records" / (key + ".json"))
        if "transition" in anchor:
            return _complete(root, key, anchor)
        data = read_document(root / "identities" / (key + ".json"))
        _check(data, key)
        cid = data["conversation"]
        if anchor != {"conversation": cid, "digest": _digest(data), "data": data}:
            raise IdentityUnavailable("identity record mismatch")
        link = root / "identity-links" / (cid + ".json")
        try:
            locator = read_document(link)
        except FileNotFoundError:
            # Repair only from matching independent records, never from a caller-supplied ID.
            link.parent.mkdir(mode=0o700, exist_ok=True)
            locator = {"key": key}
            write_document(link, locator)
        if locator != {"key": key}:
            raise IdentityUnavailable("identity locator mismatch")
        return data
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise IdentityUnavailable("identity restore required") from exc


def by_conversation(root, cid):
    """Resolve exactly one platform ID. Never scan or depend on unrelated maps."""
    root = Path(root)
    platform_ids.parse(cid, "cnv")
    with session_lock(root, "identity"):
        key = read_document(root / "identity-links" / (cid + ".json"))["key"]
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise IdentityUnavailable("invalid locator")
        data = _load(root, key)
        if data["conversation"] != cid:
            raise IdentityUnavailable("invalid locator")
        return data


def read_conversation(root, cid):
    """The same record as ``by_conversation`` for a caller that must not write.

    It creates and repairs nothing. A record that needs repair is refused here
    until the host next uses that conversation itself.
    """
    root = Path(root)
    platform_ids.parse(cid, "cnv")
    # The writers' lock file, opened for reading. Without it no record was ever made here.
    fd = os.open(root / ".identity.lock", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        key = read_document(root / "identity-links" / (cid + ".json"))["key"]
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise IdentityUnavailable("invalid locator")
        data = read_document(root / "identities" / (key + ".json"))
        _check(data, key)
        if (data["conversation"] != cid or read_document(root / "identity-records" / (key + ".json"))
                != {"conversation": cid, "digest": _digest(data), "data": data}):
            raise IdentityUnavailable("identity record mismatch")
        return data
    finally:
        os.close(fd)


def bind_messages(root, scope, messages):
    """Assign IDs under the host lock. Require trusted native (speaker, text) pairs and scope."""
    installation, environment, principal, seat, native = scope
    names.require_installation(installation)
    names.require_environment(environment)
    names.require_principal(principal)
    names.require_seat(seat)
    if seat not in ("mc", "cos") or not isinstance(native, str) or not native or not messages:
        raise ValueError("invalid source")
    root, key = Path(root), _digest(scope)
    with session_lock(root, "identity"):
        for name in ("identities", "identity-records", "identity-links"):
            (root / name).mkdir(mode=0o700, exist_ok=True)
        anchor = root / "identity-records" / (key + ".json")
        path = root / "identities" / (key + ".json")
        if anchor.exists() or path.exists() or anchor.is_symlink() or path.is_symlink():
            data = _load(root, key)
        else:
            # A missing identity directory alongside older partner receipts is not a fresh installation.
            if ((root / "identity-links" / ("native-" + key)).exists()
                    or (any(root.glob("*.json")) and not any((root / "identity-records").glob("*.json")))):
                raise IdentityUnavailable("identity restore required")
            data = dict(scope=list(scope), conversation=platform_ids.make("cnv"),
                        salt=secrets.token_hex(32), turns={})
        before = _digest(data)
        for local, (speaker, text) in messages.items():
            if (not isinstance(local, str) or not local or speaker not in ("owner", seat)
                    or not isinstance(text, str) or not text.strip()):
                raise ValueError("invalid native message")
            fingerprint = message_digest(data["salt"], speaker, text)
            if local not in data["turns"]:
                data["turns"][local] = dict(id=platform_ids.make("trn"), fingerprint=fingerprint)
            if data["turns"][local]["fingerprint"] != fingerprint:
                raise ValueError("native turn changed")
        _check(data, key)
        if before != _digest(data):
            cid = data["conversation"]
            previous = before if anchor.exists() else None
            digest = _digest(data)
            pending = dict(conversation=cid, digest=digest, data=data, previous=previous,
                           transition=_digest([key, previous, digest]))
            write_document(anchor, pending)
            _complete(root, key, pending)
        return data


def backup_map(root, cid, destination):
    """Snapshot one validated identity record to a private host backup outside the working store."""
    data = by_conversation(root, cid)
    destination = Path(destination)
    if destination.resolve().is_relative_to(Path(root).resolve()) or destination.exists():
        raise ValueError("use a new external backup path")
    write_document(destination, {"data": data, "digest": _digest(data)})


def restore_native(root, scope):
    """Restore a missing map by native scope from its last acknowledged host copy. Never mint IDs."""
    return restore_map(root, Path(root) / "identity-records" / (_digest(scope) + ".json"))


def restore_map(root, backup):
    """Recover only the exact map named by the surviving host record. Refuse stale snapshots."""
    root = Path(root)
    saved = read_document(Path(backup))
    data = saved["data"]
    key, cid = _digest(data["scope"]), data["conversation"]
    _check(data, key)
    with session_lock(root, "identity"):
        anchor = read_document(root / "identity-records" / (key + ".json"))
        if saved["digest"] != _digest(data) or anchor != {"conversation": cid, "digest": saved["digest"], "data": data}:
            raise IdentityUnavailable("wrong backup revision")
        (root / "identities").mkdir(mode=0o700, exist_ok=True)
        (root / "identity-links").mkdir(mode=0o700, exist_ok=True)
        write_document(root / "identity-links" / (cid + ".json"), {"key": key})
        write_document(root / "identity-links" / ("native-" + key), {"conversation": cid})
        write_document(root / "identities" / (key + ".json"), data)
        return _load(root, key)


def restore_missing(root, cid):
    """Repair one absent settled map from matching host records. Never replace an existing map."""
    root = Path(root)
    platform_ids.parse(cid, "cnv")
    with session_lock(root, "identity"):
        links = root / "identity-links"
        key = read_document(links / (cid + ".json"))["key"]
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise IdentityUnavailable("invalid locator")
        record = read_document(root / "identity-records" / (key + ".json"))
        data = record["data"]
        _check(data, key)
        if (data["conversation"] != cid or record != dict(conversation=cid, digest=_digest(data), data=data)
                or read_document(links / ("native-" + key)) != {"conversation": cid}):
            raise IdentityUnavailable("inconsistent records")
        path = root / "identities" / (key + ".json")
        if path.exists() or path.is_symlink():
            raise IdentityUnavailable("existing map requires inspection")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        write_document(path, data)
        _load(root, key)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Restore one missing host map from its verified local record.")
    parser.add_argument("--restore-missing", required=True, metavar="CONVERSATION_ID")
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    if not args.root.is_absolute() or not args.root.is_dir() or args.root.is_symlink():
        parser.error("Use the absolute directory of the affected partner.")
    try:
        restore_missing(args.root, args.restore_missing)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        parser.error("Map not restored. Check the host records and backup before continuing.")
    print("Restored the missing map and verified the original conversation.")
