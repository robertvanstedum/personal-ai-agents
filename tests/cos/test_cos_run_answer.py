"""CoS keeps her answer, not the narration between tool steps (Dev, 11 Nov 2026). The plugin reports a run's final step;
the listener keeps it for that exact run; the reply keeps it only when the stream ends with it."""
from domains.cos.backends.openclaw_backend import answer_text
from tests.cos.test_cos_tool_listener import RUN, live, rig, sealed  # noqa: F401  (fixture)


def test_the_final_step_is_kept_for_its_own_run_only(rig):
    client, bindings, _ = rig
    live(bindings)
    r = client.post("/internal/cos/v1/answer", json={"text": "The answer."}, headers=sealed())
    assert r.status_code == 200 and r.json["status"] == "kept"
    assert bindings.answer_for_run(RUN.format(1)) == "The answer."
    assert bindings.answer_for_run(RUN.format(2)) is None


def test_a_bad_or_unsealed_report_is_refused(rig):
    client, bindings, _ = rig
    live(bindings)
    for body in ({"text": ""}, {"text": "x", "extra": 1}, {"text": 5}, {"text": "x" * 40_001}):
        assert client.post("/internal/cos/v1/answer", json=body, headers=sealed()).status_code == 400
    assert client.post("/internal/cos/v1/answer", json={"text": "x"}, headers={"Authorization": "Bearer nope"}).status_code in (401, 403)
    assert bindings.answer_for_run(RUN.format(1)) is None


def test_the_reply_keeps_the_final_step_only_when_the_stream_ends_with_it():
    streamed = "The helper returned a result. I'll review it first.CoS reviewed the result: three items."
    assert answer_text(streamed, "CoS reviewed the result: three items.") == "CoS reviewed the result: three items."
    assert answer_text(streamed, "Something the page never saw.") == streamed
    assert answer_text(streamed, None) == streamed
    assert answer_text("Just the answer.", "Just the answer.") == "Just the answer."


def test_the_reply_waits_for_the_report_only_on_a_host_that_records_run_ends(monkeypatch):
    from domains.cos.backends import openclaw_backend as ob
    reports = iter([(None, False, True), (None, False, True), ("Final.", False, True)])

    class Binder:
        def run_report(self, run_id):
            return next(reports)
    backend = ob.OpenClawBackend.__new__(ob.OpenClawBackend)
    backend._binder = Binder()
    monkeypatch.setattr(ob.time, "sleep", lambda s: None)
    assert backend._run_answer(RUN.format(1)) == "Final."

    class NoReceipts:
        calls = 0
        def run_report(self, run_id):
            NoReceipts.calls += 1
            return (None, False, False)
    backend._binder = NoReceipts()
    assert backend._run_answer(RUN.format(1)) is None and NoReceipts.calls == 1      # no waiting where nothing reports

    class Ended:
        def run_report(self, run_id):
            return (None, True, True)
    backend._binder = Ended()
    assert backend._run_answer(RUN.format(1)) is None                                 # the run ended with no answer report

    later = iter([(None, False, False), ("Late.", False, True)])                      # the first report ever on this host
    backend._binder = type("First", (), {"run_report": lambda self, run: next(later)})()
    assert backend._run_answer(RUN.format(1), must=True) == "Late."


def test_a_host_without_end_receipts_still_waits_once_answers_are_reported(rig):
    """Production records no end receipts (issue 1066)."""
    client, bindings, _ = rig
    live(bindings)
    assert bindings.run_report(RUN.format(2)) == (None, False, False)
    client.post("/internal/cos/v1/answer", json={"text": "The answer."}, headers=sealed())
    assert bindings.run_report(RUN.format(1)) == ("The answer.", False, True)
    assert bindings.run_report(RUN.format(2)) == (None, False, True)


# OpenClaw 2026.12.16 can end a whole answer with its own append-only error (a reply ending in a file:// link line). The
# twin of the relay's rule for MC (tests/test_mc_relay_v2_routes.py).
APPEND_ONLY = {"error": {"type": "api_error", "message": "Assistant output cannot be represented as an append-only response stream."}}
FILE_REPLY = "Here it is.\n\n[note.md](file:///home/node/note.md)"


def _turn(tmp_path, report, error=APPEND_ONLY, text=FILE_REPLY):
    from domains.cos.binding import BindingStore
    from tests.cos.test_cos_bound_adapter import OWNER, Stream, backend, chunks, ctx
    store = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
    store.start_epoch("e1")
    store.register_instance("a" * 32)
    b = backend(store, Stream(chunks(text)[:-1] + [error]))
    b._binder.run_report = lambda run: (report, True, True)
    c = ctx(OWNER)
    return b.call_backend("hi", c, {}), c


def test_a_whole_recorded_answer_survives_openclaws_append_only_error(tmp_path):
    reply, c = _turn(tmp_path, FILE_REPLY, text="I'll write it.|" + FILE_REPLY)
    assert reply == FILE_REPLY and c["completion_evidence"]["state"] == "complete"


def test_the_recorded_answer_is_kept_when_the_stream_showed_something_else(tmp_path, caplog):
    """Issue 1066: on 31 December a reply of 65 seconds was lost."""
    reply, c = _turn(tmp_path, " The finished answer.\n", text="I'll look.|The finished ans")
    assert reply == "The finished answer." and c["completion_evidence"]["state"] == "complete"
    assert "not the same as streamed" in caplog.text and "finished ans" not in caplog.text


def test_an_unproven_answer_or_another_error_still_fails_and_the_log_says_why(tmp_path, caplog):
    import pytest
    from domains.cos.backends.openclaw_backend import AgentRuntimeError
    for n, (report, error) in enumerate(((None, APPEND_ONLY), ("  ", APPEND_ONLY),
                                         (FILE_REPLY, {"error": {"type": "api_error", "message": "internal error " + "k" * 40}}))):
        with pytest.raises(AgentRuntimeError) as failed:
            _turn(tmp_path / str(n), report, error)
        assert ("Your message is kept in this chat" in str(failed.value)) is (error is APPEND_ONLY)
    assert "append-only response stream" in caplog.text and "internal error [masked]" in caplog.text
    assert "note.md" not in caplog.text                       # never the reply's words
