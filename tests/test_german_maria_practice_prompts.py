"""Pins the café practice-character and feedback prompt fixes (December 2026).

- The German persona config and persona prompts never model the wrong
  accusative forms "einen Verlängerter" / "einen Kleinen Brauner".
- The café character's prompt asks for correct German, lets the learner
  order, limits the "busy" remark, recasts article errors, and keeps the
  learner's name out of the role-play.
- The end-of-session feedback prompts ask for corrected forms, not only
  praise or a bare problem category.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "domains" / "german" / "data" / "config"

_WRONG_FORMS = re.compile(r"\beinen\s+(Verlängerter|kleiner\s+Brauner)\b", re.IGNORECASE)


def _german_persona_texts():
    yield CONFIG / "personas.json"
    yield from sorted((CONFIG / "prompts").glob("*.txt"))


def test_no_wrong_accusative_coffee_forms_in_german_persona_prompts():
    for path in _german_persona_texts():
        text = path.read_text(encoding="utf-8")
        match = _WRONG_FORMS.search(text)
        assert match is None, f"{path.name}: {match.group(0)!r}"


def test_cafe_prompt_models_declined_forms_and_practice_rules():
    text = (CONFIG / "prompts" / "maria_cafe.txt").read_text(encoding="utf-8")
    assert "einen Verlängerten" in text
    assert "einen kleinen Braunen" in text
    assert "grammatically correct" in text
    assert "let me say the order myself" in text
    assert "at most once" in text
    assert "recast" in text
    assert "Do not use or ask about my name" in text


def test_cafe_scenario_does_not_say_she_speaks_quickly():
    import json

    personas = json.loads((CONFIG / "personas.json").read_text(encoding="utf-8"))
    cafe = next(p for p in personas if "cafe_order" in p.get("speaking_prompts", {}))
    scene = cafe["speaking_prompts"]["cafe_order"]
    assert "speaks quickly" not in scene
    assert "at most once" in scene
    assert "einen Verlängerten" in scene


def test_feedback_prompts_require_corrected_forms():
    from domains.german.german_domain import build_review_system_prompt
    from domains.german.reviewer import SYSTEM_PROMPT

    for prompt in (build_review_system_prompt("Learner"), SYSTEM_PROMPT):
        assert "one to three" in prompt
        assert '"ein Semmel" -> "eine Semmel"' in prompt
        assert "Never name only a problem category" in prompt
        assert "praise alone is not enough" in prompt
