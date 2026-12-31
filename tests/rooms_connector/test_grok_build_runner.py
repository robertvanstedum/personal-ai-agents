"""Grok Build meeting runner: fake program only. No paid turn, no editor launcher."""
from pathlib import Path
import sys
import time

from services.rooms_connector.grok_build_runner import GrokBuildRunner, runtime_refusal

FAKE = Path(__file__).with_name("fake_grok_build.py")
MESSAGES = [{"role": "system", "content": "etiquette"}, {"role": "user", "content": "[transcript]"},
            {"role": "user", "content": "trigger"}]
PROOF = {"id": "proof-turn", "room": "r", "response_key": "k", "brief": {"kind": "proof"}}


def cli(tmp_path, mode="ok"):
    path = tmp_path / f"grok-build-meeting-{mode}"
    path.write_text("#!/bin/sh\nFAKE_GROK_BUILD_MODE=%s\nexport FAKE_GROK_BUILD_MODE\nexec %s %s \"$@\"\n"
                    % (mode, sys.executable, FAKE))
    path.chmod(0o755)
    return str(path)


def runner(tmp_path, mode="ok", max_turn_s=8):
    home = tmp_path / "home"
    (home / ".grok").mkdir(parents=True)
    (home / ".grok" / "auth.json").write_text("{}")
    return GrokBuildRunner(cli=cli(tmp_path, mode), home=str(home), state_dir=str(tmp_path / "state"),
                           turns_root=str(tmp_path / "turns"), max_turn_s=max_turn_s)


def test_editor_launcher_and_work_thread_cli_are_refused():
    assert runtime_refusal("/usr/local/bin/grok-build") == "editor_launcher"
    assert runtime_refusal(str(Path.home() / ".grok" / "bin" / "grok")) == "work_thread_cli"
    assert runtime_refusal("/tmp/grok_responder.py") == "work_thread_responder"
    r = GrokBuildRunner(cli="/usr/local/bin/grok-build")
    ok, reason = r.check(allow_unproven=True)
    assert not ok and reason == "editor_launcher"


def test_talk_only_answer_from_fake_program(tmp_path):
    out = runner(tmp_path).stream(MESSAGES, "u", "a" * 32, turn=PROOF)
    assert out["outcome"] == "done" and "Grok Build" in out["text"]


def test_tool_use_fails_closed(tmp_path):
    out = runner(tmp_path, "tools").stream(MESSAGES, "u", "b" * 32, turn=PROOF)
    assert out["outcome"] == "error" and out["reason"] == "runner_boundary" and out["text"] == ""


def test_timeout_stops_the_turn(tmp_path):
    started = time.time()
    out = runner(tmp_path, "slow", max_turn_s=1).stream(MESSAGES, "u", "c" * 32, turn=PROOF)
    assert out["outcome"] == "error" and out["detail"] == "timeout"
    assert time.time() - started < 8


def test_a_peer_question_uses_the_talk_only_runner(tmp_path):
    from services.rooms_connector.grok_build_runner import GrokBuildDiscussion
    from services.rooms_worker.worker import Worker

    seat = runner(tmp_path)
    fp = seat.fingerprint()
    seat.state_dir.mkdir(parents=True, exist_ok=True)
    (seat.state_dir / "proof-grok-build.json").write_text(
        __import__("json").dumps({**fp, "proof_turn": "proof-turn", "at": "2026-12-31T00:00:00Z"}))
    discussion = GrokBuildDiscussion(seat)
    turn = {"addressee": "grok-build", "brief": {"title": "t", "purpose": "p", "participants": [{"label": "MC"}]},
            "transcript": [{"speaker": "MC", "kind": "message", "text": "Can you hear me?"}],
            "discussion_reply": {"actor": "mc", "question_event": "q1",
                                 "body": "Please confirm in one sentence that you can hear me."}}
    out = discussion.stream([], "u", "e" * 32, turn=turn, admit=lambda: (True, None))
    assert out["outcome"] == "done" and "Grok Build" in out["text"]

    class Forbidden:
        def stream(self, *args, **kwargs):
            raise AssertionError("peer question reached the owner-turn runner without the discussion transport")

    failures = []
    bare = Worker(None, None, Forbidden(), None, teammate="grok-build")
    bare.fail = lambda *args: failures.append(args)
    assert bare.infer({"discussion_reply": {"body": "Do something"}, "claim_id": "claim"}) is None
    assert failures[-1][-1] == "discussion_not_configured"


def test_cancel_is_a_stop_not_an_answer(tmp_path):
    r = runner(tmp_path, "slow", max_turn_s=8)
    import threading
    box = {}

    def go():
        box["out"] = r.stream(MESSAGES, "u", "d" * 32, turn=PROOF)

    t = threading.Thread(target=go)
    t.start()
    time.sleep(0.3)
    r.stop("d" * 32)
    t.join(8)
    assert box["out"]["outcome"] == "stopped" and box["out"]["text"] == ""
