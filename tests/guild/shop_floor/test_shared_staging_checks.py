"""Explicit recipient and scope checks for the shared read-only staging format."""
import pytest
from minimoi_portal.guild_ui.work_threads import paired_checks

PREFIX = "Ask Codex to verify E21 and Claude Code to independently check conversation isolation."
LIMIT = " Use only read-only checks and synthetic test data."
REQUEST = PREFIX + LIMIT


def test_distinct_assignments(monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    assert paired_checks(REQUEST) == {
        "codex": "verify E21." + LIMIT,
        "claude-code": "independently check conversation isolation." + LIMIT,
    }


@pytest.mark.parametrize("text", [
    PREFIX,
    "If available, " + REQUEST,
    REQUEST + " Then deploy.",
    REQUEST.replace("Claude Code", "Codex"),
    REQUEST.replace("Codex", "Grok"),
    REQUEST.replace("E21", "private files"),
    REQUEST.replace("verify", "deploy"),
    REQUEST.replace("isolation", "isolation or publish"),
])
def test_reject_scope_changes(monkeypatch, text):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    assert paired_checks(text) is None


def test_disabled_outside_staging(monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "production")
    assert paired_checks(REQUEST) is None
