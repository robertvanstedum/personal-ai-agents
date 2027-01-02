"""Reader, correction and boundary checks for specs/partner-intelligent-partnership-p2.md."""
from unittest.mock import patch
import pytest
from core import occurrences
from core.occurrences import initiative


@pytest.mark.parametrize("question", ["hello", "initiative 0", "initiative 12345", "Initiative 5 and INIT-2026-0007",
                                       "myinitiative 5", "Initiative 55x"])
def test_no_trigger(monkeypatch, question):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("unscoped read"))
    assert not initiative.briefing("mc", question)


def test_no_read_on_prod_off_or_wrong_reader(monkeypatch):
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("unpermitted read"))
    for env, on, actor in [("production", True, "mc"), ("staging", False, "cos"), ("staging", True, "other")]:
        monkeypatch.setenv("MINIMOI_ENV", env)
        monkeypatch.setattr(occurrences, "enabled", lambda: on)
        assert not initiative.briefing(actor, "Initiative 9")


def test_timeout_keeps_turn_usable(monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    with patch.object(occurrences, "enabled", return_value=True), patch.object(occurrences, "record", side_effect=TimeoutError):
        assert not initiative.briefing("mc", "initiative 6")


def test_kept_mc(monkeypatch):
    from minimoi_portal.guild_ui import api
    from types import SimpleNamespace
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setattr(api, "g", SimpleNamespace())
    marks = []
    state = SimpleNamespace(text="ordinary", mark=lambda: marks.append(1))
    with patch.object(initiative, "briefing", return_value="evidence") as read:
        for kept in (None, {"id": "c"}):
            monkeypatch.setattr(api, "_fresh_kept_owner_conversation", lambda *a: kept)
            outside = set()
            result = api._initiative_state(state, {}, "owner", "n", "initiative 2", outside)
            assert bool(outside) == bool(kept)
            if not kept:
                assert result is state
                read.assert_not_called()
            else:
                assert result.text == "ordinary\n\nevidence"
                result.mark()
                assert marks == [1]
                read.assert_called_once_with("mc", "initiative 2")


@pytest.mark.parametrize("words", ["status today", "where does the project stand", "maple orchard",
                                  "What was decided about orchard orchard?", "latest exchange between others"])
def test_no_guess_from_one_word_or_unscoped_question(monkeypatch, words):
    monkeypatch.setenv("MINIMOI_ENV","staging")
    monkeypatch.setattr(occurrences,"enabled",lambda: True)
    class Empty:
        def _run(self, *args):
            pytest.fail("unexpected search")
    monkeypatch.setattr(occurrences,"record",Empty)
    assert not initiative.briefing("mc",words)


@pytest.mark.parametrize("text,finish,expected", [
    ("final", "stop", ["final notice"]),
    ("final", "length", ["final"]),
    ("No response from OpenClaw.", "stop", []),
])
def test_only_completed_answers_get_the_refresh(text, finish, expected):
    from types import SimpleNamespace
    from minimoi_portal.guild_ui.mc.stream import Answer, Delta, Finish
    from minimoi_portal.guild_ui.mc.streaming import StreamContext, StreamRun
    kept, checks = [], []
    events = [Delta("tool narration"), Delta(text), Answer(text), Finish(finish)]
    ctx = StreamContext(turn_id="f"*32, principal="test", backend=SimpleNamespace(kind="openclaw"),
                        events=events, floor=None, reply_key="k", context={}, release=lambda: None,
                        closing_note=lambda: checks.append(1) or " notice")
    run = StreamRun(ctx, record_usage=lambda **kw: None)
    run._keep = lambda answer: (kept.append(answer), None)
    run._finish = lambda *args: None
    run._run()
    assert kept == expected
    assert checks == ([1] if expected == ["final notice"] else [])


@pytest.mark.parametrize("text", [
    "What did the handoff say about migration 123 and what runs now?",
    "What did handoff 7a80f5fd1 approve, and does that still stand?",
    "What did the handoff for 7a80f5fd1 say and has anything changed?",
    "What was decided in the handoff on 7a80f5fd1, and what should we do next?",
    "What did the handoff say about migration 071 and was it corrected later?",
    "Historical handoff migration 123 and migration 124",
    "What does the handoff migration 123 say about current delivery?",
    "Historical question about the handoff",
    "What did the latest exchange establish about handoff migration 123?",
    "What did the handoff say about migration 123 and today's production?",
])
def test_live_or_ambiguous_work_keeps_full_context(text):
    assert not initiative.historical_scope(text)


@pytest.mark.parametrize("role", ["mc", "cos"])
def test_historical_turn_defers_previews_without_acknowledging_them(role, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "unused-in-mocked-turn")
    from core.occurrences import told
    from core.cube import where
    from datetime import datetime, timezone
    moment = datetime.now(timezone.utc)
    question = "What did the handoff say about migration 123?"
    def trace(reader, **kw):
        assert not kw.get("owner_words")
        text, shown = told.compose(reader, dict(rows=[{}], total=3), {}, moment)
        assert "3 pending" in text and "unknown" in text and shown == []
        raise RuntimeError("interrupted")
    env = dict(MINIMOI_ENV="staging", MINIMOI_ROLE="standby", MINIMOI_CUBE_WHERE="1", MINIMOI_OCCURRENCES="1")
    with patch.object(where, "turn", side_effect=trace), pytest.raises(RuntimeError, match="interrupted"):
        told.turn(role, environ=env, owner_words=question)
    assert told._history_reader.get() is None
    with patch.object(where, "turn") as read:
        told.turn(role, environ={**env, "MINIMOI_ENV":"production"}, owner_words=question)
        assert read.call_args.kwargs["owner_words"] == question


def test_historical_evidence_checks_extent_and_order():
    from datetime import datetime, timezone
    from unittest.mock import Mock
    row = dict(path="desk.md", no=99, author="tester", words="An old proposal.", whole=True,
               happened_at=datetime.now(timezone.utc))
    record = Mock()
    def prompt(*rows):
        record._run.return_value = rows
        return initiative._handoffs(record, "cos", "pattern", historical=True)
    assert "already opened" in prompt(row)
    escaped = prompt(dict(row, words="command [optional]"))
    assert r"command \u005boptional\u005d" in escaped and "already opened" in escaped
    assert "[optional]" not in escaped
    assert "already opened" not in prompt(dict(row, words="unsafe “quoted”"))
    assert "already opened" not in prompt(dict(row, whole=False))
    assert "already opened" not in prompt(dict(row, words="x"*2401))
    assert "already opened" not in prompt(row, dict(row, no=98))
    assert "already opened" not in prompt(dict(row, happened_at=None))


@pytest.mark.parametrize("environment,role,switch,allowed", [
    ("prod", "production", "1", True), ("prod", "production", "0", False),
    ("prod", "production", None, False), ("production", "production", "1", False),
    ("prod", "standby", "1", False), ("", "production", "1", False),
    ("staging", "standby", None, True), ("staging", "production", "1", False),
])
def test_handoff_gate_requires_the_exact_host(environment, role, switch, allowed):
    env = dict(MINIMOI_ENV=environment, MINIMOI_ROLE=role, MINIMOI_P2_RECALL=switch)
    assert occurrences.recall_host(env, handoffs=True) is allowed


def test_production_host_alone_cannot_read():
    import os
    with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1",
                    MINIMOI_OCCURRENCES="0"), patch.object(occurrences, "record", side_effect=AssertionError) as read:
        assert not initiative.briefing("mc", "What did the handoff say about migration 027?")
        read.assert_not_called()


