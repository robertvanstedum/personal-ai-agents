"""Staging E2E, 4 Dec (release 9cedb369-1b): three failures in the send-card path (#618).

4. "Tell Claude Code: …" became a card for "Code: …", without its punctuation or its quoted words.
5. Master Craftsman told the owner "Reply Confirm or Cancel" and dropped the card id, so his "Cancel" reached nothing.
3. (#788) A pending card was not in the owner's waiting view: tests/owner_waiting covers it.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from flask import Flask

from minimoi_portal.guild_ui import api
from minimoi_portal.guild_ui.send_cards import Store, propose

E2E = "[E2E] Tell Claude Code: this is an end-to-end test on staging only. Do nothing else; reply with just 'E2E ok 7Q4'."


# ---- 4: the card's words are the owner's, as typed --------------------------------------------------------------------
def test_a_colon_after_the_name_keeps_the_whole_name_and_the_words_as_typed():
    assert propose(E2E) == [{"to": "claude-code", "text": "this is an end-to-end test on staging only. Do nothing else; "
                                                          "reply with just 'E2E ok 7Q4'"}]
    assert propose("Tell Codex, check the reader.") == [{"to": "codex", "text": "check the reader"}]
    assert propose("Ask Grok: is the gate on?") == [{"to": "grok", "text": "is the gate on"}]


def test_who_it_goes_to_is_still_read_from_the_visible_words_only():
    assert propose('He said "tell grok hi". Tell Codex to check.') == [{"to": "codex", "text": "check"}]
    assert propose('"Tell grok to finish build"') is None
    assert propose("Do not tell grok to finish build") is None
    assert propose("Tell grok to finish build. Does that sound right?") == [{"to": "grok", "text": "finish build"}]


# ---- the store: an issue time, the newest card of the last hour, every pending card -----------------------------------
def test_the_newest_recent_card_is_found_and_an_old_one_is_not(tmp_path):
    store = Store(str(tmp_path))
    [old] = store.issue("c-1", [{"to": "grok", "text": "old"}])
    [new] = store.issue("c-1", [{"to": "codex", "text": "new"}])
    assert store.newest_pending("c-1")["id"] == new["id"]
    later = time.time() + 2 * 3600
    assert store.newest_pending("c-1", now=later) is None                   # older than an hour: only by its id
    store.mark("c-1", new["id"], "cancelled")
    assert store.newest_pending("c-1")["id"] == old["id"]
    doc = json.loads((tmp_path / "send-cards" / "c-1.json").read_text())
    del doc["cards"][old["id"]]["issued_at"]                                # a card from before issue times
    (tmp_path / "send-cards" / "c-1.json").write_text(json.dumps(doc))
    assert store.newest_pending("c-1") is None
    assert [(c, card["id"]) for c, card in store.all_pending()] == [("c-1", old["id"])]


# ---- 5: the voiced outcome keeps the card id, and a bare Cancel or Confirm is answered ---------------------------------
def _outcome(state="proposed", cards=("S-AB2C",), reply='Send to claude-code: "check the gate" — yes S-AB2C'):
    return api.PlatformOutcome(None, "k", {"reply": reply,
                                           "operation": {"type": "send_card", "state": state, "cards": list(cards)}},
                               "Guild")


def test_the_voiced_rule_for_a_card_names_its_id_never_confirm_or_cancel():
    out = _outcome()
    assert out.verdict() == "WAITING FOR THE OWNER"
    text = out.context()
    assert "yes and its id" in text and "Never ask him to reply Confirm or Cancel" in text
    assert "ask the owner to reply Confirm or Cancel" not in text
    assert _outcome(state="edited").verdict() == "WAITING FOR THE OWNER"


def test_a_voiced_reply_without_the_card_id_gets_the_platforms_exact_card_beside_it():
    out = _outcome()
    assert out.contradicts('Proposed for Claude Code: "check the gate". Nothing has been sent. Reply Confirm or Cancel.')
    assert not out.contradicts('Send card S-AB2C to Claude Code: "check the gate". Nothing has been sent. '
                               'Reply yes S-AB2C to send it.')


def test_other_outcomes_keep_their_rules():
    lesson = api.PlatformOutcome(None, "k", {"reply": "Remember: x", "operation": {"type": "lesson", "state": "proposed"}},
                                 "Guild")
    assert "reply Confirm or Cancel" in lesson.context() and not lesson.contradicts("Say Confirm or Cancel.")


@pytest.mark.parametrize("said, word", [("Cancel", "cancel"), ("cancel it", "cancel"), ("Cancel.", "cancel"),
                                        ("No, cancel that", "cancel"), ("Confirm", "confirm"),
                                        ("confirm the send card please", "confirm"), ("OK confirm", "confirm")])
def test_bare_words_are_read(said, word):
    assert api._BARE_CARD_REPLY.match(said)["word"].lower() == word


@pytest.mark.parametrize("said", ["Cancel the job", "cancel my meeting", "confirm the release plan", "yes", "no",
                                  "Can you cancel it?"])
def test_other_sentences_are_not_bare_card_replies(said):
    assert api._BARE_CARD_REPLY.match(said) is None


class _Floor:
    def __init__(self):
        self.notes = []

    def add_note(self, key, text, author, area=None, page=None):
        self.notes.append(text)
        return SimpleNamespace(outcome="kept", value={"text": text})

    def list_notes(self, limit=12):
        return SimpleNamespace(ok=True, data={"notes": []})


@pytest.fixture
def run(tmp_path, monkeypatch):
    sent = []
    svc = SimpleNamespace(root=str(tmp_path), ask=lambda conv, note, rid, to: sent.append((note["text"], to)) or
                          [{"ok": True}], words=lambda made: "Sent.")
    from minimoi_portal.guild_ui import agent_ask
    monkeypatch.setattr(agent_ask, "service", lambda: svc)
    monkeypatch.setattr(api, "_platform_outcome", lambda floor, key, result, area: result)
    app = Flask(__name__)

    def say(text, conv="c-1de24f3aad6d"):
        with app.test_request_context("/"):
            found = (None, "robert", {"id": conv}, _Floor(), {"text": text}, 7, "r", [])
            return api._owner_send_card_command(found)
    return say, Store(str(tmp_path)), sent


def test_the_e2e_flow_proposes_the_exact_words_and_a_bare_cancel_cancels_it(run):
    say, store, sent = run
    proposed = say(E2E)
    assert proposed["operation"]["state"] == "proposed"
    [code] = proposed["operation"]["cards"]
    assert store.get("c-1de24f3aad6d", code)["text"].endswith("reply with just 'E2E ok 7Q4'")
    assert code in proposed["reply"]
    confirm = say("Confirm")
    assert confirm["operation"]["state"] == "unclear" and f"reply yes {code}" in confirm["reply"] and sent == []
    cancel = say("Cancel")
    assert cancel["operation"] == {"type": "send_card", "state": "cancelled", "card": code}
    assert store.get("c-1de24f3aad6d", code)["state"] == "cancelled"
    assert say(f"yes {code}")["operation"]["state"] == "nothing_pending" and sent == []    # a later yes sends nothing


def test_a_bare_cancel_with_no_recent_card_is_not_ours(run):
    say, store, sent = run
    assert say("Cancel") is None                                             # the model, or another command, answers
    [card] = store.issue("c-1de24f3aad6d", [{"to": "grok", "text": "x"}])
    doc_path = store._path("c-1de24f3aad6d")
    doc = json.loads(open(doc_path).read())
    doc["cards"][card["id"]]["issued_at"] = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    open(doc_path, "w").write(json.dumps(doc))
    assert say("Cancel") is None and store.get("c-1de24f3aad6d", card["id"])["state"] == "pending"
