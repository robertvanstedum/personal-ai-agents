"""The register matches the pinned files, and a pinned card without a change note fails."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "persona_voice_register", ROOT / "scripts/registers/persona_voice_register.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
OUT, domains, render = _mod.OUT, _mod.domains, _mod.render


def test_the_pages_are_what_the_pinned_files_say():
    assert render() == {path.name: path.read_text(encoding="utf-8") for path in sorted(OUT.glob("*.md"))}


def test_pinned_partner_cards_have_change_notes_and_the_settled_voices():
    found = {item["domain"]: item for item in domains()}
    mc, cos = found["Guild"]["rows"][0], found["Chief of Staff"]["rows"][0]
    assert mc["OpenAI voice"] == "marin" and mc["Grok voice"] == "leo"
    assert cos["OpenAI voice"] == "ballad" and cos["Grok voice"] == "ara"
    assert mc["Change note"] == "yes" and cos["Change note"] == "yes"
    assert set(mc) == set(cos)
    # Production Master Craftsman keeps the walk (the owner's decision, 4 Dec 2026, #790); Chief of Staff's production
    # path stays direct. The pages follow the production file. Both partners share the Dev path.
    assert found["Guild"]["production_path"] == "walk, OpenAI only"
    assert found["Chief of Staff"]["production_path"] == "direct, the provider the owner chooses"
    assert found["Guild"]["dev_path"] == found["Chief of Staff"]["dev_path"]


def test_a_pinned_card_without_a_change_note_fails_the_page(tmp_path, monkeypatch):
    voice = ROOT / "domains/cos/voice"
    release = json.loads((voice / "pin.json").read_text())["release"]
    note = voice / "releases" / release / "CHANGES.md"
    text = note.read_text(encoding="utf-8")
    note.write_text("", encoding="utf-8")
    try:
        cos = next(item for item in domains() if item["domain"] == "Chief of Staff")
        assert cos["rows"][0]["Change note"] == "no"
    finally:
        note.write_text(text, encoding="utf-8")
