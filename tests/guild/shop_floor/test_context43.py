from flask import Flask
import pytest
from core.agent_requests import ledger
from core.mc_tools import card_reads
from minimoi_portal.guild_ui import api, agent_ask, mc_tools_wiring
from minimoi_portal.guild_ui.send_cards import Store
from test_send_cards_e2e_fixes import _Floor

ASK = "ok, can you send a message to codex again on my macbook and pass this chat content and ask codex if a deployment was done to staging"
EDIT = "yes edit it and say both things, read the chat and confirm a deployment"
CID = "c-1234567890abcdef"


@pytest.fixture
def chat(tmp_path, monkeypatch):
    root = str(tmp_path)
    svc = agent_ask.AskService(root)
    monkeypatch.setattr(agent_ask, "service", lambda: svc)
    monkeypatch.setattr(api, "_platform_outcome", lambda floor, key, result, area: result)
    monkeypatch.setattr(card_reads, "enabled", lambda: True)
    paste = {}
    monkeypatch.setattr(mc_tools_wiring, "handoff_reader", lambda *args: lambda cid, _: paste if cid == CID else None)
    app = Flask(__name__)

    def say(text, cid=CID):
        with app.test_request_context("/"):
            return api._owner_send_card_command((None, "robert", {"id": cid}, _Floor(),
                                                 {"text": text, "author_kind": "owner", "who": "robert"}, 1, "r", []))
    return say, paste, root


def test_revise_then_approve(chat):
    say, paste, root = chat
    blocked = say(ASK)["operation"]
    assert blocked["state"] == "held"
    first = blocked["card"]
    paste.update(name="pasted-text-20261215T024146Z.txt", text="First line\nOriginal evidence.\nLast line.")
    assert say("yes " + first)["operation"]["state"] == "held"
    revision = say(EDIT)
    new = revision["operation"]["card"]
    assert first != new and paste["name"] in revision["reply"] and "SHA-256" in revision["reply"]
    assert say("yes " + first)["operation"]["state"] == "nothing_pending"
    assert say("yes " + new, "c-bbb")["operation"]["state"] == "nothing_pending"
    assert not list(ledger.for_conversation(root, CID))
    assert say("yes " + new)["operation"]["state"] == "sent"
    assert say("yes " + new)["operation"]["state"] == "nothing_pending"
    [row] = ledger.for_conversation(root, CID)
    req = row["request"]
    assert req["action"] == "both things, read the chat and confirm a deployment"
    assert req["to"] == "codex"
    assert ledger.read_attachment(root, req["request_id"]) == paste["text"]


def test_changed_file_disabled_or_cancelled(chat, monkeypatch):
    say, paste, root = chat
    paste.update(name="pasted-text-20261215T024146Z.txt", text="original")
    code = say(ASK)["operation"]["card"]
    paste["text"] = "different"
    assert say("yes " + code)["operation"]["state"] == "held"
    code = say("edit " + code + ": read the pasted text and confirm")["operation"]["card"]
    monkeypatch.setattr(card_reads, "enabled", lambda: False)
    assert say("yes " + code)["operation"]["state"] == "nothing_pending"
    monkeypatch.setattr(card_reads, "enabled", lambda: True)
    assert say("no " + code)["operation"]["state"] == "cancelled"
    assert not list(ledger.for_conversation(root, CID))


def test_ambiguous_edit_and_reroute(chat):
    say, paste, root = chat
    store = Store(root)
    cards = store.issue(CID, [dict(to="codex", text="one"), dict(to="grok", text="two")])
    assert say(EDIT)["operation"]["state"] == "refused"
    assert not list(ledger.for_conversation(root, CID))
    assert all(store.get(CID, c["id"]) == c for c in cards)


def test_natural_revision_of_plain_card_requires_fresh_code(chat):
    say, paste, root = chat
    [card] = Store(root).issue(CID, [dict(to="codex", text="one")])
    revised = say("please edit it and say check the second report")
    new = revised["operation"]["card"]
    assert card["id"] != new
    assert say("yes " + card["id"])["operation"]["state"] == "nothing_pending"
    assert not list(ledger.for_conversation(root, CID))
    assert say("yes " + new)["operation"]["state"] == "sent"
    [row] = ledger.for_conversation(root, CID)
    assert row["request"]["action"] == "check the second report"
    assert "attachment" not in row["request"]


def test_no_partial_or_payment_attachment(chat):
    say, paste, root = chat
    paste.update(name="pasted-text-20261215T024146Z.txt", text="one\x00two")
    assert say(ASK)["operation"]["state"] == "held"
    assert say("confirm")["operation"]["state"] == "unclear"
    assert not list(ledger.for_conversation(root, CID))


def test_explicit_switch_requires_listener_and_new_approval(chat,monkeypatch):
    say,paste,root=chat
    svc=agent_ask.service()
    store=Store(root)
    [old]=store.issue(CID,[dict(to="codex",text="Review the release")])
    switch=f'switch {old["id"]} to Claude Code'
    assert say(switch)["operation"]["state"]=="refused"
    monkeypatch.setattr(svc,"listening",lambda name:name=="claude-code")
    from minimoi_portal.guild_ui.card_context import options
    assert switch in options(svc,old)
    new=say(switch)["operation"]["card"]
    assert store.get(CID,new)["replaces"]==old["id"]
    assert say("yes "+old["id"])["operation"]["state"]=="nothing_pending"
    assert not list(ledger.for_conversation(root,CID))
    assert say("yes "+new)["operation"]["state"]=="sent"
    [row]=ledger.for_conversation(root,CID)
    assert row["request"]["to"]=="claude-code"
    assert say(switch)["operation"]["state"]=="refused"
