"""digest() must be independent of dict insertion order."""

from core.canonical_json import digest


def test_digest_ignores_key_order():
    a = {"z": 1, "a": 2, "nested": {"beta": 10, "alpha": 20}}
    b = {"a": 2, "nested": {"alpha": 20, "beta": 10}, "z": 1}
    assert digest(a) == digest(b)
