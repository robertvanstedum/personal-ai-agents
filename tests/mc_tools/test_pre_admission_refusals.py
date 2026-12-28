"""#681: no effect, no admission, bounded diagnostics, safe owner attribution."""
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from core.mc_tools import binding, refusals
from core.mc_tools.service import ToolService, refused

RUN = "chatcmpl_00000000-0000-4000-8000-000000000001"
CONTEXT = dict(session_key="private-session", agent_id="mc-chat", run_id=RUN,
               tool_call_id="call-1", instance_id="a" * 32)


class Cursor:
    def __init__(self, duplicate=False):
        self.statements = []
        self.rows = [None, ("existing-refusal",)] if duplicate else [("new-refusal",)]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql, args):
        self.statements.append((sql, args))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


def service(duplicate=False):
    cursor = Cursor(duplicate)

    @contextmanager
    def tx():
        yield SimpleNamespace(cursor=lambda: cursor)

    svc = SimpleNamespace(_tx=tx, principal="owner", environment="dev", allowed_agents={"mc-chat"}, show=Mock())
    svc._show = svc.show
    return svc, cursor


def test_schema_refusal_is_recorded_without_policy_or_handler():
    svc = ToolService(lambda: None, principal="owner", environment="dev")
    with patch.object(svc, "_admitting_policy") as policy, patch.object(refusals, "record") as record:
        result = svc.call("minimoi_issue_create", {"title": "x", "body": "private draft"}, **CONTEXT)
    assert result["status"] == "refused"
    policy.assert_not_called()
    record.assert_called_once()
    assert "private draft" not in repr(record.call_args)


def test_policy_refusal_and_request_state_reset():
    svc = ToolService(lambda: None, principal="owner", environment="dev")
    svc._admitted.turn = (99, 1, "old-call")
    svc._admitted.did_admit = True
    with patch.object(refusals, "record") as record:
        result = svc.call("minimoi_issue_create", {"title": "Valid title", "body": "Synthetic body text"}, **CONTEXT)
    assert result["code"] == "policy_unavailable"
    assert svc._admitted.turn is None
    record.assert_called_once()


@pytest.mark.parametrize("status,admitted", [("done", False), ("unknown", False)])
def test_no_duplicate_audit_for_other_results_or_admitted_calls(status, admitted):
    svc = ToolService(lambda: None, principal="owner", environment="dev")

    def call(*args, **kwargs):
        svc._admitted.did_admit = admitted
        return dict(status=status, code="tool_unavailable", message="bounded", data={})

    with patch.object(svc, "_call", side_effect=call), patch.object(refusals, "record") as record:
        svc.call("minimoi_issue_create", {}, **CONTEXT)
    record.assert_not_called()


@pytest.mark.parametrize("duplicate", [False, True])
def test_live_refusal_is_durable_and_visible_without_admitting(duplicate):
    svc, cursor = service(duplicate)
    answer = refused("tool_arguments_invalid")
    live = SimpleNamespace(ledger_id=7, generation=2, conversation_id="c-owner", note_request_id="owner-note")
    with patch.object(binding, "resolve", return_value=live), patch.object(binding, "admit") as admit:
        refusals.record(svc, "minimoi_issue_create", answer, **CONTEXT)
    assert answer["data"]["refusal_recorded"] is True
    assert cursor.statements[0][1][-2:] == (7, 2)
    assert "private-session" not in repr(cursor.statements)
    assert "Those tool arguments do not fit" in svc.show.call_args.args[2]
    assert svc.show.call_args.args[0] == "c-owner"
    admit.assert_not_called()


