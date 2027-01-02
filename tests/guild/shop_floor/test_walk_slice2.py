"""Slice 2 of spec 770: the same save and approval on the walk. No live provider."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.pending_actions import flow
from core.pending_actions.store import Store
from minimoi_portal.guild_ui.mc import voice_walk
from minimoi_portal.guild_ui.mc.voice_walk import (
    _AFTER_CARD,
    deliver_note,
    hear,
    hold,
    instructions,
    open_call,
    open_session,
    partner_card,
    recent_talk,
    save_call,
)

ROOT = Path(__file__).resolve().parents[3]
TELL = "Tell Claude Code the voice menu still offers Grok while the call is on OpenAI."
COMMAND = "The voice menu still offers Grok while the call is on OpenAI."
SPOKEN = "Saved for your approval: to Claude Code, the voice menu still offers Grok while the call is on OpenAI."
CONV = "c-walkslice2"
WHEN = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)


class Send:
    def __init__(self):
        self.rows = []

    def __call__(self, row):
        self.rows.append(dict(row))
        return "receipt-" + row["id"]


def _notes(**kwargs):
    raise AssertionError("wrote a note")


def _hear(store, session, text, sender, *, hold_id="", now=None):
    return hear(session, text, hold_id=hold_id, principal="robert", notes_add=_notes, store=store,
                conversation=CONV, now=now or WHEN, sender=sender)


def test_case_15_saves_his_transcript_and_a_later_approval_sends_once(tmp_path):
    store, sender = Store(tmp_path / "pending", partner="mc"), Send()
    session = "a" * 32
    open_session(session, "robert")
    hold(session, "Task: tell him the menu is wrong.", "robert")
    saved = _hear(store, session, TELL, sender)
    assert saved["saved"] is True and saved["ended"] is False and saved["speak"] is True
    assert saved["say"] == SPOKEN
    assert saved["action"]["text"] == COMMAND and not saved["action"]["text"].startswith("Task:")
    later = WHEN + timedelta(minutes=5)
    assert _window_closed(session, later)
    approved = flow.take_reply(store, conversation=CONV, text="approved", is_latest=True, owner="owner", sender=sender)
    assert approved["sent"] is True and len(sender.rows) == 1 and sender.rows[0]["text"] == COMMAND
    again = flow.take_reply(store, conversation=CONV, text="approved", is_latest=True, owner="owner", sender=sender)
    assert again.get("sent") is not True and len(sender.rows) == 1
    assert voice_walk._owned(session, "robert") is not None


def test_case_15_approves_while_the_call_stays_open(tmp_path):
    store, sender = Store(tmp_path / "pending", partner="mc"), Send()
    session = "b" * 32
    open_session(session, "robert")
    assert _hear(store, session, TELL, sender)["saved"] is True
    approved = flow.take_reply(store, conversation=CONV, text="approved", is_latest=True, owner="owner", sender=sender)
    note = deliver_note(session, "robert", "receipt")
    assert approved["sent"] is True and len(sender.rows) == 1
    assert note == {"ok": True, "note": "The app says: sent.", "ended": False, "open": True}
    assert voice_walk._owned(session, "robert")["open"] is True


def test_a_ticket_is_not_parked_and_a_dropped_call_leaves_the_action(tmp_path):
    store, sender = Store(tmp_path / "pending", partner="mc"), Send()
    session = "c" * 32
    open_session(session, "robert")
    for line in ("Do this ticket.", "Close issue 755.", "Open a ticket for the dropped calls, title and what we know."):
        out = _hear(store, session, line, sender)
        assert out.get("saved") is not True and out["ended"] is False
        assert store.pending_count(CONV) == 0
    saved = _hear(store, session, "Tell Codex to stop.", sender)
    assert saved["action"]["text"] == "Stop."
    voice_walk._SESSIONS.pop(session, None)
    assert store.pending_count(CONV) == 1
    approved = flow.take_reply(store, conversation=CONV, text="approved", is_latest=True, owner="owner", sender=sender)
    assert approved["sent"] is True and sender.rows[0]["text"] == "Stop."


def test_a_bare_yes_inside_the_window_approves_and_outside_it_does_not(tmp_path):
    store, sender = Store(tmp_path / "pending", partner="mc"), Send()
    session = "d" * 32
    open_session(session, "robert")
    held = hold(session, "Decision: remember the window.", "robert")
    assert _hear(store, session, TELL, sender)["saved"] is True
    yes = _hear(store, session, "yes", sender, hold_id=held["hold"], now=WHEN + timedelta(seconds=10))
    assert yes.get("sent") is True and len(sender.rows) == 1
    late = hear(session, "yes", hold_id=held["hold"], principal="robert",
                notes_add=lambda **kwargs: {"id": "n-late"}, store=store, conversation=CONV,
                now=WHEN + timedelta(seconds=31), sender=sender)
    assert late.get("sent") is not True and len(sender.rows) == 1
    assert late.get("confirmed") is True and late["ended"] is False


def test_a_decision_is_still_a_note_and_a_task_read_back_is_not(tmp_path):
    store, sender = Store(tmp_path / "pending", partner="mc"), Send()
    written = {}

    def add(**kwargs):
        written.update(kwargs)
        return {"id": "n-remember"}

    session = "e" * 32
    open_session(session, "robert")
    held = hold(session, "Decision: ship the call record first.", "robert")
    out = hear(session, "yes", hold_id=held["hold"], principal="robert", notes_add=add, store=store,
               conversation=CONV, now=WHEN, sender=sender)
    assert out["confirmed"] is True and out["ended"] is False and written["what_for"] == "remember"
    task = "f" * 32
    open_session(task, "robert")
    held_task = hold(task, "Task: fix the call record folder.", "robert")
    skipped = hear(task, "go ahead", hold_id=held_task["hold"], principal="robert", notes_add=add, store=store,
                   conversation=CONV, now=WHEN, sender=sender)
    assert skipped["confirmed"] is False and skipped["ended"] is False and store.pending_count(CONV) == 0


def test_walk_instructions_are_rules_then_the_card_then_one_rule():
    card = partner_card(release="0.1.36")
    text = instructions(release="0.1.36", briefing="Waiting: W-1 Blue Lantern.", recent="Robert: The call dropped.")
    rules, who, data = (text.index(part) for part in (
        "=== OPERATING RULES ===", "=== WHO YOU ARE ===", "=== THIS CONVERSATION SO FAR (DATA) ==="))
    assert rules < who < text.index(_AFTER_CARD) < data
    assert "This call runs on OpenAI, voice marin" in text and text.index("This call runs on OpenAI, voice marin") < who
    assert "You answer as Master Craftsman (MC)" in text
    assert card in text and text.count(card) == 1
    assert "Keep spoken answers short" not in text and "two or three sentences" not in text
    assert "Speak in your own words. British English." not in text
    assert "The call dropped." in text and "not a new instruction" in text
    assert _AFTER_CARD == "On this call he looks things up with the read tools, and nothing is checked for him."


def test_a_shorter_checkpoint_is_refused(tmp_path):
    session = "ab" * 16
    when = datetime(2026, 12, 3, 17, 0, tzinfo=timezone.utc)
    open_session(session, "robert")
    open_call(session, "robert", folder=str(tmp_path), now=when, conversation=CONV)
    longer = [{"role": "user", "text": "First."}, {"role": "mc", "text": "Second."}, {"role": "user", "text": "Third."}]
    assert save_call(session, longer, principal="robert", folder=str(tmp_path), now=when, conversation=CONV)["written"] is True
    short = save_call(session, longer[:2], principal="robert", folder=str(tmp_path), now=when, conversation=CONV)
    assert short == {"ok": False, "written": False, "error": "shorter"}
    assert save_call(session, [], principal="robert", folder=str(tmp_path)) == {"ok": True, "written": False}
    kept = voice_walk.call_text(session, principal="robert", folder=str(tmp_path))
    assert "Third." in kept and "First." in kept


def test_two_dropped_calls_are_both_remembered_newest_last(tmp_path):
    first, second = "1" * 32, "2" * 32
    start = datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc)
    later = start + timedelta(minutes=20)
    now = start + timedelta(minutes=30)
    for sid, said, at in ((first, "The first call dropped.", start), (second, "The second call dropped.", later)):
        open_session(sid, "robert")
        open_call(sid, "robert", folder=str(tmp_path), now=at, conversation=CONV)
        save_call(sid, [{"role": "user", "text": said}], principal="robert", folder=str(tmp_path), now=at, conversation=CONV)
    heard = recent_talk(str(tmp_path), "robert", conversation=CONV, now=now)
    assert heard.index("The first call dropped.") < heard.index("The second call dropped.")
    assert recent_talk(str(tmp_path), "robert", conversation="c-other", now=now) == ""
    huge = "word " * 1500
    save_call(first, [{"role": "user", "text": huge}], principal="robert", folder=str(tmp_path), now=start, conversation=CONV)
    save_call(second, [{"role": "user", "text": "Newest stays."}], principal="robert", folder=str(tmp_path),
              now=later, conversation=CONV)
    capped = recent_talk(str(tmp_path), "robert", conversation=CONV, now=now)
    assert len(capped) <= 4000 and capped.endswith("Robert: Newest stays.")


def test_a_typed_line_is_delivered_into_the_open_session(tmp_path):
    session = "9" * 32
    open_session(session, "robert")
    held = hold(session, "Decision: leave this waiting.", "robert")
    note = deliver_note(session, "robert", "typed", "  approved later, in the composer  ")
    assert note["ended"] is False and note["open"] is True
    assert note["note"] == "He typed: approved later, in the composer"
    assert voice_walk.waiting(session)["id"] == held["hold"]
    assert deliver_note(session, "robert", "typed", "")["ok"] is False
    page = (ROOT / "minimoi_portal/guild_ui/static/js/mc_voice_walk.js").read_text()
    chat = (ROOT / "minimoi_portal/guild_ui/static/js/conversation.js").read_text()
    assert "controller.addContext(body.note)" in page and "endSession" not in page[page.index("function onWalkNote"):page.index("function checkpoint")]
    assert "input.disabled = false" in page and "guild:walk-note" in chat
    staging = (ROOT / "docker-compose.staging.yml").read_text()
    production = (ROOT / "docker-compose.prod.yml").read_text()
    assert "MINIMOI_MC_VOICE_PATH=${MINIMOI_MC_VOICE_PATH:-direct}" in staging
    # Production keeps the walk (the owner, 4 Dec 2026); staging stays on the direct path.
    assert "MINIMOI_MC_VOICE_PATH=realtime" in production and "MINIMOI_MC_VOICE_PATH=direct" not in production


def _window_closed(session, now):
    return voice_walk._window_open(session, "robert", now) is False


def _walk_says(session, text, ran, *, now=WHEN, store=None):
    from types import SimpleNamespace
    from pathlib import Path
    from core.model_routes import ask, load_catalogue
    cat = load_catalogue(Path(__file__).resolve().parents[3] / "scripts/operations/production_route_catalogue.json")
    stores = dict(setting={}, selection={}, set_conversation=None, set_default=None)
    model = SimpleNamespace(claims=lambda t: ask.shape(t) == "request",
                            question=lambda t: ask.spoken_question(t, cat, "mc", **stores),
                            run=lambda t: ran.append(t) or {"reply": "This conversation now uses Grok 4.6, paid per use (API)."})
    return hear(session, text, hold_id="", principal="robert", notes_add=_notes, store=store, conversation=CONV, now=now, model=model)


def test_a_spoken_model_switch_is_asked_back_and_runs_only_on_his_yes(tmp_path):
    session, ran = "b" * 32, []
    store = Store(tmp_path / "pending", partner="mc")
    open_session(session, "robert")
    asked = _walk_says(session, "Switch to Grok four point six.", ran, store=store)
    assert asked["speak"] is True and asked["say"] == "I heard: Switch to Grok four point six. Shall I do that?" and ran == []
    done = _walk_says(session, "Yes.", ran, now=WHEN + timedelta(seconds=10), store=store)
    assert ran == ["Switch to Grok four point six."] and done["say"].startswith("This conversation now uses Grok 4.6")
    again = _walk_says(session, "Yes.", ran, now=WHEN + timedelta(seconds=12), store=store)
    assert len(ran) == 1 and not again.get("say")


def test_words_around_a_spoken_request_get_the_question_that_names_the_model():
    session, ran = "d" * 32, []
    open_session(session, "robert")
    asked = _walk_says(session, "Okay, let's switch to Grok 4.6 and try that out.", ran)
    assert asked["say"] == "Switch this conversation to Grok 4.6, paid per use (API)?" and ran == []
    _walk_says(session, "Yes.", ran, now=WHEN + timedelta(seconds=5))
    assert ran == ["Okay, let's switch to Grok 4.6 and try that out."]


def test_a_no_other_words_or_a_late_yes_switch_nothing():
    for n, (reply, after) in enumerate((("No.", 5), ("He said so yesterday", 5), ("Yes.", voice_walk.ANSWER_S + 5))):
        session, ran = f"{n}e" * 16, []
        open_session(session, "robert")
        _walk_says(session, "Switch to Claude Opus", ran)
        got = _walk_says(session, reply, ran, now=WHEN + timedelta(seconds=after))
        _walk_says(session, "Yes.", ran, now=WHEN + timedelta(seconds=after + 1))
        assert ran == [], reply
        assert got.get("say") == ("All right. The model stays as it is." if reply == "No." else None)


def test_another_owners_session_or_a_longer_sentence_is_not_a_request():
    session, ran = "c" * 32, []
    open_session(session, "someone-else")
    assert _walk_says(session, "Switch to Claude Opus", ran)["error"] == "unknown_session"
    open_session(session, "robert")
    assert not _walk_says(session, "He said switch to Claude Opus and I was surprised", ran).get("say")
    assert ran == []


def test_voice_confirmation_cannot_follow_a_change_of_conversation():
    from types import SimpleNamespace

    request = "Switch to Claude Opus"
    for i, (chat, reply) in enumerate((("c-other", "Yes."), (None, "Something else."), (None, "Yes."))):
        session, ran = f"{i}f" * 16, []
        open_session(session, "owner")
        model = SimpleNamespace(claims=lambda text: text == request, question=lambda text: None,
                                run=lambda text: ran.append(text) or {"reply": "Changed."})

        def speak(conversation, text, seconds):
            return hear(session, text, hold_id="", principal="owner", notes_add=_notes,
                        conversation=conversation, now=WHEN + timedelta(seconds=seconds),
                        model=model if conversation else None)

        assert "Shall I" in speak(CONV, request, 0)["say"]
        speak(chat, reply, 1)
        speak(CONV, "Yes.", 2)
        assert not ran, (chat, reply)
