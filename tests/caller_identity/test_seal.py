"""Item seals (INIT-2026-0038, cube Phase 1 slice 1): a writer seals what it writes, a host says who wrote it.

The slice's proof is here in small: a forged author is refused, and each source has its own key."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.caller_identity import (CLAIMED, REFUSED, RELAYED, VERIFIED, Registry, RegistryError, check, generate,  # noqa: E402
                                  seal, statement)

CODEX_PRIVATE, CODEX_PUBLIC = generate()
CLAUDE_PRIVATE, CLAUDE_PUBLIC = generate()
OLD_PRIVATE, OLD_PUBLIC = generate()
NOTE_PRIVATE, NOTE_PUBLIC = generate()


SINCE = "2026-12-30T20:00:00Z"


def registry_doc():
    return {"schema": "minimoi.caller-keys.v1", "installation": "home",
            "callers": {
                "codex": {"sources": ["note", "exchange"],
                          "keys": [{"kid": "codex-2", "public_key": CODEX_PUBLIC},
                                   {"kid": "codex-1", "public_key": OLD_PUBLIC, "retired": True}]},
                "claude-code": {"sealed_from": SINCE, "sources": ["note", "exchange"], "keys": [{"kid": "cc-1", "public_key": CLAUDE_PUBLIC}]},
                "session-note": {"sources": ["session-note"], "keys": [{"kid": "sn-1", "public_key": NOTE_PUBLIC}]}}}


def item(**over):
    base = {"installation": "home", "source": "note", "source_id": "n-20261230T204559Z-c112c4", "revision": "",
            "author": "codex", "happened_at": "2026-12-30T20:45:59Z",
            "body_sha256": hashlib.sha256(b"the staging branch is pinned").hexdigest(),
            "attributes_sha256": hashlib.sha256(b"{}").hexdigest()}
    return {**base, **over}


class Seals(unittest.TestCase):
    def setUp(self):
        self.registry = Registry(registry_doc())

    def sealed(self, it=None, private=CODEX_PRIVATE, caller="codex", kid="codex-2"):
        return seal(private, caller=caller, kid=kid, item=it or item())

    def test_the_writer_named_as_author_is_verified(self):
        verdict = check(self.registry, item(), self.sealed())
        self.assertEqual((verdict.state, verdict.caller, verdict.kid, verdict.reason), (VERIFIED, "codex", "codex-2", ""))

    def test_a_seal_is_bounded_and_carries_no_item_text(self):
        text = self.sealed()
        self.assertLessEqual(len(text), 512)
        head = json.loads(base64.urlsafe_b64decode(text.split(".")[1] + "=="))
        self.assertEqual(head, {"caller": "codex", "kid": "codex-2"})

    def test_a_forged_author_is_refused(self):
        """Claude Code's key cannot make an item Codex's, and Codex's seal does not cover an item it did not sign."""
        forged = item(author="codex")
        mine = seal(CLAUDE_PRIVATE, caller="codex", kid="codex-2", item=forged)       # signed with the wrong key
        self.assertEqual(check(self.registry, forged, mine).reason, "bad_signature")
        named_wrongly = seal(CLAUDE_PRIVATE, caller="codex", kid="cc-1", item=forged)  # another caller's key id
        self.assertEqual(check(self.registry, forged, named_wrongly).reason, "unknown_key")
        self.assertEqual(check(self.registry, item(author="claude-code"), None).reason, "seal_missing")

    def test_every_signed_field_is_covered(self):
        text = self.sealed()
        for name, other in (("source", "exchange"), ("source_id", "n-other"), ("revision", "2"),
                            ("author", "claude-code"), ("happened_at", "2026-12-30T20:46:00Z"),
                            ("body_sha256", hashlib.sha256(b"something else").hexdigest()),
                            ("attributes_sha256", hashlib.sha256(b"other").hexdigest())):
            with self.subTest(name):
                verdict = check(self.registry, item(**{name: other}), text)
                self.assertEqual((verdict.state, verdict.reason), (REFUSED, "bad_signature"))

    def test_a_seal_for_another_installation_is_refused(self):
        elsewhere = item(installation="second")
        self.assertEqual(check(self.registry, elsewhere, self.sealed(elsewhere)).reason, "wrong_installation")

    def test_extra_fields_do_not_change_the_statement(self):
        self.assertEqual(statement(item()), statement({**item(), "body": "kept elsewhere", "readers": ["mc"]}))

    def test_a_caller_that_delivers_anothers_words_is_relayed(self):
        """A note from a vendor chat, dropped in: the drop is vouched for, the author stays a claim."""
        dropped = item(source="session-note", author="grok-chat")
        text = seal(NOTE_PRIVATE, caller="session-note", kid="sn-1", item=dropped)
        verdict = check(self.registry, dropped, text)
        self.assertEqual((verdict.state, verdict.caller), (RELAYED, "session-note"))

    def test_a_caller_may_write_only_its_sources(self):
        wrong = item(source="note", author="session-note")
        text = seal(NOTE_PRIVATE, caller="session-note", kid="sn-1", item=wrong)
        verdict = check(self.registry, wrong, text)
        self.assertEqual((verdict.state, verdict.reason, verdict.caller), (REFUSED, "source_not_allowed", "session-note"))

    def test_unsealed_is_claimed_until_its_author_had_to_seal(self):
        self.assertEqual(check(self.registry, item(), None).state, CLAIMED)
        self.assertEqual(check(self.registry, item(), "").state, CLAIMED)
        self.assertEqual(check(self.registry, item(author="robert"), None).state, CLAIMED)      # not one of the callers
        before, at = item(author="claude-code", happened_at="2026-12-30T19:59:59Z"), item(author="claude-code", happened_at=SINCE)
        self.assertEqual(check(self.registry, before, None).state, CLAIMED)
        for late in (at, item(author="claude-code", happened_at=""), item(author="claude-code", happened_at="1 January")):
            self.assertEqual(check(self.registry, late, None).reason, "seal_missing")

    def test_a_retired_key_verifies_nothing(self):
        old = seal(OLD_PRIVATE, caller="codex", kid="codex-1", item=item())
        self.assertEqual(check(self.registry, item(), old).reason, "key_retired")

    def test_unknown_caller_and_malformed_seals(self):
        stranger = seal(CODEX_PRIVATE, caller="nobody", kid="codex-2", item=item())
        self.assertEqual(check(self.registry, item(), stranger).reason, "unknown_caller")
        good = self.sealed()
        head, signature = good.split(".")[1:]
        for bad, reason in (("s2." + head + "." + signature, "seal_version"), ("s1." + head, "seal_malformed"),
                            ("s1.!!!." + signature, "seal_malformed"), ("s1." + head + ".AAAA", "bad_signature"),
                            ("x" * 600, "seal_malformed"), (12, "seal_malformed"),
                            ("s1." + base64.urlsafe_b64encode(b'{"caller":"codex"}').decode().rstrip("=") + "." + signature,
                             "seal_malformed")):
            with self.subTest(reason=reason, bad=str(bad)[:12]):
                verdict = check(self.registry, item(), bad)
                self.assertEqual((verdict.state, verdict.reason), (REFUSED, reason))

    def test_a_malformed_item_is_refused_and_never_raises(self):
        for bad in (None, {}, item(body_sha256="abc"), item(author=7), item(source_id="x" * 601), item(installation="")):
            with self.subTest(bad=str(bad)[:30]):
                self.assertEqual(check(self.registry, bad, self.sealed()).reason, "item_malformed")
        with self.assertRaises(ValueError):
            seal(CODEX_PRIVATE, caller="codex", kid="codex-2", item=item(body_sha256="abc"))

    def test_a_bad_private_key_or_name_cannot_seal(self):
        for private, caller in (("not base64!", "codex"), (base64.b64encode(b"short").decode(), "codex"),
                                (CODEX_PRIVATE, "Codex Session")):
            with self.subTest(caller=caller), self.assertRaises(ValueError):
                seal(private, caller=caller, kid="codex-2", item=item())


