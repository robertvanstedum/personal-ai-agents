"""Held lines: what the owner sends while a reply is running, answered together when it ends.

Serves the in-flight notes build spec (specs/in-flight-notes.md, sections 3, 4 and 6),
which implements SPEC_CONFER_INFLIGHT_NOTES v0.8. Each test names the guarantee it holds. The CoS app is loaded as in
test_history_wiring.py: scheduler stubbed, network refused, a fake backend that records each turn. Content is synthetic.
"""
from __future__ import annotations

import sys
import threading

import pytest

from core import running_reply
from domains.cos import held_lines
from domains.cos.history import History, HistoryRefused, line_ids, turn_id_for
from tests.cos.test_history import Clock
from tests.cos.test_history_wiring import OWNER, _load

RID = "11111111-1111-4111-8111-11111111111{}"
WHO = "7"


@pytest.fixture
def hist(tmp_path):
    folder = tmp_path / "conversations"
    folder.mkdir()
    return History(folder, "dev", clock=Clock())


def _send(cid, n, text):
    return {"schema": "minimoi.cos.send/1", "conversation_id": cid, "turn_id": turn_id_for(RID.format(n)),
            "text": text, "channel": "web"}


def _line(n, text):
    return {"request_id": RID.format(n), "text": text, "words": text, "file_ids": [], "names": []}


def _hold(hist, cid, *numbered):
    for n, text in numbered:
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(n), text=text, plain=True)


# ---- the record (v0.8 section 4, item 5) ---------------------------------------------------------------------------

def _begin(hist, cid, *numbered, **extra):
    lines = [_line(n, t) for n, t in numbered]
    return hist.begin(_send(cid, numbered[0][0], "\n\n".join(t for _, t in numbered)), lines=lines, owner=WHO,
                      from_queue=True, **extra)


def test_one_turn_keeps_every_line_with_its_id_and_all_of_them_leave_the_queue_together(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    turn, replayed = _begin(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    assert not replayed and turn["user_text"] == "first\n\nsecond\n\nthird"
    assert [(l["request_id"], l["text"]) for l in turn["lines"]] == [(RID.format(n), t) for n, t in
                                                                      ((1, "first"), (2, "second"), (3, "third"))]
    assert line_ids(turn) == [RID.format(1), RID.format(2), RID.format(3)]
    assert hist.queue(WHO) == []                             # the first line leaves with the others, in one write
    hist.answer(cid, turn["turn_id"], "One reply for all three.")
    page = hist.turns(cid)["items"]
    assert len(page) == 1 and len(page[0]["lines"]) == 3 and page[0]["status"] == "answered"


def test_a_single_line_is_listed_on_its_turn_too(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "only"))
    turn, _ = _begin(hist, cid, (1, "only"))
    assert line_ids(turn) == [RID.format(1)] and hist.queue(WHO) == []
    plain, _ = hist.begin(_send(cid, 2, "typed with nothing running"))      # a turn saved without lines
    assert line_ids(plain) == [RID.format(2)]


def test_a_repeat_of_the_batch_is_the_same_turn(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    first, _ = _begin(hist, cid, (1, "first"), (2, "second"))
    again, replayed = _begin(hist, cid, (1, "first"), (2, "second"))
    assert replayed and again == first and len(hist.turns(cid)["items"]) == 1


def test_a_line_answered_in_a_batch_is_never_answered_again(hist):
    """A stale page, or a crash before the queue was cleaned, sends a line of the batch on its own: it is that turn."""
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    batch, _ = _begin(hist, cid, (1, "first"), (2, "second"))
    for n, text in ((1, "first"), (2, "second")):
        turn, replayed = hist.begin(_send(cid, n, text), lines=[_line(n, text)], owner=WHO, from_queue=True)
        assert replayed and turn["turn_id"] == batch["turn_id"]
    assert len(hist.turns(cid)["items"]) == 1
    with pytest.raises(HistoryRefused) as e:
        hist.begin(_send(cid, 2, "different words"), lines=[_line(2, "different words")], owner=WHO, from_queue=True)
    assert e.value.code == "turn_id_reused"
    with pytest.raises(HistoryRefused) as e:
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(2), text="second")
    assert e.value.code == "already_sent"


# ---- the store decides which lines go, and in what order (v0.8 section 4, item 2; acceptance 15) --------------------

def test_a_withdrawn_first_line_cannot_be_sent_by_a_stale_page(hist, tmp_path):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    hist.queue_remove(WHO, RID.format(1))                     # taken back on another device
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, (1, "first"), (2, "second"))
    assert e.value.code == "withdrawn"
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, (1, "first"))
    assert e.value.code == "withdrawn"
    # Withdrawn stays withdrawn: no page can hold it again or send it as a fresh message under the same id.
    with pytest.raises(HistoryRefused) as e:
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(1), text="first", plain=True)
    assert e.value.code == "withdrawn"
    with pytest.raises(HistoryRefused) as e:
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(1), text="first", first=True)
    assert e.value.code == "withdrawn"
    with pytest.raises(HistoryRefused) as e:
        hist.begin(_send(cid, 1, "first"), lines=[_line(1, "first")], owner=WHO)
    assert e.value.code == "withdrawn"
    assert hist.turns(cid)["items"] == [] and [i["text"] for i in hist.queue(WHO)] == ["second"]
    with pytest.raises(HistoryRefused) as e:                                                  # and after a restart
        History(tmp_path / "conversations", "dev", clock=Clock()).queue_add(
            WHO, conversation_id=cid, request_id=RID.format(1), text="first", plain=True)
    assert e.value.code == "withdrawn"


@pytest.mark.parametrize("offer,code", [
    ([(2, "second"), (1, "first")], "not_next"),              # the page's order is not the queue's
    ([(1, "first"), (3, "third")], "not_next"),               # skipping the line between
    ([(2, "second")], "not_next"),                            # not the first held line
    ([(1, "first"), (2, "not what he wrote")], "request_mismatch"),
    ([(1, "first"), (4, "in the other chat")], "queue_item_missing"),
])
def test_a_send_that_is_not_the_front_of_the_queue_as_it_stands_is_refused_whole(hist, offer, code):
    cid = hist.ensure_default()["conversation_id"]
    other = hist.create("Other")["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    _hold(hist, other, (4, "in the other chat"))
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, *offer)
    assert e.value.code == code
    assert hist.turns(cid)["items"] == [] and len(hist.queue(WHO)) == 4      # nothing written, nothing taken


