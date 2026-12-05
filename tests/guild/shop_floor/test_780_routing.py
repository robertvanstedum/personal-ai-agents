"""#780: requests the managed Claude Code cannot do are not sent; Master Craftsman routes agent to agent.

Owner decision, 4 Dec (Master Craftsman note n-20261204T161430Z-8d4f6c): "Master Craftsman routes requests between agents.
Agents do not pass requests to each other."

Cause, confirmed on Dev: the host check knew "managed" only from a file lock on the Mac, which the portal never sees, and
three of Master Craftsman's four ways of sending never called it.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from flask import Flask

from minimoi_portal.guild_ui import agent_ask, api
from minimoi_portal.guild_ui.agent_ask import AskService, handed_on, held_for_hands, managed_claude_code
from minimoi_portal.guild_ui.send_cards import Store, propose

HOST = "The managed Claude Code can only read files, and this needs a host."


# ---- who a request really goes to -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("action, to, want", [
    ("Call Codex and ask about the voicemail.", "claude-code", ("codex", "The owner asks about the voicemail.")),
    ("Ask Claude Code to call Codex and ask about the voicemail.", "claude-code", ("codex", "The owner asks about the voicemail.")),
    ("Tell Claude Code: ask Grok to check the gate.", "claude-code", ("grok", "Check the gate.")),
    ("Tell Claude Code to tell Codex the build is ready.", "claude-code", ("codex", "The owner says the build is ready.")),
    ("Tell Grok it was wrong about the gate", "claude-code", ("grok", "The owner says Grok was wrong about the gate")),
    ("Call Codex, then ask him about the voicemail", "claude-code", ("codex", "The owner asks about the voicemail")),
    ("Please loop in Claude Code: check the reader", "codex", ("claude-code", "Check the reader")),
    ("Have Claude Code look at the logs", "codex", ("claude-code", "Look at the logs")),
])
def test_a_hand_on_is_master_craftsmans_own_request_to_that_agent(action, to, want):
    assert handed_on(action, to) == want


@pytest.mark.parametrize("action, to", [
    ("Check what Codex wrote", "claude-code"),                 # only mentions another agent
    ("Ask Claude Code to review what Grok wrote", "claude-code"),
    ("Ask Claude Code whether Codex finished", "claude-code"),
    ("Ask Codex to review the reader", "codex"),                # addressed to the recipient itself
    ("call codex", "claude-code"),                             # nothing to pass on
    ("Check the voice menu on Dev.", "claude-code"),
    ("Get Codex's notes and summarize them", "claude-code"),  # possessives only mention the agent (review of 7af24bc8)
    ("Have Grok's review checked against the spec", "claude-code"),
    ("Ask Codex\u2019s opinion on the gate", "claude-code"),
    ("Please ask Grok, then fix the test", "claude-code"),     # a later step of the recipient's own stays with it
    ("Get Codex to agree, then merge", "claude-code"),
    ("Ping Grok and fix the test", "claude-code"),
])
def test_a_request_for_the_recipient_itself_stays_with_it(action, to):
    assert handed_on(action, to) is None


# ---- knowing that the managed helper holds Claude Code, from the portal ---------------------------------------------------
def _mirror(monkeypatch, agents=None, *, enabled=True, fail=False):
    """The connection mirror as core/supervision/managed.py reads it, for both partners. ``enabled`` False: no database."""
    from core.supervision import managed

    def view(environ):
        if fail:
            raise RuntimeError("database away")
        return {"agents": agents or {}, "alerts": {}} if enabled else None
    monkeypatch.setattr(managed, "_view", view)


def test_the_connection_mirror_says_the_managed_helper_holds_claude_code(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {"doc": {"state": "idle"}}})
    assert managed_claude_code(str(tmp_path)) is True


@pytest.mark.parametrize("agents, enabled", [({"codex": {}}, True), ({"claude-code": {}}, False)])
def test_no_claude_code_row_or_no_mirror_is_not_managed(tmp_path, monkeypatch, agents, enabled):
    _mirror(monkeypatch, agents, enabled=enabled)
    assert managed_claude_code(str(tmp_path)) is False


def test_a_mirror_that_cannot_be_read_holds_host_tasks_rather_than_sending_them(tmp_path, monkeypatch, caplog):
    """Grok's #780 review of 01757201: an unreadable mirror counted as not managed, so during an outage a host task could
    reach the managed helper. Now it counts as managed: the host task is held with its line; a message still goes."""
    from minimoi_portal.guild_ui.agent_ask import held_for_hands
    _mirror(monkeypatch, fail=True)
    with caplog.at_level("WARNING", logger="supervision.managed"):
        assert managed_claude_code(str(tmp_path)) is True
    assert "host tasks are held" in caplog.text
    managed = lambda: managed_claude_code(str(tmp_path))  # noqa: E731
    assert held_for_hands("Check the voice on Dev.", "claude-code", managed)
    assert held_for_hands("Tell Codex the build is green.", "claude-code", managed) is None


def test_a_row_older_than_a_week_no_longer_holds_host_tasks(tmp_path, monkeypatch):
    """Review of 7af24bc8: rows are only upserted, so a retired manager's row would hold host tasks for ever."""
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc)
    _mirror(monkeypatch, {"claude-code": {"received_at": now - timedelta(days=6), "now": now}})
    assert managed_claude_code(str(tmp_path)) is True                  # the Mac asleep or travelling: still managed
    _mirror(monkeypatch, {"claude-code": {"received_at": now - timedelta(days=8), "now": now}})
    assert managed_claude_code(str(tmp_path)) is False


