"""Held lines: what the owner sends while a reply is running, answered together when it ends.

Serves the in-flight notes build spec (specs/in-flight-notes.md, sections 3, 4 and 6),
which implements SPEC_CONFER_INFLIGHT_NOTES v0.6. Each test names the guarantee it holds. The CoS app is loaded as in
test_history_wiring.py: scheduler stubbed, network refused, a fake backend that records each turn. Content is synthetic.
"""
from __future__ import annotations

import sys

import pytest

from core import running_reply
from domains.cos import held_lines
from domains.cos.history import History, HistoryRefused, turn_id_for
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


# ---- the record ---------------------------------------------------------------------------------------------------

def test_one_turn_keeps_every_line_and_takes_them_out_of_the_queue(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (1, "first"), (2, "second"), (3, "third"))
    lines = [_line(1, "first"), _line(2, "second"), _line(3, "third")]
    turn, replayed = hist.begin(_send(cid, 1, "first\n\nsecond\n\nthird"), lines=lines, owner=WHO)
    assert not replayed and turn["user_text"] == "first\n\nsecond\n\nthird"
    assert [(l["request_id"], l["text"]) for l in turn["lines"]] == [(RID.format(n), t) for n, t in
                                                                      ((1, "first"), (2, "second"), (3, "third"))]
    # The lead leaves through the send path (queue_remove), as every single send does; the others left with the turn.
    assert [i["request_id"] for i in hist.queue(WHO)] == [RID.format(1)]
    hist.answer(cid, turn["turn_id"], "One reply for all three.")
    page = hist.turns(cid)["items"]
    assert len(page) == 1 and len(page[0]["lines"]) == 3 and page[0]["status"] == "answered"


def test_a_repeat_of_the_batch_is_the_same_turn(hist):
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (2, "second"))
    lines = [_line(1, "first"), _line(2, "second")]
    first, _ = hist.begin(_send(cid, 1, "first\n\nsecond"), lines=lines, owner=WHO)
    again, replayed = hist.begin(_send(cid, 1, "first\n\nsecond"), lines=lines, owner=WHO)
    assert replayed and again == first and len(hist.turns(cid)["items"]) == 1


def test_a_line_answered_in_a_batch_is_never_answered_again(hist):
    """A stale page, or a crash before the queue was cleaned, sends the second line on its own: it is the batch's turn."""
    cid = hist.ensure_default()["conversation_id"]
    _hold(hist, cid, (2, "second"))
    batch, _ = hist.begin(_send(cid, 1, "first\n\nsecond"), lines=[_line(1, "first"), _line(2, "second")], owner=WHO)
    turn, replayed = hist.begin(_send(cid, 2, "second"))
    assert replayed and turn["turn_id"] == batch["turn_id"] and len(hist.turns(cid)["items"]) == 1
    with pytest.raises(HistoryRefused) as e:
        hist.begin(_send(cid, 2, "different words"))
    assert e.value.code == "turn_id_reused"
    with pytest.raises(HistoryRefused) as e:
        hist.queue_add(WHO, conversation_id=cid, request_id=RID.format(2), text="second")
    assert e.value.code == "already_sent"


@pytest.mark.parametrize("change,code", [("missing", "queue_item_missing"), ("text", "queue_item_missing"),
                                         ("other_chat", "queue_item_missing"), ("answered", "already_sent")])
def test_a_batch_is_refused_whole_when_a_line_is_not_waiting_as_given(hist, change, code):
    cid = hist.ensure_default()["conversation_id"]
    other = hist.create("Other")["conversation_id"]
    _hold(hist, cid, (2, "second"))
    _hold(hist, other, (3, "third"))
    lines = [_line(1, "first"), _line(2, "second")]
    if change == "missing":
        hist.queue_remove(WHO, RID.format(2))
    elif change == "text":
        lines[1] = _line(2, "not what he wrote")
    elif change == "other_chat":
        lines[1] = _line(3, "third")                       # acceptance 6: a line in chat B is left alone
    else:
        hist.begin(_send(cid, 2, "second"))
    before = len(hist.turns(cid)["items"])
    with pytest.raises(HistoryRefused) as e:
        hist.begin(_send(cid, 1, "first\n\n" + lines[1]["text"]), lines=lines, owner=WHO)
    assert e.value.code == code
    assert len(hist.turns(cid)["items"]) == before         # nothing written
    assert [i["text"] for i in hist.queue(WHO, other)] == ["third"]