def test_a_command_between_held_lines_cannot_be_skipped_or_joined(hist):
    cid = hist.ensure_default()["conversation_id"]
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(1), text="first", plain=True)
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(2), text="/new", plain=False)
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(3), text="third", plain=True)
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, (1, "first"), (3, "third"))
    assert e.value.code == "not_next"
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, (1, "first"), (2, "/new"))
    assert e.value.code == "not_joinable"                    # the ruling made when it was held is final
    assert hist.turns(cid)["items"] == []


def test_two_clients_sending_the_same_held_lines_make_one_turn(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    out, gate = [], threading.Barrier(2)

    def send():
        gate.wait()
        out.append(_begin(hist, cid, (1, "first"), (2, "second")))
    threads = [threading.Thread(target=send) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(replayed for _, replayed in out) == [False, True]
    assert out[0][0]["turn_id"] == out[1][0]["turn_id"] and len(hist.turns(cid)["items"]) == 1
    assert hist.queue(WHO) == []


def test_a_line_in_another_chat_is_left_alone(hist):
    """Acceptance 6."""
    cid = hist.ensure_default()["conversation_id"]
    other = hist.create("Other")["conversation_id"]
    _hold(hist, other, (3, "elsewhere"))
    _hold(hist, cid, (1, "first"), (2, "second"))
    _begin(hist, cid, (1, "first"), (2, "second"))
    assert [i["text"] for i in hist.queue(WHO)] == ["elsewhere"]
    assert hist.held(WHO, other) == {"items": hist.queue(WHO, other), "pause": None}


# ---- interrupted between the writes (v0.8 acceptance 15) ------------------------------------------------------------

def test_a_crash_after_the_turn_is_saved_and_before_the_queue_is_cleared_loses_and_doubles_nothing(hist, monkeypatch):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))

    def crash(*_):
        raise OSError("power cut")
    monkeypatch.setattr(hist, "_drop_held_locked", crash)
    batch, _ = _begin(hist, cid, (1, "first"), (2, "second"))
    monkeypatch.undo()
    assert [i["text"] for i in hist.queue(WHO)] == ["first", "second", "third"]      # both places, for now
    # A reload reads the held lines: the two that are on the turn are not listed, and the queue is repaired.
    assert [i["text"] for i in hist.held(WHO, cid)["items"]] == ["third"]
    assert [i["text"] for i in hist.queue(WHO)] == ["third"]


@pytest.mark.parametrize("replay", [[(1, "first")], [(2, "second")], [(1, "first"), (2, "second")]])
def test_after_that_crash_each_line_alone_or_together_is_the_recorded_turn(hist, monkeypatch, replay):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    monkeypatch.setattr(hist, "_drop_held_locked", lambda *_: (_ for _ in ()).throw(OSError("power cut")))
    batch, _ = _begin(hist, cid, (1, "first"), (2, "second"))
    monkeypatch.undo()
    turn, replayed = _begin(hist, cid, *replay)
    assert replayed and turn["turn_id"] == batch["turn_id"] and len(hist.turns(cid)["items"]) == 1
    assert [i["text"] for i in hist.queue(WHO)] == ["third"]  # the replay cleared what the crash left behind


# ---- failure: stop, hold the rest, say so (v0.8 section 4, item 6; acceptance 10 and 16) -----------------------------

def _fail_first(hist, cid, code, held=((2, "second"), (3, "third"))):
    _hold(hist, cid, (1, "first"), *held)
    turn, _ = _begin(hist, cid, (1, "first"))
    hist.fail(cid, turn["turn_id"], code)
    return turn


@pytest.mark.parametrize("code,reason", [("provider_unavailable", "failed"), ("spend_refused", "failed"),
                                         ("backend_timeout", "unknown"), ("backend_error", "unknown"),
                                         ("history_answer_unavailable", "unknown")])
def test_a_failed_turn_holds_the_lines_behind_it_for_every_page_and_after_a_restart(hist, tmp_path, code, reason):
    cid = hist.ensure_default()["conversation_id"]
    turn = _fail_first(hist, cid, code)
    pause = hist.held(WHO, cid)["pause"]
    assert pause["reason"] == reason and pause["turn_id"] == turn["turn_id"] and pause["lines"] == [RID.format(1)]
    for store in (hist, History(tmp_path / "conversations", "dev", clock=Clock())):     # a second tab; a restart
        with pytest.raises(HistoryRefused) as e:
            store.begin(_send(cid, 2, "second"), lines=[_line(2, "second")], owner=WHO, from_queue=True)
        assert e.value.code == "held_paused"
        with pytest.raises(HistoryRefused) as e:
            store.command_begin(WHO, cid, RID.format(2))
        assert e.value.code == "held_paused"
        view = store.held(WHO, cid)
        assert view["pause"]["reason"] == reason and [i["text"] for i in view["items"]] == ["second", "third"]
    assert len(hist.turns(cid)["items"]) == 1


def test_a_turn_with_no_outcome_yet_holds_the_lines_behind_it_and_a_restart_makes_that_unknown(hist, tmp_path):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    _begin(hist, cid, (1, "first"))                           # pending: running, or its outcome is not known yet
    with pytest.raises(HistoryRefused) as e:
        _begin(hist, cid, (2, "second"))
    assert e.value.code == "held_waiting"
    restarted = History(tmp_path / "conversations", "dev", clock=Clock())
    restarted.recover()                                       # the process that was answering is gone
    assert restarted.held(WHO, cid)["pause"]["reason"] == "unknown"
    with pytest.raises(HistoryRefused) as e:
        restarted.begin(_send(cid, 2, "second"), lines=[_line(2, "second")], owner=WHO, from_queue=True)
    assert e.value.code == "held_paused"