def test_a_repeated_refusal_in_one_reply_adds_one_line_not_one_each():
    """Issue 1019: nine identical lines stood in the owner's chat. The first refusal of a tool and reason in a reply is
    shown; every later one writes the same second note, which the platform keeps once."""
    live = SimpleNamespace(ledger_id=7, generation=2, conversation_id="c-owner", note_request_id="owner-note")
    keys = []
    for mine in ("first-refusal", "second-refusal", "third-refusal"):
        svc, cursor = service()
        cursor.rows = [(mine,), ("first-refusal",)]          # the insert's id, then the reply's first for this tool and code
        with patch.object(binding, "resolve", return_value=live):
            refusals.record(svc, "minimoi_host_read", refused("tool_arguments_invalid"), **CONTEXT)
        keys.append(svc.show.call_args.args[1])
        assert any("pg_advisory_xact_lock" in sql for sql, _ in cursor.statements)
    assert keys == ["tool-refusal-first-refusal", "tool-refusal-again-first-refusal", "tool-refusal-again-first-refusal"]
    assert "again in this reply" in svc.show.call_args.args[2] and "Host read" in svc.show.call_args.args[2]


def test_unbound_refusal_is_recorded_without_conversation_attachment():
    svc, cursor = service()
    answer = refused("tool_turn_not_live")
    with patch.object(binding, "resolve", side_effect=binding.NotBound("tool_turn_not_live")):
        refusals.record(svc, "minimoi_issue_create", answer, **CONTEXT)
    assert cursor.statements[0][1][-2:] == (None, None)
    svc.show.assert_not_called()
    assert answer["data"]["refusal_recorded"] is True


def test_untrusted_values_are_not_written_or_shown():
    svc, cursor = service()
    answer = dict(status="refused", code="secret draft", message="secret draft", data={})
    with patch.object(binding, "resolve", side_effect=binding.NotBound("tool_session_invalid")):
        refusals.record(svc, "secret draft", answer, **{**CONTEXT, "run_id": "secret draft", "tool_call_id": "bad id"})
    values = cursor.statements[0][1]
    assert values[3:7] == ("unknown", "tool_refused", None, None)
    svc.show.assert_not_called()


def test_failed_audit_keeps_refusal_and_makes_no_receipt_claim():
    svc, _ = service()
    svc._tx = Mock(side_effect=RuntimeError("storage down"))
    answer = refused("tool_unavailable")
    refusals.record(svc, "minimoi_issue_create", answer, **CONTEXT)
    assert answer["status"] == "refused"
    assert answer["data"] == {"refusal_recorded": False}
    svc.show.assert_not_called()


def test_display_failure_preserves_durable_refusal():
    svc, _ = service()
    svc.show.side_effect = RuntimeError("display down")
    answer = refused("tool_not_in_policy")
    live = SimpleNamespace(ledger_id=7, generation=2, conversation_id="c-owner", note_request_id="owner-note")
    with patch.object(binding, "resolve", return_value=live):
        refusals.record(svc, "minimoi_issue_create", answer, **CONTEXT)
    assert answer["status"] == "refused"
    assert answer["data"]["refusal_recorded"] is True


def test_rolled_back_admission_does_not_suppress_refusal():
    svc = ToolService(lambda: None, principal="owner", environment="dev")

    def call(*args, **kwargs):
        svc._admitted.turn = (7, 2, "call-1")  # _bind ran, then its transaction rolled back.
        return refused("tool_turn_stopped")

    with patch.object(svc, "_call", side_effect=call), patch.object(refusals, "record") as record:
        svc.call("minimoi_issue_create", {}, **CONTEXT)
    record.assert_called_once()


def test_room_renderer_keeps_fixed_generic_refusal_and_drops_unknown_codes():
    cursor = Cursor()
    cursor.fetchall = lambda: [("unknown", "tool_refused", False), ("unknown", "untrusted-text", False),
                               ("unknown", "tool_refused", False)]
    conn = SimpleNamespace(cursor=lambda: cursor)
    lines = refusals.for_turn(conn, principal="owner", environment="dev", ledger_id=7,
                             generation=2, conversation_id="c-owner", note_id="owner-note")
    assert lines == ["Platform: in this reply, a tool request of MC's was refused (tool_refused): MiniMoi refused that safely. Nothing was done."]
