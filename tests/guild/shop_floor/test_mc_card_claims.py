"""A reply that invites an approval is checked against the cards MiniMoi actually holds, on both reply paths."""
from __future__ import annotations

from minimoi_portal.guild_ui import mc_tools_wiring as W
from minimoi_portal.guild_ui.mc_rooms_bridge import Bridge

CFG = {"principal": "robert", "environment": "dev", "dsn": "unused"}


def database(monkeypatch, found=None, broken=False):
    seen = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            if broken:
                raise RuntimeError("down")
            seen.append((" ".join(sql.split()), params))

        def fetchone(self):
            return found

    class Conn:
        def cursor(self):
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def close(self):
            pass

    monkeypatch.setattr(W, "settings", lambda environ: CFG)
    monkeypatch.setattr(W, "_connect", lambda dsn: Conn)
    return seen


def test_a_named_code_is_looked_for_in_any_conversation(monkeypatch):
    seen = database(monkeypatch, found=(1,))
    assert W.card_is_open({}, "robert", "c-1", ["P-366N"])
    sql, params = seen[0]
    assert "state='pending'" in sql and "expires_at > clock_timestamp()" in sql and "conversation_id" not in sql
    assert params == ("robert", "dev", ["P-366N"])


def test_with_no_code_only_this_conversation_counts(monkeypatch):
    seen = database(monkeypatch)
    assert not W.card_is_open({}, "robert", "c-1", [])
    sql, params = seen[0]
    assert sql.count("conversation_id=%s") == 2 and "mc_guest_proposals" in sql
    assert params == ("robert", "dev", "c-1") * 2


def test_what_cannot_be_read_is_never_denied(monkeypatch):
    database(monkeypatch, broken=True)
    assert W.card_is_open({}, "robert", "c-1", [])
    assert W.card_is_open({}, "someone-else", "c-1", [])
    monkeypatch.setattr(W, "settings", lambda environ: None)
    assert W.card_is_open({}, "robert", "c-1", [])


def test_the_room_asks_about_its_own_conversation(monkeypatch):
    seen = database(monkeypatch)
    bridge = Bridge.__new__(Bridge)
    bridge.environ, bridge.principal = {}, "robert"
    claim = "The card for opening that GitHub issue is ready; reply yes and its code here to approve."
    assert bridge.card_claim_unbacked("c-room", claim)
    assert seen[0][1][2] == "c-room"
    assert not bridge.card_claim_unbacked("c-room", "Nothing was proposed.") and len(seen) == 1