class Registries(unittest.TestCase):
    def test_load_reads_a_file_and_refuses_what_is_not_one(self):
        with tempfile.TemporaryDirectory() as folder:
            good, bad = Path(folder) / "keys.json", Path(folder) / "bad.json"
            good.write_text(json.dumps(registry_doc()))
            bad.write_text("{not json")
            self.assertEqual(Registry.load(good).callers(), {"codex", "claude-code", "session-note"})
            for path in (bad, Path(folder) / "absent.json"):
                with self.assertRaises(RegistryError):
                    Registry.load(path)

    def test_a_registry_wrong_in_any_part_loads_nothing(self):
        def changed(edit):
            doc = registry_doc()
            edit(doc)
            return doc
        cases = {
            "schema": lambda d: d.update(schema="other"),
            "no installation": lambda d: d.update(installation=""),
            "no callers": lambda d: d.update(callers={}),
            "caller name": lambda d: d["callers"].update({"Bad Name": d["callers"]["codex"]}),
            "no sources": lambda d: d["callers"]["codex"].update(sources=[]),
            "sealed_from not a time": lambda d: d["callers"]["codex"].update(sealed_from="today"),
            "no keys": lambda d: d["callers"]["codex"].update(keys=[]),
            "short key": lambda d: d["callers"]["codex"]["keys"][0].update(public_key=base64.b64encode(b"x" * 31).decode()),
            "key not base64": lambda d: d["callers"]["codex"]["keys"][0].update(public_key="***"),
            "kid used twice": lambda d: d["callers"]["claude-code"]["keys"][0].update(kid="codex-2"),
            "retired not a boolean": lambda d: d["callers"]["codex"]["keys"][1].update(retired="yes"),
            "a private key in the file": lambda d: d["callers"]["codex"]["keys"][0].update(private_key=CODEX_PRIVATE),
        }
        for name, edit in cases.items():
            with self.subTest(name), self.assertRaises(RegistryError):
                Registry(changed(edit))

    def test_rotation_keeps_the_new_key_and_drops_the_old(self):
        registry = Registry(registry_doc())
        self.assertEqual(registry.key("codex", "codex-1"), (True, None))
        self.assertTrue(registry.key("codex", "codex-2")[1] is not None)
        self.assertEqual(registry.key("codex", "codex-9"), (False, None))


if __name__ == "__main__":
    unittest.main()
