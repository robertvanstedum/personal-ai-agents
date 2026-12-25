"""The save receipt tells Master Craftsman how the owner gets the file: the name, never a host path or file:// link. Such a
link opens nothing for the owner, and OpenClaw 2026.12.16 broke the whole reply on it (staging, 24 Dec 2026)."""
from core.mc_tools.host_artifacts import HOW_TO_HAND_OVER, _receipt


def _row(state="verified", capability="host.artifacts.create"):
    return {"state": state, "capability": capability, "operation_id": "o", "root": "/r", "payload_sha256": "0" * 64,
            "expected": [], "summary": {}}


def test_a_verified_save_says_how_to_hand_it_over_and_nothing_else_does():
    for fresh in (True, False):
        assert _receipt(_row(), fresh_verification=fresh)["message"].endswith(HOW_TO_HAND_OVER)
    assert "file://" in HOW_TO_HAND_OVER and "Files button" in HOW_TO_HAND_OVER
    for row in (_row("unknown"), _row("prepared"), _row(capability="host.career.synthetic")):      # not in the Files panel
        assert HOW_TO_HAND_OVER not in _receipt(row)["message"]
