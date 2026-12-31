"""Why a provider refused a turn for money: the account is out of credit, or the plan's usage limit is reached.

Read only from the text of a turn the provider reported as failed, never from an agent's answer. Only a fixed code leaves
this module; the provider's own words do not.
``services/rooms_connector/claude_runner.py`` holds the same patterns, because a meeting seat's image has no ``core/``."""
from __future__ import annotations

import re

OUT_OF_CREDIT, USAGE_LIMIT = "out_of_credit", "usage_limit"
_CREDIT = re.compile(r"credit balance|out of credits?|insufficient[ _](?:credits?|funds?|balance|quota)|payment required|\b402\b", re.I)
_LIMIT = re.compile(r"usage[ _]?limit|\b(?:session|weekly|daily|monthly|5-hour|opus|sonnet) limit\b|hit your limit|limit reached", re.I)


def spent_code(words) -> str | None:
    """``out_of_credit``, ``usage_limit`` or None. A short rate limit is neither: a retry helps there."""
    words = words if isinstance(words, str) else ""
    return OUT_OF_CREDIT if _CREDIT.search(words) else USAGE_LIMIT if _LIMIT.search(words) else None