def test_owner_stop_is_his_own_act_and_pauses_nothing(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"))
    turn, _ = _begin(hist, cid, (1, "first"))
    hist.stop(cid, turn["turn_id"], lambda: None)
    assert hist.held(WHO, cid)["pause"] is None
    assert not _begin(hist, cid, (2, "second"))[1]


def test_a_failure_in_one_chat_does_not_hold_another(hist):
    cid = hist.ensure_default()["conversation_id"]
    other = hist.create("Other")["conversation_id"]
    _hold(hist, other, (5, "elsewhere"))
    _fail_first(hist, cid, "backend_error")
    assert hist.held(WHO, other)["pause"] is None
    assert not hist.begin(_send(other, 5, "elsewhere"), lines=[_line(5, "elsewhere")], owner=WHO, from_queue=True)[1]


def test_a_line_held_just_after_the_failure_is_held_too(hist):
    """The page still believed the reply was running when he sent it."""
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"))
    turn, _ = _begin(hist, cid, (1, "first"))
    hist.fail(cid, turn["turn_id"], "backend_error")          # nothing was held behind it at that moment
    _hold(hist, cid, (2, "second"))
    assert hist.held(WHO, cid)["pause"]["turn_id"] == turn["turn_id"]


def test_send_the_rest_lifts_the_pause_and_leaves_the_failed_turn_as_it_is(hist):
    cid = hist.ensure_default()["conversation_id"]
    failed = _fail_first(hist, cid, "backend_error")
    assert hist.resume(WHO, cid, "send_rest")["result"] == "resumed"
    assert hist.held(WHO, cid)["pause"] is None               # and it is not set again for the same failure
    turn, replayed = _begin(hist, cid, (2, "second"), (3, "third"))
    assert not replayed and hist.turn(cid, failed["turn_id"])["status"] == "failed"
    assert hist.resume(WHO, cid, "send_rest") == {"result": "not_paused"}


def test_retry_is_refused_while_the_outcome_is_unknown_and_never_sends_by_itself(hist):
    cid = hist.ensure_default()["conversation_id"]
    _fail_first(hist, cid, "backend_timeout")
    with pytest.raises(HistoryRefused) as e:
        hist.resume(WHO, cid, "retry")
    assert e.value.code == "unknown_outcome"
    assert hist.held(WHO, cid)["pause"]["reason"] == "unknown" and len(hist.turns(cid)["items"]) == 1


def test_retry_of_a_confirmed_failure_holds_its_lines_again_first_under_new_ids(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    failed, _ = _begin(hist, cid, (1, "first"), (2, "second"))
    hist.fail(cid, failed["turn_id"], "provider_unavailable")
    items = hist.resume(WHO, cid, "retry")["items"]
    assert [i["text"] for i in items] == ["first", "second", "third"]
    assert [i.get("retry_of") for i in items] == [RID.format(1), RID.format(2), None]
    assert {i["request_id"] for i in items[:2]}.isdisjoint({RID.format(1), RID.format(2)})
    assert hist.held(WHO, cid)["pause"] is None
    # Each permanent id still resolves to one place only: the failed turn keeps the old ids, the queue the new.
    assert line_ids(hist.turn(cid, failed["turn_id"])) == [RID.format(1), RID.format(2)]


def test_a_held_line_that_could_not_be_carried_out_pauses_until_he_retries_or_drops_it(hist):
    cid = hist.ensure_default()["conversation_id"]
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(1), text="/note buy milk", plain=False)
    _hold(hist, cid, (2, "second"))
    pause = hist.pause_held(WHO, cid, [RID.format(1)], unknown=False)
    assert pause["held"] and pause["lines"] == [RID.format(1)]
    with pytest.raises(HistoryRefused) as e:
        hist.command_begin(WHO, cid, RID.format(1))
    assert e.value.code == "held_paused"
    with pytest.raises(HistoryRefused):
        hist.resume(WHO, cid, "send_rest")                    # the failed line is still first: retry it or drop it
    assert [i["text"] for i in hist.resume(WHO, cid, "drop")["items"]] == ["second"]
    assert hist.held(WHO, cid)["pause"] is None
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(4), text="/note again", plain=False)
    hist.pause_held(WHO, cid, [RID.format(4)], unknown=False)
    hist.queue_remove(WHO, RID.format(4))                     # Take back on the failed line itself
    assert hist.held(WHO, cid)["pause"] is None


# ---- a command sent with Send now is held first (v0.8 section 4, item 3) ---------------------------------------------

def test_a_line_held_first_goes_ahead_of_its_chat_and_behind_an_earlier_first(hist):
    cid = hist.ensure_default()["conversation_id"]
    other = hist.create("Other")["conversation_id"]
    _hold(hist, other, (5, "elsewhere"))
    _hold(hist, cid, (1, "first"), (2, "second"))
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(3), text="/note a", plain=False, first=True)
    hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(4), text="/note b", plain=False, first=True)
    assert [i["text"] for i in hist.queue(WHO, cid)] == ["/note a", "/note b", "first", "second"]
    assert [i["text"] for i in hist.queue_first(WHO, RID.format(2))] == ["/note a", "/note b", "second", "first"]
    assert [i["text"] for i in hist.queue(WHO, other)] == ["elsewhere"]
    assert hist.queue_first(WHO, RID.format(9)) is None


# ---- which lines may go together ----------------------------------------------------------------------------------

def _held(*texts, plain=None):
    return [{"request_id": RID.format(n + 1), "text": t, "attachments": [],
             "plain": (not t.startswith("/")) if plain is None else plain} for n, t in enumerate(texts)]


def _offer(*numbers):
    return [{"request_id": RID.format(n), "text": "whatever the page says", "attachments": []} for n in numbers]


def test_only_the_lines_at_the_front_of_the_queue_that_were_held_as_conversation_go_together():
    took = held_lines.followers(_held("a", "b", "/new", "c"), _offer(1, 2, 3, 4), "lead", None, None)
    assert [l["text"] for l in took] == ["a", "b"]         # the command and everything after it wait and go alone
    assert held_lines.followers(_held("/new", "a"), _offer(1, 2), "lead", None, None) == []
    assert held_lines.followers(_held("a"), None, "lead", None, None) == []


def test_the_pages_offer_can_shorten_the_list_and_never_reorder_reword_or_add_to_it():
    queue = _held("a", "b", "c")
    assert [l["text"] for l in held_lines.followers(queue, _offer(1), "lead", None, None)] == ["a"]
    assert held_lines.followers(queue, _offer(2, 1), "lead", None, None) == []
    assert [l["text"] for l in held_lines.followers(queue, _offer(1, 3), "lead", None, None)] == ["a"]
    assert [l["text"] for l in held_lines.followers(queue, _offer(1, 2, 3, 9), "lead", None, None)] == ["a", "b", "c"]


def test_a_batch_stays_inside_the_turn_contract():
    long = "x" * 9_000
    assert len(held_lines.followers(_held(long, long, long), _offer(1, 2, 3), "lead", None, None)) == 2
    six = _held("a", "b", "c", "d", "e", "f")
    assert len(held_lines.followers(six, _offer(1, 2, 3, 4, 5, 6), "lead", None, None)) == held_lines.MAX_LINES - 1


def test_a_line_with_a_file_that_cannot_be_read_ends_the_batch():
    def refuse(*_):
        raise ValueError("gone")
    queue = _held("a", "b")
    queue[1]["attachments"] = [{"file_id": "file-1", "name": "f.txt"}]
    assert [l["text"] for l in held_lines.followers(queue, _offer(1, 2), "lead", refuse, refuse)] == ["a"]


