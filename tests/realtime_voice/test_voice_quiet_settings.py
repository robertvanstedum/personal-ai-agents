"""#799: the quiet check's two times, from the environment, bounded, and off with 0; both voice paths offer them."""
from core.realtime_voice.quiet import quiet_check


def test_defaults_bounds_and_off():
    assert quiet_check({}) == {"ask_seconds": 120, "end_seconds": 120}
    assert quiet_check(None) == {"ask_seconds": 120, "end_seconds": 120}
    assert quiet_check({"MINIMOI_VOICE_QUIET_ASK_SECONDS": "90", "MINIMOI_VOICE_QUIET_END_SECONDS": "45"}) == {
        "ask_seconds": 90, "end_seconds": 45}
    assert quiet_check({"MINIMOI_VOICE_QUIET_ASK_SECONDS": "5", "MINIMOI_VOICE_QUIET_END_SECONDS": "1"}) == {
        "ask_seconds": 20, "end_seconds": 10}
    assert quiet_check({"MINIMOI_VOICE_QUIET_ASK_SECONDS": "99999", "MINIMOI_VOICE_QUIET_END_SECONDS": "99999"}) == {
        "ask_seconds": 600, "end_seconds": 300}
    assert quiet_check({"MINIMOI_VOICE_QUIET_ASK_SECONDS": "soon"}) == {"ask_seconds": 120, "end_seconds": 120}
    assert quiet_check({"MINIMOI_VOICE_QUIET_ASK_SECONDS": "0"}) is None
