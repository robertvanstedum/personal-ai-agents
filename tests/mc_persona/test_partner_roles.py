"""INIT-2026-0038 P2. Check released role text and limits independently of any model."""
import json

from tests.mc_persona.test_container_persona import CONTAINER_WORKSPACE, RELEASES, REPO, lay_out, pinned_release


def test_workshop_loads_contextual_judgment_without_expanding_the_prompt(tmp_path):
    result, ws = lay_out(tmp_path, pinned_release())
    assert result.returncode == 0, result.stderr
    policy = (ws / "AGENTS.md").read_text().replace(str(ws), CONTAINER_WORKSPACE)
    soul = (ws / "SOUL.md").read_text()
    assert len(policy) <= 7200 and len(policy) + len(soul) <= 10000
    assert "technical co-founder" in soul and "verified results" in soul
    assert "Challenge even an approved choice" in soul
    assert "resolve short follow-ups" in policy and "Vague or two words" not in policy
    front = (ws / "skills/mc-front-door/SKILL.md").read_text()
    assert "a match alone authorizes no filing" in front
    assert "two-word message" not in front and "then record it" not in front


def test_new_and_existing_build_log_entries_share_the_same_intent_boundary():
    portal = (REPO / "core/mc_tools/tools.json").read_bytes()
    assert portal == (REPO / "services/mc_operations/plugins/minimoi-tools/tools.json").read_bytes()
    tools = {t["name"]: t["description"] for t in json.loads(portal)["tools"]}
    assert "A draft alone requests no action" in tools["minimoi_work_save"]
    assert "we need to decide this" not in tools["minimoi_actions_write"]
    for name in ("minimoi_build_log_add", "minimoi_build_log_add_to"):
        assert "no filing intent" in tools[name]


def test_partner_voice_releases_keep_voice_settings_and_the_filing_boundary():
    for root, previous, role in ((RELEASES, "0.1.38", "technical"),
                                 (REPO / "domains/cos/voice/releases", "0.1.7", "strategic")):
        version = json.loads((root.parent / "pin.json").read_text())["release"]
        old, new = [json.loads((root / v / "voice.json").read_text()) for v in (previous, version)]
        old.pop("card")
        card = new.pop("card")
        assert new == old
        assert "Bring a better alternative" in card and "hold your view until" not in card
        assert role + " co-founder" in card and "Discussion alone requests no filing" in card