# ---- through the page's routes --------------------------------------------------------------------------------------

@pytest.fixture
def cos(monkeypatch, tmp_path):
    monkeypatch.setenv(held_lines.SWITCH, "1")
    module = _load(monkeypatch, tmp_path, history_on=True)
    module._test_notes = []
    monkeypatch.setattr(module, "_save_explicit_note",
                        lambda text, op: module._test_notes.append(text) or {"saved": True, "deduplicated": False})
    yield module
    sys.modules.pop("domains.cos.chief_of_staff", None)


def _queue(client, cid, n, text):
    r = client.post("/ui/queue", json={"conversation_id": cid, "request_id": RID.format(n), "text": text}, headers=OWNER)
    assert r.status_code == 200, r.get_json()
    return r.get_json()["items"]


def _drain(client, cid, lead, *rest, **extra):
    """What the page sends when the reply ends: the first held line, offering the ones after it."""
    return client.post("/ui/send", json={
        "text": lead[1], "conversation_id": cid, "request_id": RID.format(lead[0]), "from_queue": True, **extra,
        "together": [{"request_id": RID.format(n), "text": t, "attachments": []} for n, t in rest]}, headers=OWNER)


def _view(client, cid):
    return client.get(f"/ui/queue?conversation_id={cid}", headers=OWNER).get_json()


def test_three_held_lines_get_one_reply_in_order_with_nothing_lost_or_doubled(cos):
    """Acceptance 2 and 4: three lines sent during one reply, answered together; a reload shows each line and the reply."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "What about cost?"), (2, "And timing?"), (3, "Who decides?"))][-1]
    assert [i["plain"] for i in items] == [True, True, True]
    assert cos._test_sent == []                              # holding a line sends nothing
    r = _drain(client, cid, (1, "What about cost?"), (2, "And timing?"), (3, "Who decides?"))
    body = r.get_json()
    assert r.status_code == 200 and body["history"]["lines"] == [RID.format(1), RID.format(2), RID.format(3)]
    assert len(cos._test_sent) == 1
    prompt, context = cos._test_sent[0]
    assert prompt.index("What about cost?") < prompt.index("And timing?") < prompt.index("Who decides?")
    assert "3 separate messages" in context.get("catch_up", "")
    assert _view(client, cid) == {"items": [], "pause": None, "available": True, "max": 5}
    turns = cos._history.turns(cid)["items"]
    assert len(turns) == 1 and [l["text"] for l in turns[0]["lines"]] == ["What about cost?", "And timing?", "Who decides?"]
    assert turns[0]["reply_text"] == body["reply"]
    # The page retries the same send, and a stale page sends the second line alone: no second model call, no new turn.
    assert _drain(client, cid, (1, "What about cost?"), (2, "And timing?"), (3, "Who decides?")).get_json()["history"]["replayed"]
    alone = _drain(client, cid, (2, "And timing?")).get_json()
    assert alone["history"]["replayed"] and len(cos._test_sent) == 1
    assert len(cos._history.turns(cid)["items"]) == 1


def test_two_conversation_lines_that_join_into_the_words_of_a_command_stay_conversation(cos):
    """v0.8 section 4, item 2 and acceptance 14: "Save a note" and "buy milk" each are conversation. Joined they
    read as a note command. The ruling made when each was held is final: one conversation turn with both ids, and
    the platform writes no note, runs no command and approves nothing."""
    from domains.cos.confer_service import parse_explicit_note
    assert parse_explicit_note("Save a note") is None and parse_explicit_note("buy milk") is None
    assert parse_explicit_note("Save a note\n\nbuy milk") is not None           # the trap
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "Save a note"), (2, "buy milk"))][-1]
    assert [i["plain"] for i in items] == [True, True]
    body = _drain(client, cid, (1, "Save a note"), (2, "buy milk")).get_json()
    assert body["history"]["lines"] == [RID.format(1), RID.format(2)] and "operation" not in body
    assert cos._test_notes == []                             # no note was written
    assert len(cos._test_sent) == 1                          # one conversation turn reached the partner
    assert "Save a note" in cos._test_sent[0][0] and "buy milk" in cos._test_sent[0][0]
    turns = cos._history.turns(cid)["items"]
    assert len(turns) == 1 and turns[0]["status"] == "answered" and len(turns[0]["lines"]) == 2
    assert "None of them is an approval" in cos._test_sent[0][1].get("catch_up", "")


def test_the_same_words_sent_as_one_line_are_still_the_note_command(cos):
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = _queue(client, cid, 1, "Save a note\n\nbuy milk")
    assert [i["plain"] for i in items] == [False]
    body = _drain(client, cid, (1, "Save a note\n\nbuy milk")).get_json()
    assert body["operation"]["type"] == "note_save" and cos._test_notes == ["buy milk"]
    assert cos._test_sent == [] and _view(client, cid)["items"] == []


def test_a_send_with_a_line_that_is_not_held_is_refused_and_keeps_every_line(cos):
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "one")
    _queue(client, cid, 2, "two")
    r = _drain(client, cid, (9, "never held"), (1, "one"))
    assert r.status_code == 409 and r.get_json()["history"] == {"refused": "queue_item_missing"}
    assert cos._test_sent == [] and cos._history.turns(cid)["items"] == []
    assert [i["text"] for i in cos._history.queue("1", cid)] == ["one", "two"]
    assert _view(client, cid)["pause"] is None               # a stale page is not a failure: nothing is paused
    # The page offers a line that was never held after real ones: the server takes what the queue has, in order.
    assert _drain(client, cid, (1, "one"), (2, "two"), (3, "never held")).get_json()["history"]["lines"] == [RID.format(1), RID.format(2)]
    assert cos._history.queue("1", cid) == []


def test_a_command_among_held_lines_goes_alone_in_its_place_and_is_carried_out_by_the_platform(cos):
    """Acceptance 9."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "First thought."), (2, "/note buy milk"), (3, "Last thought."))][-1]
    assert [i["plain"] for i in items] == [True, False, True]
    body = _drain(client, cid, (1, "First thought."), (2, "/note buy milk"), (3, "Last thought.")).get_json()
    assert body["history"]["lines"] == [RID.format(1)]       # the command ended the batch before it began
    assert len(cos._test_sent) == 1 and "/note" not in cos._test_sent[0][0]
    assert [i["text"] for i in _view(client, cid)["items"]] == ["/note buy milk", "Last thought."]
    # The page cannot send the last line past the command.
    assert _drain(client, cid, (3, "Last thought.")).get_json()["history"] == {"refused": "not_next"}
    note = _drain(client, cid, (2, "/note buy milk")).get_json()
    assert note["operation"]["type"] == "note_save" and cos._test_notes == ["buy milk"] and len(cos._test_sent) == 1
    assert [i["text"] for i in _view(client, cid)["items"]] == ["Last thought."]


