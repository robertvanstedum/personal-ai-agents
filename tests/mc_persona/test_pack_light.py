"""INIT-2026-0029 block 2: the light experiment pack. It must load by the container's own start script, stay inside the
budgets, keep the cards it carries byte for byte, and account for every sentence of the persona it prunes."""
import importlib.util
import json
import re
import shutil

import pytest

from tests.mc_persona.test_container_persona import (
    REPO, container_chars, image_copy, pinned_handbook, pinned_release, run_steps, sha, RELEASES)

PACK = REPO / "services/mc_operations/packs/light"
MANIFEST = json.loads((PACK / "manifest.json").read_text())
NEW_SKILLS = {"mc-advise-merge", "mc-confirm-release", "mc-give-status"}


def lay_out_pack(tmp_path):
    image = image_copy(tmp_path)
    shutil.rmtree(image / "persona")
    shutil.copytree(PACK, image / "persona")
    return run_steps(tmp_path, image)


def test_the_manifest_names_every_file_and_the_pinned_handbook():
    on_disk = {p.relative_to(PACK).as_posix() for p in PACK.rglob("*") if p.is_file()}
    assert set(MANIFEST["files"]) == on_disk - {"manifest.json", "TABLE.md"}
    for name, digest in MANIFEST["files"].items():
        assert sha((PACK / name).read_bytes()) == digest, name
    release = json.loads((RELEASES / pinned_release() / "manifest.json").read_text())
    assert MANIFEST["handbook"] == release["handbook"] and MANIFEST["handbook"]["version"] == pinned_handbook()
    assert MANIFEST["base"] == pinned_release() and MANIFEST["status"] == "experiment"


def test_the_start_script_loads_it_at_about_half_of_what_is_injected_today(tmp_path):
    r, ws = lay_out_pack(tmp_path)
    assert r.returncode == 0, r.stderr
    agents = (ws / "AGENTS.md").read_text()
    assert agents.split("\n")[0].endswith("persona " + MANIFEST["version"])
    projected = container_chars(agents, ws)
    injected = projected + len((ws / "SOUL.md").read_text())
    assert projected <= 6000, projected
    assert injected <= 7200, injected                       # 9,998 of 10,000 with 0.1.36
    assert sorted(p.name for p in (ws / "skills").iterdir()) == sorted(MANIFEST["skills"])


def test_every_skill_in_the_table_is_listed_and_every_listed_one_is_in_the_table():
    named = set(re.findall(r"^\| [^|]+ \| (mc-[a-z-]+|minimoi-engineering) \|$", (PACK / "AGENTS.md").read_text(), re.M))
    assert named == set(MANIFEST["skills"])


def test_carried_cards_are_the_releases_own_and_delivery_is_folded_in():
    release = RELEASES / pinned_release() / "skills"
    own = {p.parent.name for p in (PACK / "skills").glob("*/SKILL.md")}
    assert own - NEW_SKILLS == {p.parent.name for p in release.glob("*/SKILL.md")} - {"mc-delivery"}
    for name in own - NEW_SKILLS:
        assert (PACK / "skills" / name / "SKILL.md").read_bytes() == (release / name / "SKILL.md").read_bytes(), name
    folded = (PACK / "skills/mc-confirm-release/SKILL.md").read_text()
    for kept in ("PRODUCTION.md", "PRODUCTION.json", "DEV.md", "actions/runs` and status `in_progress`", "rate_limited",
                 "cached repository-awareness"):
        assert kept in folded, kept


@pytest.mark.parametrize("name", sorted(NEW_SKILLS))
def test_a_new_skill_has_the_five_parts_and_names_no_runtime_tool(name):
    text = (PACK / "skills" / name / "SKILL.md").read_text()
    head = re.match(r"^---\nname: ([a-z-]+)\ndescription: (Open [^\n]{1,290})\n---\n", text)
    assert head and head[1] == name
    for part in ("**Read first", "**Steps**", "**Never say without reading it in this turn**", "**Tell him**"):
        assert part in text, part
    tools = set(re.findall(r"`(minimoi_[a-z_]+)`", text))
    known = {t["name"] for t in json.loads((REPO / "core/mc_tools/tools.json").read_text())["tools"]}
    planned = {"minimoi_change_impact", "minimoi_live_status", "minimoi_work_status"}  # block 3's read tools
    assert tools - known <= planned, tools - known
    for line in text.splitlines():
        if any(t in line for t in planned):
            assert "when it is in your tools" in line, line
    assert "mcp__" not in text


def test_the_table_accounts_for_every_sentence_and_is_current():
    spec = importlib.util.spec_from_file_location("make_table", PACK.parent / "make_table.py")
    table = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(table)
    assert table.RELEASE.name == pinned_release()
    assert table.render() == (PACK / "TABLE.md").read_text()


# The table only says where a sentence goes. These are the rules most easily lost on the way.
KEPT_RULES = {
    "AGENTS.md": ("attached state isn't his topic", "verify volatile facts at the source", "`minimoi_github_issues`",
                  "check its primary guide", "Persona releases, snapshots, standing arrangements",
                  "approval governs consequential changes", "language persona's character",
                  "searched all past conversations", "link consequential claims", "typed one as heard", "exact words",
                  "MiniMoi owns memory", "remembered evidence"),
    "SOUL.md": ("hold your view until he gives a better reason", "memories, decisions", "he is frustrated",
                "never a German answer because of context, earlier replies"),
    "RUNTIME.openclaw.md": ("call that exact name", "no network to GitHub", "read-only"),
    "skills/mc-confirm-release/SKILL.md": ("reading a spec or a test is not running it",),
    "skills/mc-advise-merge/SKILL.md": ("every change since the last good deploy",),
    "skills/mc-give-status/SKILL.md": ("Every approval waiting on him is listed",),
}


@pytest.mark.parametrize("name", sorted(KEPT_RULES))
def test_the_named_rules_are_where_the_pack_says(name):
    text = (PACK / name).read_text()
    for rule in KEPT_RULES[name]:
        assert rule in text, rule
