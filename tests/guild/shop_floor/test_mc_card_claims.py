"""A reply that asks for a yes is checked against the cards MiniMoi actually holds, on every reply path."""
from __future__ import annotations

from domains.cos.claim_truth import CARD_NOTICE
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


def test_a_named_code_may_be_open_or_already_approved(monkeypatch):
    seen = database(monkeypatch, found=(1,))
    assert W.card_is_open({}, "robert", ["P-366N"])
    sql, params = seen[0]
    assert "state='confirmed' OR (state='pending' AND expires_at > clock_timestamp())" in sql
    assert "conversation_id" not in sql and params == ("robert", "dev", ["P-366N"])


def test_with_no_code_any_open_card_of_the_owner_counts(monkeypatch):
    seen = database(monkeypatch)
    assert not W.card_is_open({}, "robert", [])
    sql, params = seen[0]
    assert "conversation_id" not in sql and "mc_guest_proposals" in sql and "confirmed" not in sql
    assert params == ("robert", "dev") * 2


def test_what_cannot_be_read_is_never_denied(monkeypatch):
    database(monkeypatch, broken=True)
    assert W.card_is_open({}, "robert", [])
    assert W.card_is_open({}, "someone-else", [])
    monkeypatch.setattr(W, "settings", lambda environ: None)
    assert W.card_is_open({}, "robert", [])


CLAIM = "The card for opening that GitHub issue is ready; reply yes and its code here to approve."


def test_the_room_adds_the_line_to_its_reply(monkeypatch):
    seen = database(monkeypatch)
    bridge = Bridge.__new__(Bridge)
    bridge.environ, bridge.principal = {}, "robert"
    assert bridge.guard_reply(CLAIM) == f"{CLAIM}\n\n{CARD_NOTICE}"
    assert bridge.guard_reply("Nothing was proposed.") == "Nothing was proposed." and len(seen) == 1
