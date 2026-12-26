"""A refused read of the filed Planning record sends the partner to the owner's working files (issue 977).

Seen on staging: asked for a file outside README.md, NOW.md, PLAN.md and documents/, the filed record refused with a
bare code, and the partner told the owner the document was not available without looking in the working files.
"""
import json
from pathlib import Path

from core.mc_tools import tasks_adapter
from core.mc_tools.tasks_adapter import PLANNING_READ_REFUSED

ROOT = Path(__file__).resolve().parents[2]


def test_each_refusal_about_what_the_record_holds_names_the_working_files_lookup():
    for code in ("planning_document_invalid", "planning_initiative_not_found", "planning_not_regular_file"):
        words = PLANNING_READ_REFUSED[code]
        assert "minimoi_shared_lookup" in words and "before telling the owner" in words, code


def test_the_handler_uses_those_words_and_keeps_the_plain_ones_for_other_codes():
    source = Path(tasks_adapter.__file__).read_text()
    assert 'PLANNING_READ_REFUSED.get(exc.code, "Planning Studio read refused.")' in source
    assert "planning_revision_conflict" not in PLANNING_READ_REFUSED


def test_both_copies_of_the_description_say_which_documents_open_and_where_the_rest_are():
    for rel in ("core/mc_tools/tools.json", "services/mc_operations/plugins/minimoi-tools/tools.json"):
        text = (ROOT / rel).read_text()
        json.loads(text)
        assert "a document is refused or missing, look in the owner's working files with minimoi_shared_lookup" in text, rel
        assert "only README.md, NOW.md, PLAN.md or Markdown under documents/" in text, rel
