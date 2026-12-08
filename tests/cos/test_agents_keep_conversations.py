"""Neither partner's conversations are archived for being quiet (replay on staging, 8 December: OpenClaw's default archives a
session after 30 days without use, and an archived session no longer answers)."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("agent", ["cos-agent-a", "mc-agent-container", "mc-agent"])
def test_a_quiet_conversation_is_kept_for_ten_years_and_never_reset(agent):
    session = json.loads((ROOT / "docker" / agent / "openclaw.json").read_text(encoding="utf-8"))["session"]
    assert session == {"reset": {"mode": "none"}, "maintenance": {"pruneAfter": "3650d"}}      # the entry limit stays at its default