def test_with_the_switch_off_each_held_line_is_answered_by_itself(cos, monkeypatch):
    """Acceptance 12: the page may still offer the lines together; the server takes one, and the rest stay held."""
    monkeypatch.delenv(held_lines.SWITCH)
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "What about cost?")
    _queue(client, cid, 2, "And timing?")
    body = _drain(client, cid, (1, "What about cost?"), (2, "And timing?")).get_json()
    assert body["history"]["lines"] == [RID.format(1)] and len(cos._test_sent) == 1
    assert "And timing?" not in cos._test_sent[0][0] and "separate messages" not in cos._test_sent[0][1].get("catch_up", "")
    assert [i["text"] for i in cos._history.queue("1", cid)] == ["And timing?"]
    body = _drain(client, cid, (2, "And timing?")).get_json()
    assert len(cos._test_sent) == 2 and cos._history.queue("1", cid) == []
    assert len(cos._history.turns(cid)["items"]) == 2


@pytest.mark.parametrize("text", ["yes", "approved", "send it", "no", "drop it", "approve both", "yes, A-12ab"])
def test_a_line_that_reads_as_an_answer_is_never_joined_and_approves_nothing(cos, text):
    """v0.8 section 4, item 2: an unmatched approval phrase grants no rights. It is conversation, and it goes alone."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "First thought."), (2, text), (3, "Last thought."))][-1]
    assert [i["plain"] for i in items] == [True, False, True]
    body = _drain(client, cid, (1, "First thought."), (2, text), (3, "Last thought.")).get_json()
    assert body["history"]["lines"] == [RID.format(1)] and len(cos._test_sent) == 1
    assert cos._line_kind(text) == "conversation"


def test_a_held_line_approves_nothing_and_is_offered_to_the_running_reply(cos, monkeypatch):
    """Acceptance 5, and Spec 770 rule 12 as amended: kept at once, offered, held where the backend cannot take it."""
    offered = []
    monkeypatch.setattr(cos.running_reply, "offer", lambda adapter, **kw: offered.append(kw) or running_reply.HELD)
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "approved")
    assert offered == [{"conversation": cid, "request_id": RID.format(1), "text": "approved"}]
    assert cos._test_sent == []
    assert cos._history.turns(cid)["items"] == []


# ---- failure through the routes (acceptance 10 and 16) ---------------------------------------------------------------

def _raise(cos, monkeypatch, exc):
    def call(self, prompt, context, tool_policy):
        cos._test_sent.append((prompt, context))
        raise exc
    monkeypatch.setattr(cos._TestBackend, "call_backend", call)


def test_a_failure_saved_and_returned_as_http_200_still_holds_the_lines_behind_it(cos, monkeypatch):
    """The runtime's error comes back as the reply of a saved turn. That is a failure, not an answer."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    for n, t in ((1, "one"), (2, "two"), (3, "three")):
        _queue(client, cid, n, t)
    with monkeypatch.context() as broken:
        _raise(cos, broken, cos.openclaw_backend_module.AgentRuntimeError("The runtime could not finish."))
        r = _drain(client, cid, (1, "one"))
    body = r.get_json()
    assert r.status_code == 200 and body["history"]["status"] == "failed" and body["history"]["saved"]
    view = _view(client, cid)
    assert view["pause"]["reason"] == "unknown" and [i["text"] for i in view["items"]] == ["two", "three"]
    # A page that carried on regardless, a reload, another tab: the store refuses each of them.
    for _ in range(2):
        r = _drain(client, cid, (2, "two"), (3, "three"))
        assert r.status_code == 409 and r.get_json()["history"] == {"refused": "held_paused"}
    assert len(cos._test_sent) == 1 and len(cos._history.turns(cid)["items"]) == 1
    # Unknown delivery: no retry by the platform. He sends the rest.
    assert client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "retry"}, headers=OWNER).status_code == 409
    assert client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "send_rest"}, headers=OWNER).status_code == 200
    assert _view(client, cid)["pause"] is None


def test_a_confirmed_failure_can_be_retried_and_the_retry_goes_first(cos, monkeypatch):
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "one")
    _queue(client, cid, 2, "two")
    with monkeypatch.context() as broken:
        _raise(cos, broken, cos.ProviderUnavailableError("No provider is available."))
        assert _drain(client, cid, (1, "one")).status_code == 503
    view = _view(client, cid)
    assert view["pause"]["reason"] == "failed" and [i["text"] for i in view["items"]] == ["two"]
    out = client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "retry"}, headers=OWNER).get_json()
    assert [i["text"] for i in out["items"]] == ["one", "two"] and out["items"][0]["retry_of"] == RID.format(1)
    again = out["items"][0]["request_id"]
    r = client.post("/ui/send", json={"text": "one", "conversation_id": cid, "request_id": again, "from_queue": True},
                    headers=OWNER)
    assert r.status_code == 200 and r.get_json()["history"]["status"] == "answered"
    assert [t["status"] for t in cos._history.turns(cid)["items"]] == ["failed", "answered"]