def test_the_host_gate_asks_about_the_helper_only_for_a_request_that_needs_hands():
    asked = []
    managed = lambda: asked.append(1) or True                  # noqa: E731
    assert held_for_hands("Stop.", "claude-code", managed) is None and asked == []
    assert held_for_hands("Check the voice on Dev.", "codex", managed) is None and asked == []
    assert held_for_hands("Check the voice on Dev.", "claude-code", managed).startswith(HOST) and asked == [1]
    assert held_for_hands("Check the voice on Dev.", "claude-code", lambda: False) is None


# ---- the one place every Master Craftsman request is written ---------------------------------------------------------------
def _requests(root):
    folder = os.path.join(root, "requests")
    out = {}
    for rid in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        with open(os.path.join(folder, rid, "request.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        out[doc["to"]] = doc["action"]
    return out


def test_a_host_task_for_the_managed_helper_is_not_written_and_the_owner_hears_why(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    svc = AskService(str(tmp_path))
    made = svc.ask({"id": "c-0000000780ab"}, {"text": "Check voice menu on Dev."}, "n-1", ["claude-code"])
    assert made == [{"request_id": None, "to": "claude-code", "ok": False, "held": True, "error": made[0]["error"]}]
    assert made[0]["error"].startswith(HOST) and "waits for you or the desktop session" in made[0]["error"]
    assert _requests(str(tmp_path)) == {}
    words = svc.words(made)
    assert words.startswith("**Not sent.** " + HOST) and "Nothing was delivered." in words


def test_without_the_managed_helper_the_same_task_is_written_as_before(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"codex": {}})
    made = AskService(str(tmp_path)).ask({"id": "c-0000000780ab"}, {"text": "Check voice menu on Dev."}, "n-1", ["claude-code"])
    assert made[0]["ok"] is True and _requests(str(tmp_path)) == {"claude-code": "Check voice menu on Dev."}


def test_a_task_the_helper_can_do_is_written_while_it_holds_claude_code(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    made = AskService(str(tmp_path)).ask({"id": "c-0000000780ab"}, {"text": "Read core/agent_requests/ledger.py"}, "n-1", ["claude-code"])
    assert made[0]["ok"] is True and list(_requests(str(tmp_path))) == ["claude-code"]


def test_ask_claude_code_to_call_codex_becomes_master_craftsmans_request_to_codex(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    svc = AskService(str(tmp_path))
    made = svc.ask({"id": "c-0000000780ab"}, {"text": "Call Codex and ask about the voicemail."}, "n-1", ["claude-code"])
    assert made[0]["ok"] is True and made[0]["to"] == "codex" and made[0]["routed_from"] == "claude-code"
    assert _requests(str(tmp_path)) == {"codex": "The owner asks about the voicemail."}
    words = svc.words(made)
    assert words.startswith("Master Craftsman sends agent-to-agent requests himself, so this went to Codex directly, "
                            "not through Claude Code. Asked Codex:")


def test_a_note_shared_by_agents_already_asked_is_not_rerouted(tmp_path, monkeypatch):
    """One note to several agents is the owner's shared text (the relay's own tests send one so): nothing is merged."""
    _mirror(monkeypatch)
    made = AskService(str(tmp_path)).ask({"id": "c-0000000780ab"}, {"text": "Ask Grok to check the phone path."}, "n-1",
                                         ["grok", "codex"])
    assert [m["to"] for m in made] == ["grok", "codex"] and not any("routed_from" in m for m in made)


# ---- send cards: the owner approves what will really be sent, and to whom -----------------------------------------------------
def test_a_card_that_hands_on_is_proposed_to_the_agent_it_names():
    assert propose("Tell Claude Code to call Codex and ask about the voicemail.") == [
        {"to": "codex", "text": "The owner asks about the voicemail", "routed_from": "claude-code"}]
    assert propose("Tell Claude Code: check the reader.") == [{"to": "claude-code", "text": "check the reader"}]


class _Floor:
    def add_note(self, *a, **k):
        return SimpleNamespace(outcome="kept", value={})

    def list_notes(self, limit=12):
        return SimpleNamespace(ok=True, data={"notes": []})


@pytest.fixture
def say(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    real = AskService(str(tmp_path))
    monkeypatch.setattr(agent_ask, "service", lambda: real)
    monkeypatch.setattr(api, "_platform_outcome", lambda floor, key, result, area: result)
    app = Flask(__name__)

    def run(text, conv="c-0000000780cd", page=None):
        note = {"text": text, **({"page": page} if page else {})}
        with app.test_request_context("/"):
            return api._owner_send_card_command((None, "robert", {"id": conv}, _Floor(), note, 7, "r", []))
    return run, Store(str(tmp_path)), str(tmp_path)


def test_a_card_the_managed_helper_would_decline_says_so_and_yes_keeps_it_waiting(say):
    run, store, root = say
    proposed = run("[E2E] Tell Claude Code: check the voice menu on Dev.")      # the staging E2E's card form
    [code] = proposed["operation"]["cards"]
    assert f"{code}: {HOST}" in proposed["reply"]
    held = run(f"yes {code}")
    assert held["operation"] == {"type": "send_card", "state": "held", "card": code}
    assert held["reply"].startswith(HOST) and held["reply"].endswith(f"Send card {code} stays waiting.")
    assert store.get("c-0000000780cd", code)["state"] == "pending" and _requests(root) == {}


def test_a_rerouted_card_names_both_agents_and_yes_sends_it_to_codex(say):
    run, store, root = say
    proposed = run("Tell Claude Code to call Codex and ask about the voicemail.")
    [code] = proposed["operation"]["cards"]
    assert 'Send to codex: "The owner asks about the voicemail"' in proposed["reply"]
    assert f"{code} goes to Codex from Master Craftsman, not through Claude Code" in proposed["reply"]
    sent = run(f"yes {code}")
    assert sent["operation"]["state"] == "sent" and _requests(root) == {"codex": "The owner asks about the voicemail"}


# ---- the saved-for-approval path uses the same knowledge ---------------------------------------------------------------------
def test_two_cards_rerouted_to_one_agent_are_one_card_with_both_requests():
    """Review of 7af24bc8: the second card was dropped without a word."""
    assert propose("Say to Claude Code ask Grok to check the gate and to Codex ask Grok to look at the logs") == [
        {"to": "grok", "text": "Check the gate. Look at the logs", "routed_from": "claude-code"}]


def test_saved_rows_name_the_managed_helper_and_its_limit_from_the_mirror(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    from core.pending_actions.hands import DESKTOP, MANAGED, hands_line
    from minimoi_portal.guild_ui import pending_api

    class _Store:
        def pending(self, cid):
            return [{"id": "a1", "kind": "send", "addressee": "Claude Code", "text": "Check the voice on Dev.",
                     "conversation": cid, "state": "pending", "created": "2026-12-04T20:00:00Z"}]

    monkeypatch.setattr(pending_api, "_store", lambda: _Store())
    monkeypatch.setattr(pending_api, "_asks", lambda: SimpleNamespace(root=str(tmp_path)))
    monkeypatch.setattr("core.pending_actions.hands.present_pending",
                        lambda rows, root: [{"id": r["id"], "addressee": "Claude Code", "receiver": DESKTOP} for r in rows])
    with Flask(__name__).test_request_context("/"):
        body = pending_api.list_pending("c-1").get_json()
    assert body["items"] == [{"id": "a1", "addressee": "Claude Code", "receiver": MANAGED, "held": hands_line("a host")}]


def test_the_approval_door_refuses_a_host_task_when_only_the_mirror_knows(tmp_path, monkeypatch):
    _mirror(monkeypatch, {"claude-code": {}})
    asked = []
    svc = SimpleNamespace(root=str(tmp_path), ask=lambda *a, **k: asked.append(1) or [{"ok": True, "request_id": "r"}])
    monkeypatch.setattr(agent_ask, "service", lambda: svc)
    from core.pending_actions.hands import hands_line
    from minimoi_portal.guild_ui.pending_api import platform_sender
    refused = platform_sender()({"id": "a1", "kind": "send", "addressee": "Claude Code", "text": "Check the voice on Dev.",
                                 "conversation": "c"})
    assert refused == {"refused": True, "spoken": hands_line("a host")} and asked == []


# ---- Chief of Staff, the twin: her saved rows and her door use the same check -------------------------------------------------
def _cos(monkeypatch, tmp_path):
    from domains.cos import pending_routes

    class _Store:
        def pending(self, cid):
            return [{"id": "a1", "kind": "send", "addressee": "Claude Code", "text": "Check the voice on Dev.",
                     "conversation": cid, "state": "pending", "created": "2026-12-04T20:00:00Z"}]
    monkeypatch.setattr(pending_routes, "cos_store", lambda: _Store())
    app = Flask(__name__)
    pending_routes.register(app)
    return app.test_client(), pending_routes


def test_chief_of_staffs_saved_rows_name_the_managed_helper_from_the_mirror(tmp_path, monkeypatch):
    from core.pending_actions.hands import MANAGED, hands_line
    _mirror(monkeypatch, {"claude-code": {}})
    client, _ = _cos(monkeypatch, tmp_path)
    [item] = client.get("/ui/pending?conversation_id=c-1").get_json()["items"]
    assert item["receiver"] == MANAGED and item["held"] == hands_line("a host")


def test_chief_of_staffs_rows_name_no_receiver_without_the_managed_helper(tmp_path, monkeypatch):
    """She has no ledger, so without the mirror her row names neither Claude Code, as before."""
    _mirror(monkeypatch, {"codex": {}})
    client, _ = _cos(monkeypatch, tmp_path)
    [item] = client.get("/ui/pending?conversation_id=c-1").get_json()["items"]
    assert "receiver" not in item and "held" not in item


def test_chief_of_staffs_door_refuses_a_host_task_when_only_the_mirror_knows(tmp_path, monkeypatch):
    from core.pending_actions.hands import hands_line
    _mirror(monkeypatch, {"claude-code": {}})
    _, pending_routes = _cos(monkeypatch, tmp_path)
    refused = pending_routes.platform_hold()({"id": "a1", "kind": "send", "addressee": "Claude Code",
                                              "text": "Check the voice on Dev.", "conversation": "c"})
    assert refused == {"refused": True, "spoken": hands_line("a host")}


# ---- the one waiting view (#788): a held card says so to both partners (G staging E2E, 5 Dec) ---------------------------
def test_the_waiting_view_says_a_held_card_waits_and_never_asks_for_yes(tmp_path, monkeypatch):
    from minimoi_portal.guild_ui import owner_waiting as P
    _mirror(monkeypatch, {"claude-code": {}})
    store = Store(str(tmp_path))
    held = store.issue("c-0000000780ab", [{"to": "claude-code", "text": "Check the voice menu on Dev"}])[0]
    fine = store.issue("c-0000000780ab", [{"to": "codex", "text": "Check the voice menu on Dev"}])[0]
    rows = {r["ref"]: r for r in P.read_send_cards("/guild-next", tmp_path)}
    assert HOST in rows[held["id"]]["where"] and f"reply yes {held['id']}" not in rows[held["id"]]["where"]
    assert rows[held["id"]]["where"].endswith(f"Reply no {held['id']} to cancel it")
    assert f"reply yes {fine['id']} to send it" in rows[fine["id"]]["where"]


def test_without_the_managed_helper_the_waiting_view_asks_for_yes_as_before(tmp_path, monkeypatch):
    from minimoi_portal.guild_ui import owner_waiting as P
    _mirror(monkeypatch, {"codex": {}})
    card = Store(str(tmp_path)).issue("c-0000000780ab", [{"to": "claude-code", "text": "Check the voice menu on Dev"}])[0]
    [row] = P.read_send_cards("/guild-next", tmp_path)
    assert f"reply yes {card['id']} to send it" in row["where"]
