"""#824: Chief of Staff's system text keeps everything that changes after everything that does not, so a provider can reuse
the beginning from one turn to the next."""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def C(monkeypatch, tmp_path):
    """The CoS app with its scheduler stubbed: importing it starts its loops (as tests/cos/test_history_wiring.py)."""
    for name in ("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.background", "apscheduler.triggers",
                 "apscheduler.triggers.cron", "apscheduler.triggers.interval"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")
    monkeypatch.setenv("DISABLE_TELEGRAM_POLL", "1")
    monkeypatch.setenv("COS_BACKEND_TYPE", "grok")
    monkeypatch.setenv("MINIMOI_LIMITS_DIR", str(tmp_path / "limits"))
    monkeypatch.setenv("COS_REMINDERS_DIR", str(tmp_path / "reminders"))
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module
    yield module
    sys.modules.pop("domains.cos.chief_of_staff", None)


@pytest.fixture
def live(monkeypatch, C):
    """What can differ between two turns, set by the test."""
    state = {"waiting": "waiting 1", "now": datetime(2026, 12, 6, 10, 0)}

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state["now"]
    monkeypatch.setattr(C, "_read_memory", lambda: "MEMORY TEXT")
    monkeypatch.setattr(C, "datetime", _Clock)
    import domains.cos.owner_waiting_client as W
    monkeypatch.setattr(W, "block", lambda portal=None: state["waiting"])
    return state


def test_two_turns_share_everything_before_the_mark(C, live):
    first = C._build_confer_context()["system_prompt"]
    live.update(waiting="waiting 2", now=datetime(2026, 12, 6, 10, 1))
    second = C._build_confer_context()["system_prompt"]
    stable, changing = first.split(C.CACHE_STABLE_END)
    assert second.split(C.CACHE_STABLE_END)[0] == stable and second != first
    assert "Working authority:" in stable and "MEMORY TEXT" in stable and "--- CONTEXT FILE ---" in stable
    for text in ("waiting 1", "10:00"):
        assert text in changing and text not in stable


def test_building_it_asks_no_other_service_and_no_database(C, live, monkeypatch):
    """#841: the operations status and the old build log are no longer read before a turn."""
    monkeypatch.setattr(C.requests, "get", lambda *a, **k: pytest.fail("asked another service"))
    monkeypatch.setattr(C, "_db", lambda: pytest.fail("asked the database"))
    text = C._build_confer_context()["system_prompt"]
    for gone in ("OPERATIONS STATUS", "BUILD STATE", "build-state snapshot"):
        assert gone not in text
    assert "The current Build Log is /minimoi/data/guild/build_queue.json." in text


def test_the_voice_briefing_has_the_same_text_without_the_mark(C, live):
    marked = C._build_confer_context()["system_prompt"]
    plain = C._build_system_prompt()
    assert C.CACHE_STABLE_END not in plain and C.CACHE_STABLE_END not in C._build_cos_voice_instructions("owner")
    assert marked.replace("\n" + C.CACHE_STABLE_END + "\n", "") == plain


def test_the_gateway_looks_for_the_same_mark(C):
    spec = importlib.util.spec_from_file_location("cache_affinity", REPO / "services/model_gateway/cache_affinity.py")
    gateway = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gateway)
    assert gateway.STABLE_END == C.CACHE_STABLE_END
