"""The seat reads the ongoing work for its agent; the agent's own program gets no tool, and a LOOKUP line never reaches the meeting."""
import pytest

from services.rooms_connector.informed import GUIDE, LOOKUPS, STUCK, UNKNOWN, Informed, lookup
from services.rooms_worker.clients import Unavailable

TURN = {"id": "t", "addressee": "codex", "claim_id": "c", "room": "r", "brief": {"kind": "meeting"}}
MESSAGES = [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "TRANSCRIPT"}, {"role": "user", "content": "codex, what did you build?"}]


class Runner:
    version, unready_reason = "1.0", None

    def __init__(self, *answers):
        self.answers, self.seen, self.stopped = list(answers), [], []

    def stream(self, messages, user, correlation, *, turn, admit=None):
        self.seen.append([m["content"] for m in messages])
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer if isinstance(answer, dict) else {"outcome": "done", "text": answer, "detail": "done", "usage": {"completion_tokens": 5}}

    def stop(self, correlation):
        self.stopped.append(correlation)


class Records:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def call(self, method, path, body=None, key=None):
        self.asked.append((method, path, {k: v for k, v in body.items() if k not in ("turn_id", "claim_id", "room")}))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (200, {"text": answer})


def run(runner, records, **turn):
    return Informed(runner, records).stream(MESSAGES, "u", "corr", turn={**TURN, **turn}, admit=lambda: (True, None))


def test_an_answer_comes_with_the_view_in_one_go():
    runner, records = Runner("I rebuilt the page."), Records("VIEW")
    assert run(runner, records)["text"] == "I rebuilt the page."
    system, background, question = runner.seen[0]
    assert system == "SYSTEM" + GUIDE and background.startswith("TRANSCRIPT\n\nVIEW\n\n[End of the background. The message to answer, put to you, Codex:]") \
        and question.startswith(MESSAGES[2]["content"] + "\n\n[That message was put to you, Codex.")
    assert records.asked == [("POST", "/meeting-work", {"op": "view"})]


def test_it_searches_opens_and_then_answers():
    runner = Runner('LOOKUP {"find": "cube portal"}', '`LOOKUP: {"open": "o-12", "offset": 8000}`', "The Cube is on staging.")
    records = Records("VIEW", "FOUND o-12", "WHOLE")
    out = run(runner, records)
    assert out["text"] == "The Cube is on staging." and out["usage"] == {"completion_tokens": 15}
    assert [a[2] for a in records.asked[1:]] == [{"op": "find", "words": "cube portal", "offset": 0}, {"op": "open", "number": 12, "offset": 8000}]
    assert "FOUND o-12" in runner.seen[2][1] and "WHOLE" in runner.seen[2][1] and runner.seen[2][0] == "SYSTEM" + GUIDE


def test_a_lookup_is_never_posted_and_the_loop_ends():
    runner, records = Runner('Let me check.\nLOOKUP {"find": "cube"}'), Records("VIEW", *["FOUND"] * 9)
    out = run(runner, records)
    assert out["text"] == STUCK and len(runner.seen) == LOOKUPS + 1 and "Answer now" in runner.seen[-1][1]


@pytest.mark.parametrize("bad", ['LOOKUP {"open": true}', 'LOOKUP {"delete": 1}', "LOOKUP {broken}", 'LOOKUP {"find": " "}'])
def test_a_malformed_lookup_is_explained_not_sent(bad):
    records = Records("VIEW")
    assert run(Runner(bad, "Fine."), records)["text"] == "Fine." and len(records.asked) == 1


@pytest.mark.parametrize("answer, told", [((403, {"error": "not_only_the_team"}), "cannot speak of it"), ((503, {}), UNKNOWN), (Unavailable("x"), UNKNOWN)])
def test_without_the_view_the_turn_goes_on_and_says_why(answer, told):
    runner = Runner("I am here.")
    assert run(runner, Records(answer))["text"] == "I am here."
    assert runner.seen[0][0] == "SYSTEM" and told in runner.seen[0][1]


def test_a_proof_and_a_failed_turn_are_the_runners_own():
    runner, records = Runner("ready"), Records()
    run(runner, records, brief={"kind": "proof"})
    assert runner.seen[0][1] == "TRANSCRIPT" and records.asked == []
    failed = {"outcome": "stopped", "text": 'LOOKUP {"find": "x"}', "usage": None, "detail": "stopped"}
    assert run(Runner(failed), Records("VIEW"))["outcome"] == "stopped"
    seat = Informed(runner, records)
    seat.stop("corr")
    assert runner.stopped == ["corr"] and seat.version == "1.0" and not hasattr(seat, "said")


def test_words_about_a_lookup_are_an_answer():
    assert lookup("I did a LOOKUP yesterday.") is None and lookup("") is None


def test_a_slow_permission_does_not_throw_away_what_was_looked_up():
    late = {"outcome": "not_admitted", "state": "stale", "text": "", "usage": None, "detail": "stale"}
    runner, records = Runner('LOOKUP {"find": "cube"}', late, late, "Found it."), Records("VIEW", "FOUND")
    assert run(runner, records)["text"] == "Found it." and len(records.asked) == 2 and "FOUND" in runner.seen[-1][1]
    always, records = Runner(late), Records("VIEW")
    assert run(always, records)["state"] == "stale" and len(always.seen) == 5                 # then the worker decides
    gone = Runner({**late, "state": "cancel_requested"})
    assert run(gone, Records("VIEW"))["state"] == "cancel_requested" and len(gone.seen) == 1


def test_a_planning_file_is_opened_by_its_path_or_reference():
    path, ref = "initiatives/INIT-1/handoff.md", "wf1-" + "a" * 24
    assert lookup('LOOKUP {"open": "%s", "offset": 8000}' % path) == {"op": "open", "number": path, "offset": 8000}
    assert lookup('LOOKUP {"open": "%s"}' % ref)["number"] == ref
    with pytest.raises(ValueError):
        lookup('LOOKUP {"open": "handoff"}')
