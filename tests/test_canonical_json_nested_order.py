from core.canonical_json import digest


def test_nested_key_order_does_not_affect_digest():
    a = {"a": {"x": 1, "y": {"p": 2, "q": 3}}, "b": [1, 2]}
    b = {"b": [1, 2], "a": {"y": {"q": 3, "p": 2}, "x": 1}}
    assert digest(a) == digest(b)
