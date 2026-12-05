"""Structure checks for personas/ (draft 0.1.0, not wired).

These check shape only: every partner has every layer, the precedence order
is defined, tone files stay short, and no personal name is written in.
Behaviour (tone) tests come with build step 5 of the persona lifecycle spec.
"""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "personas"
PARTNERS = ["master-craftsman", "chief-of-staff"]
REQUIRED = ["manifest.json", "invariants.json", "identity.md", "role.md",
            "voices.json", "CHANGES.md", "tone/default.md"]
INVARIANT_KEYS = {"name", "relationship", "pronoun", "never_claims_to_be",
                  "never", "default_language", "pronunciation", "change_rule"}
# The owner's name comes from configuration (owner_name), never from these files.
FORBIDDEN_NAMES = ["robert", "vanstedum", "van stedum"]


def _precedence():
    return json.loads((ROOT / "precedence.json").read_text())


def test_precedence_order_defined():
    p = _precedence()
    assert p["order"] == ["invariants", "house", "identity", "role", "tone"]
    assert "form only" in p["surface_rules"]


def test_shared_layers_present():
    for rel in ["README.md", "SOURCES.md", "house/manner.md",
                "surfaces/voice.md", "surfaces/chat.md"]:
        assert (ROOT / rel).is_file(), rel


@pytest.mark.parametrize("partner", PARTNERS)
def test_partner_has_every_layer(partner):
    base = ROOT / "partners" / partner
    for rel in REQUIRED:
        assert (base / rel).is_file(), f"{partner}/{rel}"


@pytest.mark.parametrize("partner", PARTNERS + ["../kits/partner"])
def test_invariants_keys(partner):
    inv = json.loads((ROOT / "partners" / partner / "invariants.json").read_text())
    assert INVARIANT_KEYS <= set(inv)
    for other in ["ChatGPT", "OpenAI", "Claude", "Grok"]:
        assert other in inv["never_claims_to_be"]


@pytest.mark.parametrize("partner", PARTNERS)
def test_manifest_points_at_real_files(partner):
    base = ROOT / "partners" / partner
    m = json.loads((base / "manifest.json").read_text())
    assert m["persona"] == partner
    assert m["wired"] is False
    for rel in m["layers"].values():
        assert (base / rel).exists(), rel
    for rel in [m["house"], *m["surfaces"]]:
        assert (base / rel).resolve().is_file(), rel


def test_tone_files_stay_short():
    cap = _precedence()["tone_max_chars"]
    tones = list(ROOT.glob("**/tone/*.md"))
    assert tones
    for f in tones:
        assert len(f.read_text()) <= cap, f


def test_no_personal_name_in_persona_files():
    for f in ROOT.rglob("*"):
        if f.is_file():
            text = f.read_text().lower()
            for name in FORBIDDEN_NAMES:
                assert name not in text, f"{name!r} in {f.relative_to(ROOT)}"


def test_nothing_imports_personas_yet():
    """Structure only: no runtime code reads personas/ until the projection step."""
    repo = ROOT.parent
    hits = []
    for d in ["services", "domains", "core", "docker", "scripts"]:
        for f in (repo / d).rglob("*.py") if (repo / d).exists() else []:
            if "personas/partners" in f.read_text(errors="ignore"):
                hits.append(str(f.relative_to(repo)))
    assert hits == []