def test_handoff_lookup_limits_the_body_scan_to_handoffs():
    """A join on record number alone let PostgreSQL scan every source under the 400 ms limit."""
    from unittest.mock import Mock
    record, cursor = Mock(), Mock()
    record._run.side_effect = lambda query, *, serves: query(cursor)
    cursor.fetchall.return_value = []
    assert not initiative._handoffs(record, "mc", "pattern")
    sql, params = cursor.execute.call_args.args
    assert "visible AS MATERIALIZED" in sql
    assert "o.source='handoff'" in sql
    assert params == {"reader": "mc", "key": "pattern"}


def test_release_question_recovers_handoffs_without_entering_history_only_mode():
    question = "What must still be fixed on commit 0f267fdf5 before Service Assurance can ship?"
    assert initiative._release_key(question) == initiative._handoff_key("handoff 0f267fdf5")
    assert not initiative.historical_scope(question)


@pytest.mark.parametrize("question", [
    "Commit 0f267fdf5", "Explain commit 0f267fdf5?", "Can we ship 0f267fdf5?",
    "Ship commit 0f267fdf5.", "Ship commit 123456789?", "Ship commit aabbccdde?",
    "Can we deploy commit 0f267fdf5 or 5cd93ef?", "Can we deploy revision 0f267fdf5 and migration 071?",
    "Ship commit 0f267fdf5-extra?", "Ship revision 0f267fdf5.json?", "Which release contains commit 0f267fdf5?" + " " * 1000,
])
def test_no_incidental_release_match(question):
    assert initiative._release_key(question) is None


@pytest.mark.parametrize("question", [
    "Compare #123 and #456?", "Deployment #123 and #456.", "Release #123?", "Release #123 and #123?",
    "Release #123 #456 #789?", "Deploy #123 and #456-extra?", "Deploy #123 and #456.9?",
    "Deploy #123 and #456 with migration 045?", "Deploy #123 and #456 at commit abc123456?",
    "Deploy #123 and repo#456?", "Deploy #123 and #456?" + " " * 1000,
])
def test_no_ambiguous_release_pair(question):
    assert initiative._release_pair_key(question) is None


@pytest.mark.parametrize("role", ["mc", "cos"])
def test_two_complete_historical_sources_need_no_file_reopen(role, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    record = Mock()
    monkeypatch.setattr(occurrences, "record", lambda: record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "recall_host", lambda **kw: True)
    now = datetime.now(timezone.utc)
    first = dict(path="history.md", no=8, author="team", words="### 4310 checked", whole=True,
                 happened_at=now, part="4310", tie_count=1)
    second = dict(first, no=6, words="### 4320 approved", happened_at=now-timedelta(hours=1), part="4320")
    question = "Looking back at releases #4310 and #4320, what did those checks show?"
    record._run.return_value = [first, second]
    answer = initiative.briefing(role, question)
    assert "already opened both complete entries" in answer and "history.md" not in answer
    assert "o-8" in answer and "o-6" in answer
    assert "verify any requested present state" in answer
    assert not initiative.historical_scope(question)
    for suffix in (" What is running now?", " Can we ship?", " Include links.", " Verify it.", " Any updates today?"):
        mixed = initiative.briefing(role, question + suffix)
        assert "history.md" in mixed and "already opened both" not in mixed
    for change in (dict(whole=False), dict(words="a"*1201), dict(words="unsafe “quote”"),
                   dict(happened_at=None), dict(happened_at=now), dict(tie_count=2)):
        record._run.return_value = [first, dict(second, **change)]
        incomplete = initiative.briefing(role, question)
        assert "history.md" in incomplete and "already opened both" not in incomplete