def test_a_held_command_the_platform_fails_on_stays_held_and_pauses(cos, monkeypatch):
    """A failed middle command: the note could not be saved. It is not dropped, and nothing after it goes."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "/note buy milk")
    _queue(client, cid, 2, "after it")
    with monkeypatch.context() as broken:
        broken.setattr(cos, "_save_explicit_note", lambda text, op: {"saved": False})
        r = _drain(client, cid, (1, "/note buy milk"))
    assert r.status_code == 500 and r.get_json()["pause"]["held"] is True
    view = _view(client, cid)
    assert view["pause"]["reason"] == "failed" and [i["text"] for i in view["items"]] == ["/note buy milk", "after it"]
    assert _drain(client, cid, (2, "after it")).get_json()["history"]["refused"] in ("not_next", "held_paused")
    assert cos._test_sent == []
    assert client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "retry"}, headers=OWNER).status_code == 200
    assert _drain(client, cid, (1, "/note buy milk")).get_json()["operation"]["type"] == "note_save"
    assert cos._test_notes == ["buy milk"] and [i["text"] for i in _view(client, cid)["items"]] == ["after it"]


# ---- a held command is carried out at most once (Codex's re-review, blocker 2) -------------------------------------

def test_a_command_is_marked_started_before_it_runs_and_remembered_after(hist, tmp_path):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "/new"), (2, "after"))
    assert hist.command_begin(WHO, cid, RID.format(1)) == "go"
    assert hist.queue(WHO)[0]["started"]                               # on disk before the platform acts
    # A second delivery while the first has not settled (another tab, a retry, a restart): nobody knows. Never again.
    for store in (hist, History(tmp_path / "conversations", "dev", clock=Clock())):
        with pytest.raises(HistoryRefused) as e:
            store.command_begin(WHO, cid, RID.format(1))
        assert e.value.code == "held_unknown"
    pause = hist.held(WHO, cid)["pause"]
    assert pause["reason"] == "unknown" and pause["held"] and pause["lines"] == [RID.format(1)]
    with pytest.raises(HistoryRefused) as e:
        hist.resume(WHO, cid, "retry")
    assert e.value.code == "unknown_outcome"
    assert hist.resume(WHO, cid, "drop")["result"] == "resumed" and [i["text"] for i in hist.queue(WHO)] == ["after"]


def test_a_command_carried_out_is_never_carried_out_again_under_the_same_id(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "/new"))
    assert hist.command_begin(WHO, cid, RID.format(1)) == "go"
    assert hist.command_end(WHO, cid, RID.format(1), "done") is None and hist.queue(WHO) == []
    assert hist.command_begin(WHO, cid, RID.format(1)) == "done"       # a replay: carry out nothing
    with pytest.raises(HistoryRefused) as e:                           # and it cannot be held again
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(1), text="/new")
    assert e.value.code == "already_sent"


def test_a_command_refused_before_anything_was_done_may_be_retried(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "/note x"), (2, "after"))
    hist.command_begin(WHO, cid, RID.format(1))
    assert hist.command_end(WHO, cid, RID.format(1), "failed")["reason"] == "failed"
    assert "started" not in hist.queue(WHO)[0]
    assert hist.resume(WHO, cid, "retry")["result"] == "resumed"
    assert hist.command_begin(WHO, cid, RID.format(1)) == "go"


def _resets(cos, monkeypatch, result=True):
    calls = []

    def reset(conversation_id):
        calls.append(conversation_id)
        if isinstance(result, BaseException):
            raise result
        return result
    monkeypatch.setattr(cos._backend, "reset_conversation", reset, raising=False)
    return calls


def test_a_reset_that_succeeded_is_not_repeated_when_its_cleanup_failed(cos, monkeypatch):
    """Codex's reproduction: /new succeeds, the command cannot be removed from the queue, the page delivers again."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    calls = _resets(cos, monkeypatch)
    _queue(client, cid, 1, "/new")
    _queue(client, cid, 2, "after it")
    with monkeypatch.context() as broken:
        broken.setattr(cos._history, "command_end", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        assert _drain(client, cid, (1, "/new")).status_code == 200
    assert len(calls) == 1
    for _ in range(2):                                                   # the next delivery, and another tab
        r = _drain(client, cid, (1, "/new"))
        assert r.status_code == 409 and r.get_json()["history"] == {"refused": "held_unknown"}
    assert len(calls) == 1                                               # the reset ran once
    view = _view(client, cid)
    assert view["pause"]["reason"] == "unknown" and view["pause"]["held"] is True
    assert _drain(client, cid, (2, "after it")).status_code == 409 and cos._test_sent == []
    retry = client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "retry"}, headers=OWNER)
    assert retry.status_code == 409 and retry.get_json()["error"] == "unknown_outcome"
    assert client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "drop"}, headers=OWNER).status_code == 200
    assert _drain(client, cid, (2, "after it")).get_json()["history"]["status"] == "answered" and len(calls) == 1