# ---- which lines may go together ----------------------------------------------------------------------------------

def _together(*texts):
    return {"request_id": RID.format(0),
            "together": [{"request_id": RID.format(n + 1), "text": t, "attachments": []} for n, t in enumerate(texts)]}


def test_only_a_prefix_of_plain_lines_goes_together():
    plain = lambda text: not text.startswith("/")
    took = held_lines.followers(_together("a", "b", "/new", "c"), "lead", plain, None, None)
    assert [l["text"] for l in took] == ["a", "b"]         # the command and everything after it wait and go alone
    assert held_lines.followers(_together("/new", "a"), "lead", plain, None, None) == []
    assert held_lines.followers({"request_id": RID.format(0)}, "lead", plain, None, None) == []


def test_a_batch_stays_inside_the_turn_contract():
    long = "x" * 9_000
    took = held_lines.followers(_together(long, long, long), "lead", lambda t: True, None, None)
    assert len(took) == 2                                   # the third would pass 20,000 characters: it goes after
    body = _together("a", "b", "c", "d", "e", "f")
    assert len(held_lines.followers(body, "lead", lambda t: True, None, None)) == held_lines.MAX_LINES - 1
    repeat = _together("a", "a")
    repeat["together"][1]["request_id"] = repeat["together"][0]["request_id"]
    assert len(held_lines.followers(repeat, "lead", lambda t: True, None, None)) == 1


def test_a_line_with_a_file_that_cannot_be_read_ends_the_batch():
    def refuse(*_):
        raise ValueError("gone")
    body = _together("a", "b")
    body["together"][1]["attachments"] = ["file-1"]
    took = held_lines.followers(body, "lead", lambda t: True, refuse, refuse)
    assert [l["text"] for l in took] == ["a"]


# ---- through the page's routes --------------------------------------------------------------------------------------

@pytest.fixture
def cos(monkeypatch, tmp_path):
    monkeypatch.setenv(held_lines.SWITCH, "1")
    yield _load(monkeypatch, tmp_path, history_on=True)
    sys.modules.pop("domains.cos.chief_of_staff", None)


def _queue(client, cid, n, text):
    r = client.post("/ui/queue", json={"conversation_id": cid, "request_id": RID.format(n), "text": text}, headers=OWNER)
    assert r.status_code == 200, r.get_json()
    return r.get_json()["items"]


def _drain(client, cid, lead, *rest):
    """What the page sends when the reply ends: the first held line, offering the ones after it."""
    return client.post("/ui/send", json={
        "text": lead[1], "conversation_id": cid, "request_id": RID.format(lead[0]),
        "together": [{"request_id": RID.format(n), "text": t, "attachments": []} for n, t in rest]}, headers=OWNER)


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
    assert client.get(f"/ui/queue?conversation_id={cid}", headers=OWNER).get_json()["items"] == []
    turns = cos._history.turns(cid)["items"]
    assert len(turns) == 1 and [l["text"] for l in turns[0]["lines"]] == ["What about cost?", "And timing?", "Who decides?"]
    assert turns[0]["reply_text"] == body["reply"]
    # The page retries the same send, and a stale page sends the second line alone: no second model call, no new turn.
    assert _drain(client, cid, (1, "What about cost?"), (2, "And timing?"), (3, "Who decides?")).get_json()["history"]["replayed"]
    alone = client.post("/ui/send", json={"text": "And timing?", "conversation_id": cid, "request_id": RID.format(2)},
                        headers=OWNER).get_json()
    assert alone["history"]["replayed"] and len(cos._test_sent) == 1
    assert len(cos._history.turns(cid)["items"]) == 1


def test_a_refused_batch_sends_nothing_and_keeps_every_line_waiting(cos):
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "one")
    _queue(client, cid, 2, "two")
    r = _drain(client, cid, (1, "one"), (2, "two"), (3, "never held"))
    assert r.status_code == 400 and r.get_json()["history"] == {"refused": "queue_item_missing"}
    assert cos._test_sent == [] and cos._history.turns(cid)["items"] == []
    assert [i["text"] for i in cos._history.queue("1", cid)] == ["one", "two"]
    assert _drain(client, cid, (1, "one"), (2, "two")).get_json()["history"]["lines"] == [RID.format(1), RID.format(2)]
    assert cos._history.queue("1", cid) == []


