"""A voice line is not a typed ask (#689). Chief of Staff has no agent-ask front door; this guard is Master Craftsman's."""
from minimoi_portal.guild_ui.agent_ask import voice_ask_needs_words


def test_a_voice_line_that_names_no_subject_needs_words():
    assert voice_ask_needs_words("Notify Claude Code of a defect.")
    assert voice_ask_needs_words("please tell Codex.")
    assert not voice_ask_needs_words(
        "Notify Claude Code that the Voice menu offers Grok and the call then stays on OpenAI.")
    assert not voice_ask_needs_words("What is the newest open issue?")
    assert not voice_ask_needs_words(None)
