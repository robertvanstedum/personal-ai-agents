"""#799: a voice page's diagnostics become one plain log line: a fixed set of short fields and the browser's name, never
content, and the Master Craftsman walk's route logs them. No provider, no network."""
from core.realtime_voice.client_diagnostics import client_line


def test_a_diagnostic_is_a_fixed_set_of_plain_tokens():
    assert client_line({"kind": "connection", "state": "disconnected", "at": 12.7}) == "kind=connection state=disconnected at_ms=12"
    assert client_line({"kind": "stall", "direction": "in"}) == "kind=stall direction=in"
    assert client_line({"kind": "mic", "state": "recover_failed", "error": "NotAllowedError"}) == (
        "kind=mic state=recover_failed error=NotAllowedError")
    # Unknown fields, content and injection are dropped; values are trimmed to plain tokens.
    line = client_line({"kind": "audio", "state": "paused\nkind=lost ua=\"x\"", "words": "said", "text": "said"})
    assert line == "kind=audio state=pausedkindlostuax"
    assert "\n" not in client_line({"kind": "client", "ua": "Safari\n\"injected\" 18_5"})
    assert client_line({"kind": "client", "ua": "a" * 900}).endswith('a"') and len(client_line({"kind": "client", "ua": "a" * 900})) < 330
    assert client_line({"kind": "mic", "state": True, "at": True}) == "kind=mic"


def test_only_known_kinds():
    for body in (None, [], "mic", {}, {"kind": "transcript"}, {"kind": ["mic"]}):
        assert client_line(body) is None