def test_a_note_among_held_lines_is_saved_as_a_note_and_not_talked_about(cos):
    """A line the platform acts on goes alone, so the same code acts on it as when he sends it by itself."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "First thought."), (2, "/new"), (3, "Last thought."))][-1]
    assert [i["plain"] for i in items] == [True, False, True]
    body = _drain(client, cid, (1, "First thought."), (2, "/new"), (3, "Last thought.")).get_json()
    assert "lines" not in body["history"]                   # the command ended the batch before it began
    assert len(cos._test_sent) == 1 and "/new" not in cos._test_sent[0][0]
    left = client.get(f"/ui/queue?conversation_id={cid}", headers=OWNER).get_json()["items"]
    assert [i["text"] for i in left] == ["/new", "Last thought."]


def test_with_the_switch_off_each_held_line_is_answered_by_itself(cos, monkeypatch):
    """Acceptance 12: the page may still offer the lines together; the server takes one, and the rest stay held."""
    monkeypatch.delenv(held_lines.SWITCH)
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    _queue(client, cid, 1, "What about cost?")
    _queue(client, cid, 2, "And timing?")
    body = _drain(client, cid, (1, "What about cost?"), (2, "And timing?")).get_json()
    assert "lines" not in body["history"] and len(cos._test_sent) == 1
    assert "And timing?" not in cos._test_sent[0][0]
    assert [i["text"] for i in cos._history.queue("1", cid)] == ["And timing?"]
    assert "lines" not in cos._history.turns(cid)["items"][0]
    body = _drain(client, cid, (2, "And timing?")).get_json()
    assert len(cos._test_sent) == 2 and cos._history.queue("1", cid) == []
    assert len(cos._history.turns(cid)["items"]) == 2


@pytest.mark.parametrize("text", ["yes", "approved", "send it", "no", "drop it", "approve both", "yes, A-12ab"])
def test_a_line_that_reads_as_an_answer_is_never_joined(cos, text):
    """v0.7 section 4, item 2: an approval is never held with conversation. Typed with nothing waiting, it goes alone."""
    client = cos.app.test_client()
    cid = cos._history.ensure_default()["conversation_id"]
    items = [_queue(client, cid, n, t) for n, t in ((1, "First thought."), (2, text), (3, "Last thought."))][-1]
    assert [i["plain"] for i in items] == [True, False, True]
    body = _drain(client, cid, (1, "First thought."), (2, text), (3, "Last thought.")).get_json()
    assert "lines" not in body["history"] and len(cos._test_sent) == 1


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


# ---- the optional ability ------------------------------------------------------------------------------------------

def test_a_line_is_held_unless_an_adapter_takes_it_and_the_lead_records_it():
    class Cannot:
        pass

    class Can:
        def __init__(self, answer):
            self.answer, self.asked = answer, []

        def add_line_to_running_reply(self, *, conversation, request_id, text):
            self.asked.append((conversation, request_id, text))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
    line = dict(conversation="c", request_id="r", text="one more thing")
    recorded = []
    assert running_reply.offer(Cannot(), **line, record=lambda: recorded.append(1)) == running_reply.HELD
    able = Can(True)
    assert running_reply.offer(able, **line) == running_reply.HELD and able.asked == []      # no record step: not asked
    assert running_reply.offer(able, **line, record=lambda: recorded.append(1)) == running_reply.TAKEN
    assert able.asked == [("c", "r", "one more thing")] and recorded == [1]
    for answer in (False, None, "yes", RuntimeError("down")):
        assert running_reply.offer(Can(answer), **line, record=lambda: recorded.append(1)) == running_reply.HELD
    assert recorded == [1]

    def failing():
        raise OSError("disk")
    assert running_reply.offer(Can(True), **line, record=failing) == running_reply.HELD        # kept waiting, never lost


def test_no_adapter_takes_a_line_yet_and_none_above_them_names_a_runtime():
    """Acceptance 8: the ability is MiniMoi's own, and this work added no binding."""
    from domains.cos.backends.grok_backend import GrokBackend
    from domains.cos.backends.openclaw_backend import OpenClawBackend
    from minimoi_portal.guild_ui.mc import backend as mc_backend
    for adapter in (GrokBackend, OpenClawBackend, *[v for v in vars(mc_backend).values() if isinstance(v, type)]):
        assert not hasattr(adapter, running_reply.ABILITY), adapter
    for module in (running_reply, held_lines):
        assert "openclaw" not in open(module.__file__, encoding="utf-8").read().lower()
