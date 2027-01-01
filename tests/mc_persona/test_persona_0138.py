"""Persona 0.1.38 (specs/mm13-path2.md, section 16; issue 974): his job role as a card, and one line that points to it.

It is a candidate. Which release is pinned is checked by the newest pinned release's own test, not here, so these hold
before the pin moves and after."""
import json
import os
import re
import shutil

import pytest

from core.mc_tools import cards, policy
from scripts.mc_persona import pin_release
from tests.mc_persona.test_container_persona import CONTAINER_WORKSPACE, RELEASES, REPO, lay_out, pinned_release, sha

NEW, OLD = RELEASES / "0.1.38", RELEASES / "0.1.36"
CARD = "skills/mc-workshop/SKILL.md"
POINTER = "Running the workshop well is your job: see the mc-workshop skill."


def test_it_is_the_pinned_text_plus_the_role_and_nothing_else():
    m = json.loads((NEW / "manifest.json").read_text())
    assert (m["version"], m["base"], m["status"]) == ("0.1.38", "0.1.36", "candidate")
    files = {p.relative_to(NEW).as_posix() for p in NEW.rglob("*") if p.is_file()}
    assert files == {p.relative_to(OLD).as_posix() for p in OLD.rglob("*") if p.is_file()} | {CARD}
    assert set(m["files"]) == files - {"manifest.json"}
    for name, digest in m["files"].items():
        assert sha((NEW / name).read_bytes()) == digest, name
    changed = {n for n in files - {CARD} if (NEW / n).read_bytes() != (OLD / n).read_bytes()}
    assert changed == {"AGENTS.md", "CHANGES.md", "manifest.json"}


def test_agents_gains_the_pointer_and_loses_only_two_repeated_passages():
    text = (OLD / "AGENTS.md").read_text()
    for was, now in (("persona 0.1.36", "persona 0.1.38"),
                     ("use governed actions. ", f"use governed actions. {POINTER} "),
                     ("Not a page of every issue, source and caveat, but:", "Answer:"),
                     (" The tool works on every model route.", "")):
        assert text.count(was) == 1, was
        text = text.replace(was, now)
    assert (NEW / "AGENTS.md").read_text() == text


def test_the_container_lays_the_card_out_and_the_text_stays_within_the_limits(tmp_path):
    r, ws = lay_out(tmp_path, "0.1.38")
    assert r.returncode == 0, r.stderr
    card = ws / CARD
    assert card.read_bytes() == (NEW / CARD).read_bytes()
    assert not os.access(card, os.W_OK) or os.geteuid() == 0
    loaded = (ws / "AGENTS.md").read_text().replace(str(ws), CONTAINER_WORKSPACE)
    assert loaded.count(POINTER) == 1 and "## What you answer for" not in loaded      # pointed to, not pasted in
    assert len(loaded) <= 7200                                                       # the limits of test_persona_0134
    assert len(loaded) + len((ws / "SOUL.md").read_text()) <= 10000


def test_the_role_names_no_tool_and_the_release_none_that_production_lacks():
    """The card is read on staging and in production, whose tools differ. A tool named in it could be one he lacks."""
    assert not re.search(r"minimoi_\w+|cos_\w+", (NEW / CARD).read_text())
    prod = json.loads((REPO / "services/mc_operations/policy/mc-policy.prod.json").read_text())
    has = {policy.HANDLERS[rule["handler"]].tool for rule in prod["rules"]}
    named = {n for p in NEW.rglob("*.md") if p.name != "CHANGES.md" for n in re.findall(r"\bminimoi_[a-z_]+[a-z]", p.read_text())}
    assert named and named <= has, named - has


def test_the_role_promises_no_clock_and_grants_nothing():
    card = (NEW / CARD).read_text()
    for held in ("You have no clock of your own and you cannot change a host.", "You have no background watch.",
                 "read the existing closeout first", "confirm that the request was actually sent before you say so",
                 "says nothing about another host",
                 "A responsibility gives you no new tool and no new permission.", "Production is changed only with a ticket and change control"):
        assert held in card, held


@pytest.fixture
def tree(tmp_path):
    """The files the pin tool reads and writes, in a copy, with 0.1.36 pinned whatever the repository pins."""
    for name in {f for f, _ in pin_release.NAMED} | {pin_release.RUNTIME, *pin_release.CATALOGUES}:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, tmp_path / name)
    for v in sorted({"0.1.36", "0.1.38", pinned_release()}):
        shutil.copytree(RELEASES / v, tmp_path / pin_release.PERSONA / "releases" / v)
    move(tmp_path, "0.1.36")
    return tmp_path


def move(root, release):
    for name, text in pin_release.plan(root, release)[1].items():
        (root / name).write_text(text)


def test_moving_the_pin_gives_him_the_card_everywhere_and_moving_it_back_restores_every_byte(tree):
    names = {f for f, _ in pin_release.NAMED} | {pin_release.RUNTIME, *pin_release.CATALOGUES}
    before = {n: (tree / n).read_bytes() for n in names}
    move(tree, "0.1.38")
    assert all((tree / n).read_bytes() != before[n] for n in names)
    served = sorted(cards.catalogue(tree / pin_release.PERSONA))
    assert "mc-workshop" in served
    for agent in ("mc-agent", "mc-chat"):
        assert sorted(json.loads((tree / pin_release.RUNTIME).read_text())["agents"]["entries"][agent]["skills"]) == served
    for name in pin_release.CATALOGUES:
        tool = next(t for t in json.loads((tree / name).read_text())["tools"] if t["name"] == "minimoi_open_card")
        assert sorted(tool["parameters"]["properties"]["name"]["enum"]) == served
    move(tree, "0.1.36")
    assert {n: (tree / n).read_bytes() for n in names} == before


def test_the_pin_is_not_moved_to_a_changed_release_or_from_places_that_disagree(tree):
    dockerfile = tree / pin_release.DOCKERFILE
    text = dockerfile.read_text()
    dockerfile.write_text(text.replace("minimoi.persona=0.1.36 ", "minimoi.persona=0.1.35 "))
    with pytest.raises(SystemExit, match="does not name 0.1.36 once"):
        pin_release.plan(tree, "0.1.38")
    dockerfile.write_text(text)
    with open(tree / pin_release.PERSONA / "releases/0.1.38" / CARD, "a") as f:
        f.write("changed")
    with pytest.raises(SystemExit, match="differs from its manifest"):
        pin_release.plan(tree, "0.1.38")
    with pytest.raises(SystemExit, match="cannot be read"):
        pin_release.plan(tree, "9.9.9")


def test_every_place_agrees_with_the_pin_now():
    pin_release.plan(REPO)
