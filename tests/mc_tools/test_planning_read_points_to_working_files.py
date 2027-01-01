"""What a planning read that found nothing tells the partner (issues 977 and 1062).

Seen on staging: asked for a file the filed record does not open, the partner told the owner the document was not
available without looking in the working files. Seen on production: the refusal then named a lookup MC's policy lacks.
The behaviour is checked in tests/partnership/test_planning_documents.py; this file checks the words and the schemas.
"""
import json
import re
from pathlib import Path

import pytest

from core.mc_tools import planning_words

ROOT = Path(__file__).resolve().parents[2]
CATALOGUES = ("core/mc_tools/tools.json", "services/mc_operations/plugins/minimoi-tools/tools.json")
COS = (ROOT / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()


def test_each_refusal_about_what_the_record_holds_gives_a_next_step_that_exists():
    for code in planning_words._ELSEWHERE:
        assert "call the_tool" in planning_words.refused(code, "the_tool", True), code
        assert "If the_tool is among your tools" in planning_words.refused(code, "the_tool", None), code
        assert "the_tool" not in planning_words.refused(code, "the_tool", False), code
    assert planning_words.refused("planning_revision_conflict", "the_tool", True) is None


def test_every_refusal_of_a_read_has_words():
    from services.partnership_tasks import planning_studio
    source = Path(planning_studio.__file__).read_text()
    for code in set(re.findall(r"Refused\('(planning_(?:document|part|file|not_regular)\w*)'\)", source)):
        assert planning_words.refused(code, "t", None), code


def _planning_read(rel):
    tools = json.loads((ROOT / rel).read_text())["tools"]
    return next(t for t in tools if t["name"] == "minimoi_planning_read")


def test_the_two_catalogues_are_the_same_file():
    assert (ROOT / CATALOGUES[0]).read_bytes() == (ROOT / CATALOGUES[1]).read_bytes()


@pytest.mark.parametrize("rel", CATALOGUES)
def test_the_description_says_what_opens_how_to_go_on_and_names_the_lookup_with_a_condition(rel):
    tool = _planning_read(rel)
    text, fields = tool["description"], tool["parameters"]["properties"]
    assert "HTML under documents/ or handoffs/" in text and "if minimoi_shared_lookup is among your tools" in text
    assert fields["part"] == {"type": "integer", "minimum": 1, "maximum": 1000}
    assert fields["list"] == {"type": "string", "enum": ["documents"]}


def test_chief_of_staff_is_told_the_same_and_offered_the_same_arguments():
    mine = _planning_read(CATALOGUES[0])["description"]
    for sentence in ("What opens: ", "An HTML page comes as extracted text"):
        start = mine.index(sentence)
        assert mine[start:mine.index(". ", start)] in COS
    assert "list: {type: 'string', enum: ['documents']}, part: {type: 'integer', minimum: 1, maximum: 1000}" in COS
