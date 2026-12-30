"""The All work list: a row's title is body text, whatever the shared page-title rule says.

30 December 2026, production: every thread title in the list was set in the 22px display face. components.css gives
that face to ``body.gu .wt-title`` for the Workshop topic's own title, and the work list uses the same class name on
its rows. The rule for a row has to be at least as specific, and come later.
"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "minimoi_portal" / "guild_ui" / "static"


def specificity(selector: str) -> tuple[int, int]:
    return len(re.findall(r"\.[\w-]+", selector)), len(re.findall(r"(?:^|[\s>])[a-z][\w-]*", selector))


def test_the_row_title_rule_outranks_the_shared_page_title_rule():
    shared = (STATIC / "components.css").read_text()
    assert re.search(r"body\.gu \.wt-title[^{]*\{[^}]*--gu-font-display", shared), "the shared rule this test guards against is gone: retire the test"
    rows = (STATIC / "css" / "work_thread.css").read_text()
    match = re.search(r"([^{}\n]*\.wt-row \.wt-title)\s*\{([^}]*)\}", rows)
    assert match and "--gu-font-body" in match.group(2)
    assert specificity(match.group(1).strip()) > specificity("body.gu .wt-title")