def test_a_command_that_timed_out_is_unknown_and_is_not_offered_for_retry(cos, monkeypatch):
    """Codex's reproduction: a timeout while saving a note says nothing about whether it was saved."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "/note buy milk")
    _queue(client, cid, 2, "after it")
    tried = []

    def slow(text, op):
        tried.append(text)
        raise TimeoutError("the note store did not answer")
    with monkeypatch.context() as broken:
        broken.setattr(cos, "_save_explicit_note", slow)
        r = _drain(client, cid, (1, "/note buy milk"))
    assert r.status_code == 500 and r.get_json()["pause"]["reason"] == "unknown"
    retry = client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "retry"}, headers=OWNER)
    assert retry.status_code == 409 and retry.get_json()["error"] == "unknown_outcome"
    assert _drain(client, cid, (1, "/note buy milk")).get_json()["history"]["refused"] in ("held_paused", "held_unknown")
    assert tried == ["buy milk"] and cos._test_notes == [] and cos._test_sent == []


def test_a_command_already_carried_out_is_not_run_by_a_repeat(cos):
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "/note buy milk")
    assert _drain(client, cid, (1, "/note buy milk")).status_code == 200
    again = _drain(client, cid, (1, "/note buy milk"))
    assert again.status_code == 409 and again.get_json()["history"] == {"refused": "already_sent"}
    assert cos._test_notes == ["buy milk"]


# ---- Send now follows the sort (v0.8 section 4, item 3; acceptance 13) ------------------------------------------------

@pytest.fixture
def dev(cos, monkeypatch):
    """Send now is offered here (as tests/cos/test_send_now.py sets it up)."""
    for k, v in dict(MINIMOI_ENV="staging", MINIMOI_ROLE="standby", MINIMOI_COS_FLOW="1").items():
        monkeypatch.setenv(k, v)
    cos.fences = []
    monkeypatch.setattr(cos, "_stop_history_turn", cos.fences.append)
    return cos


def _running(cos, cid, n=7, text="Write the long specification"):
    """A typed reply that is still being written."""
    turn, _ = cos._history.begin({"schema": "minimoi.cos.send/1", "conversation_id": cid,
                                  "turn_id": turn_id_for(RID.format(n)), "text": text, "channel": "web"})
    return turn


@pytest.mark.parametrize("text", ["/note buy milk", "Save a note: buy milk", "/new"])
def test_send_now_on_a_command_holds_it_first_and_does_not_stop_the_reply(dev, text):
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    running = _running(dev, cid)
    _queue(client, cid, 1, "a thought")
    r = client.post("/ui/send", json={"text": text, "conversation_id": cid, "request_id": RID.format(2), "send_now": True,
                                      "interrupt_turn": running["turn_id"], "background": True}, headers=OWNER)
    body = r.get_json()
    assert r.status_code == 200 and body["command_first"] is True
    assert body["reply"] == "This command will run first when the reply ends."
    assert [(i["text"], bool(i.get("first"))) for i in body["items"]] == [(text, True), ("a thought", False)]
    assert dev.fences == [] and dev._history.turn(cid, running["turn_id"])["status"] == "pending"    # the reply goes on
    assert dev._test_sent == [] and dev._test_notes == [] and len(dev._history.turns(cid)["items"]) == 1
    # It cannot run before the reply ends, and the line behind it cannot pass it.
    assert _drain(client, cid, (2, text)).get_json()["history"] == {"refused": "held_waiting"}
    dev._history.answer(cid, running["turn_id"], "The specification.")
    assert _drain(client, cid, (1, "a thought")).get_json()["history"] == {"refused": "not_next"}


def test_a_command_sent_first_is_carried_out_by_the_platform_and_never_reaches_the_model(dev):
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    running = _running(dev, cid)
    _queue(client, cid, 1, "a thought")
    _queue(client, cid, 2, "/note buy milk")                 # held with ordinary Send, behind the thought
    # Send now on the held line itself: the page sends the same request, marked as coming from the queue.
    r = client.post("/ui/send", json={"text": "/note buy milk", "conversation_id": cid, "request_id": RID.format(2),
                                      "send_now": True, "from_queue": True, "interrupt_turn": running["turn_id"]}, headers=OWNER)
    assert r.get_json()["command_first"] is True and dev.fences == []
    assert [i["text"] for i in _view(client, cid)["items"]] == ["/note buy milk", "a thought"]
    dev._history.answer(cid, running["turn_id"], "The specification.")
    done = _drain(client, cid, (2, "/note buy milk")).get_json()
    assert done["operation"]["type"] == "note_save" and dev._test_notes == ["buy milk"]
    assert dev._test_sent == []                              # zero model dispatch for the command
    assert len(dev._history.turns(cid)["items"]) == 1        # and no conversation turn was made of it
    assert [i["text"] for i in _view(client, cid)["items"]] == ["a thought"]
    assert _drain(client, cid, (1, "a thought")).get_json()["history"]["status"] == "answered" and len(dev._test_sent) == 1


def test_two_commands_sent_now_run_in_the_order_he_sent_them(dev):
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    _running(dev, cid)
    for n, text in ((1, "/note first"), (2, "/note second")):
        r = client.post("/ui/send", json={"text": text, "conversation_id": cid, "request_id": RID.format(n), "send_now": True},
                        headers=OWNER)
        assert r.get_json()["command_first"] is True
    again = client.post("/ui/send", json={"text": "/note first", "conversation_id": cid, "request_id": RID.format(1),
                                          "send_now": True}, headers=OWNER)                # a second click on the same
    assert [i["text"] for i in again.get_json()["items"]] == ["/note first", "/note second"]


def test_ordinary_send_keeps_a_command_in_its_place(dev):
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    _running(dev, cid)
    items = [_queue(client, cid, n, t) for n, t in ((1, "a thought"), (2, "/note buy milk"))][-1]
    assert [(i["text"], bool(i.get("first"))) for i in items] == [("a thought", False), ("/note buy milk", False)]


@pytest.mark.parametrize("text,kind", [
    ("/file list", "command"), ("save the last reply as plan.md", "command"),
    ("ask MC to ask Codex: check the build", "command"), ("/anything", "command"),
    ("What about cost?", "conversation"), ("delete the old branch", "conversation"), ("yes", "conversation"),
    ("Save a note", "conversation"), ("buy milk", "conversation"),
])
def test_the_one_sort_of_a_line_on_chief_of_staff(cos, text, kind):
    """A line that makes the partner act is conversation: the platform does not guess (v0.8 section 2, statement 3)."""
    assert cos._line_kind(text) == kind


# ---- Codex's re-review: withdrawn stays withdrawn; a pause is not passed by Send now ---------------------------------

@pytest.mark.parametrize("from_queue", [True, False])
def test_a_withdrawn_command_is_not_held_again_by_a_stale_send_now(dev, from_queue):
    """Blocker 1: a held note is taken back; another page, which still shows it, presses Send now on it."""
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    running = _running(dev, cid)
    _queue(client, cid, 1, "/note buy milk")
    assert client.post("/ui/queue/cancel", json={"request_id": RID.format(1)}, headers=OWNER).get_json() == {"removed": True}
    r = client.post("/ui/send", json={"text": "/note buy milk", "conversation_id": cid, "request_id": RID.format(1),
                                      "send_now": True, "interrupt_turn": running["turn_id"],
                                      **({"from_queue": True} if from_queue else {})}, headers=OWNER)
    assert r.status_code == 409 and r.get_json()["history"]["refused"] in ("withdrawn", "queue_item_missing")
    assert _view(client, cid)["items"] == [] and dev.fences == [] and dev._test_notes == []
    again = client.post("/ui/queue", json={"conversation_id": cid, "request_id": RID.format(1), "text": "/note buy milk"},
                        headers=OWNER)
    assert again.status_code == 409 and _view(client, cid)["items"] == []
    # Ordinary delivery from the stale page, after the reply ends: still nothing.
    dev._history.answer(cid, running["turn_id"], "The specification.")
    assert _drain(client, cid, (1, "/note buy milk")).status_code == 409 and dev._test_notes == []


def test_a_withdrawn_conversation_line_is_not_sent_by_a_stale_send_now(dev):
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    running = _running(dev, cid)
    _queue(client, cid, 1, "a correction")
    client.post("/ui/queue/cancel", json={"request_id": RID.format(1)}, headers=OWNER)
    r = client.post("/ui/send", json={"text": "a correction", "conversation_id": cid, "request_id": RID.format(1),
                                      "send_now": True, "interrupt_turn": running["turn_id"]}, headers=OWNER)
    assert r.status_code == 409 and r.get_json()["history"] == {"refused": "withdrawn"}
    assert dev.fences == [] and dev._history.turn(cid, running["turn_id"])["status"] == "pending"   # nothing was stopped
    assert len(dev._history.turns(cid)["items"]) == 1 and dev._test_sent == []


def test_send_now_on_a_held_line_does_not_pass_a_pause(dev):
    """The failure rule holds for Send now too: only the owner's choice on the pause lets a held line go."""
    client = dev.app.test_client()
    cid = dev._history.ensure_default()["conversation_id"]
    failed = _running(dev, cid)
    _queue(client, cid, 1, "the next thought")
    dev._history.fail(cid, failed["turn_id"], "backend_error")
    assert _view(client, cid)["pause"]["reason"] == "unknown"
    r = client.post("/ui/send", json={"text": "the next thought", "conversation_id": cid, "request_id": RID.format(1),
                                      "send_now": True, "from_queue": True}, headers=OWNER)
    assert r.status_code == 409 and r.get_json()["history"] == {"refused": "held_paused"}
    assert dev._test_sent == [] and [i["text"] for i in _view(client, cid)["items"]] == ["the next thought"]
    assert client.post("/ui/queue/resume", json={"conversation_id": cid, "action": "send_rest"}, headers=OWNER).status_code == 200
    assert _drain(client, cid, (1, "the next thought")).get_json()["history"]["status"] == "answered"


