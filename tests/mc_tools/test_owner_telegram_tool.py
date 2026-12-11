"""#789, Master Craftsman's twin of cos_send_telegram: one Telegram to the owner's own chat on his request in this note.
The tool service's send path runs for real; the database, the receipt store and Telegram are stood in for."""
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import owner_telegram as OT
from core.mc_tools import catalogue, effects, policy
from core.mc_tools import service as S
from core.mc_tools.read_only import READ_TOOLS
from core.pending_actions import draft

ROOT = Path(__file__).resolve().parents[2]
ASK = "Send me that list on Telegram please"


class Effect:
    def __init__(self, store):
        self.store = store

    def finish(self, conn, kind, outcome, *, verified):
        self.store["state"] = "verified" if verified else "failed"
        self.store["outcome"] = outcome
        return {"receipt_id": "r-1", "state": self.store["state"]}

    def unknown(self, conn):
        self.store["state"] = "unknown"


class Sender:
    def __init__(self, out=None):
        self.sent, self.out = [], out

    def send(self, text, *, ref=""):
        self.sent.append((text, ref))
        return self.out or OT.outcome("sent", "sent", where="phone", message_id=9, chars=len(text))


@pytest.fixture
def svc(monkeypatch):
    words = {"text": ASK}
    service = S.ToolService(lambda: None, principal="robert", environment="dev",
                            read_owner_note=lambda conversation, note: dict(words))
    binding = SimpleNamespace(conversation_id="c-1", note_request_id="n-1")
    receipts = {}

    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(service, "_tx", tx)
    monkeypatch.setattr(service, "_bind", lambda conn, caller: binding)
    monkeypatch.setattr(service, "_bind_again", lambda conn, caller, b: b)
    monkeypatch.setattr(effects, "receipt_exists", lambda conn, p, e, op: op in receipts)
    monkeypatch.setattr(effects.RECEIPTS, "read", lambda conn, p, e, op: {"state": receipts[op]["state"]})

    def begin(conn, b, req, *, operation_id, worker):
        assert req.operation == "owner.telegram.send"
        receipts[operation_id] = {"state": "dispatched"}
        return Effect(receipts[operation_id])
    monkeypatch.setattr(effects, "begin_standing_effect", begin)
    service.owner_telegram = Sender()
    service.words, service.receipts = words, receipts
    return service


CALLER = SimpleNamespace(rule=SimpleNamespace(tier=2))


def test_he_asks_and_it_goes_once_with_the_receipt_line(svc):
    first = svc._owner_telegram({"text": "1. milk\n2. bread"}, CALLER, None)
    assert first["status"] == "done" and first["message"].startswith(OT.SENT) and first["data"]["receipt_id"] == "r-1"
    again = svc._owner_telegram({"text": "other text"}, CALLER, None)
    assert again["status"] == "refused" and again["code"] == "already_sent"
    assert svc.owner_telegram.sent == [("1. milk\n2. bread", "mc:n-1")]


def test_without_his_request_nothing_is_sent(svc):
    svc.words["text"] = "What's on the list today?"
    out = svc._owner_telegram({"text": "the list"}, CALLER, None)
    assert out["code"] == "not_asked" and not svc.owner_telegram.sent and not svc.receipts


def test_too_long_is_refused_before_any_receipt(svc):
    out = svc._owner_telegram({"text": "x" * (OT.TEXT_MAX + 1)}, CALLER, None)
    assert out["code"] == "too_long" and not svc.receipts and not svc.owner_telegram.sent


def test_an_unclear_outcome_stays_unknown_and_is_never_resent(svc):
    svc.owner_telegram = Sender(OT.outcome("unknown", "unknown"))
    assert svc._owner_telegram({"text": "x"}, CALLER, None)["status"] == "unknown"
    assert svc._owner_telegram({"text": "x"}, CALLER, None)["status"] == "unknown"
    assert len(svc.owner_telegram.sent) == 1


def test_a_refusal_from_telegram_is_said_and_not_retried_in_the_same_note(svc):
    svc.owner_telegram = Sender(OT.outcome("refused", "telegram_refused"))
    assert svc._owner_telegram({"text": "x"}, CALLER, None)["code"] == "telegram_refused"
    again = svc._owner_telegram({"text": "x"}, CALLER, None)
    assert again["status"] == "refused" and "new message" in again["message"] and len(svc.owner_telegram.sent) == 1


def test_only_a_tier_2_rule_admits_it(svc):
    assert svc._owner_telegram({"text": "x"}, SimpleNamespace(rule=None), None)["code"] == "tool_unavailable"


def test_the_catalogue_takes_only_text_so_no_recipient_can_be_named():
    assert catalogue.validate("minimoi_owner_telegram", {"text": "a\n- b"}) == {"text": "a\n- b"}
    for args in ({"text": "x", "chat_id": 1}, {}, {"text": "x" * (OT.TEXT_MAX + 1)}):
        with pytest.raises(catalogue.ArgumentsRefused):
            catalogue.validate("minimoi_owner_telegram", args)


def test_the_example_policy_enables_it_at_tier_2_and_the_container_offers_it():
    # #790: production's policy keeps the approved 28 Nov revision, so Master Craftsman's Telegram stays off there until
    # the owner approves a revision that carries it (a new revision unapproved would refuse every MC tool, not only this).
    doc = json.loads((ROOT / "services/mc_operations/policy/mc-policy.example.json").read_text())
    rule = policy._rule(next(r for r in doc["rules"] if r["handler"] == "owner_telegram_v1"))
    assert (rule.tool, rule.tier, rule.capability) == ("minimoi_owner_telegram", 2, "owner.telegram.send")
    prod = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())
    assert prod["revision"] == "mc-prod-20261211-build-log-readings"
    assert not [r for r in prod["rules"] if r["handler"] == "owner_telegram_v1"]
    config = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
    assert "minimoi_owner_telegram" in config["plugins"]["entries"]["minimoi-tools"]["config"]["tools"]
    assert "minimoi_owner_telegram" in config["agents"]["entries"]["mc-chat"]["tools"]["alsoAllow"]


def test_a_spoken_lookup_or_a_draft_cannot_send():
    assert "minimoi_owner_telegram" not in READ_TOOLS
    draft.mark_note("draft-note-789")
    assert draft.mc_allowed("draft-note-789", "minimoi_owner_telegram") is False