# ---- the optional ability (v0.8 section 4, item 4; acceptance 16) -----------------------------------------------------

class _Adapter:
    """A fake runtime adapter. It names no runtime and is never registered with a lead."""

    def __init__(self, add, outcome=running_reply.UNKNOWN):
        self.add, self.outcome, self.asked, self.checked = add, outcome, [], []

    def add_line_to_running_reply(self, *, conversation, turn_id, request_id, text):
        self.asked.append((conversation, turn_id, request_id, text))
        if isinstance(self.add, Exception):
            raise self.add
        return self.add

    def running_reply_outcome(self, *, conversation, turn_id, request_id):
        self.checked.append((conversation, turn_id, request_id))
        return self.outcome


class _Lead:
    """The three steps a lead would pass: block automatic delivery, record on the turn, release the block."""

    def __init__(self, fail=None):
        self.blocked, self.recorded, self.fail = False, False, fail

    def step(self, name):
        def run():
            if self.fail == name:
                raise OSError("local write failed")
            if name == "block":
                self.blocked = True
            elif name == "record":
                self.recorded, self.blocked = True, False
            else:
                self.blocked = False
        return run

    def steps(self):
        return {"block": self.step("block"), "record": self.step("record"), "release": self.step("release")}


LINE = dict(conversation="c", turn_id="t-1", request_id="r", text="one more thing")


def test_the_three_answers_of_an_adapter_are_kept_apart():
    lead = _Lead()
    assert running_reply.offer(_Adapter(running_reply.ACCEPTED), **LINE, **lead.steps()) == running_reply.TAKEN
    assert lead.recorded and not lead.blocked
    lead = _Lead()
    assert running_reply.offer(_Adapter(running_reply.DECLINED), **LINE, **lead.steps()) == running_reply.HELD
    assert not lead.recorded and not lead.blocked            # definitely refused: held for ordinary delivery
    for answer in (running_reply.UNKNOWN, True, False, None, "yes", RuntimeError("the acknowledgement was lost")):
        lead = _Lead()
        assert running_reply.offer(_Adapter(answer), **LINE, **lead.steps()) == running_reply.RECONCILE
        assert lead.blocked and not lead.recorded            # may have been read: not sent again automatically


def test_a_local_write_that_fails_after_the_runtime_accepted_needs_reconciling_and_is_not_resent():
    lead, adapter = _Lead(fail="record"), _Adapter(running_reply.ACCEPTED)
    assert running_reply.offer(adapter, **LINE, **lead.steps()) == running_reply.RECONCILE
    assert lead.blocked and len(adapter.asked) == 1          # asked once; nothing sends it a second time


def test_a_line_is_not_handed_over_unless_its_automatic_delivery_was_stopped_first():
    lead, adapter = _Lead(fail="block"), _Adapter(running_reply.ACCEPTED)
    assert running_reply.offer(adapter, **LINE, **lead.steps()) == running_reply.HELD and adapter.asked == []
    steps = _Lead().steps()
    for missing in ("block", "record", "release"):
        partial = {k: v for k, v in steps.items() if k != missing}
        assert running_reply.offer(adapter, **LINE, **partial) == running_reply.HELD
    assert running_reply.offer(adapter, **{**LINE, "turn_id": None}, **steps) == running_reply.HELD
    assert running_reply.offer(object(), **LINE, **steps) == running_reply.HELD
    assert adapter.asked == []


def test_reconciling_settles_a_line_before_any_other_attempt():
    ask = dict(conversation="c", turn_id="t-1", request_id="r")
    lead = _Lead(); lead.blocked = True
    took = _Adapter(running_reply.UNKNOWN, outcome=running_reply.ACCEPTED)
    assert running_reply.settle(took, **ask, record=lead.step("record"), release=lead.step("release")) == running_reply.TAKEN
    assert lead.recorded and not lead.blocked
    lead = _Lead(); lead.blocked = True
    refused = _Adapter(running_reply.UNKNOWN, outcome=running_reply.DECLINED)
    assert running_reply.settle(refused, **ask, record=lead.step("record"), release=lead.step("release")) == running_reply.HELD
    assert not lead.blocked and not lead.recorded            # confirmed not delivered: another attempt is allowed
    for adapter in (_Adapter(running_reply.UNKNOWN), object()):
        lead = _Lead(); lead.blocked = True
        assert running_reply.settle(adapter, **ask, record=lead.step("record"), release=lead.step("release")) == running_reply.RECONCILE
        assert lead.blocked and not lead.recorded            # still unknown: still blocked
    assert took.asked == refused.asked == []                 # settling never sends the line anywhere


def test_no_adapter_takes_a_line_yet_and_neither_lead_passes_the_steps(cos):
    """Acceptance 8 and 16: the ability is MiniMoi's own, it is dormant, and this work added no binding."""
    from domains.cos.backends.grok_backend import GrokBackend
    from domains.cos.backends.openclaw_backend import OpenClawBackend
    from minimoi_portal.guild_ui.mc import backend as mc_backend
    for adapter in (GrokBackend, OpenClawBackend, *[v for v in vars(mc_backend).values() if isinstance(v, type)]):
        assert not hasattr(adapter, running_reply.ABILITY) and not hasattr(adapter, running_reply.OUTCOME), adapter
    for module in (running_reply, held_lines):
        assert "openclaw" not in open(module.__file__, encoding="utf-8").read().lower()
    # A lead that has the ability on its adapter still gets HELD: it passes no steps, so the adapter is not asked.
    able = _Adapter(running_reply.ACCEPTED)
    cos._backend.add_line_to_running_reply = able.add_line_to_running_reply
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "one more thing")
    assert able.asked == [] and [i["text"] for i in _view(client, cid)["items"]] == ["one more thing"]
