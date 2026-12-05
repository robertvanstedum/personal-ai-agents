"""#789: the owner asks a partner to send him something on Telegram, and it goes, to him only, with a receipt in the chat.
Chief of Staff's bound tool and the shared sender are real; Telegram's API is stood in for."""
import hashlib
import json
from types import SimpleNamespace

import pytest
import requests

from core import owner_telegram as OT
from core.pending_actions import draft
from domains.cos.binding import Binding, BindingStore
from domains.cos.history import History
from domains.cos.store.writer import StoreWriter
from domains.cos.telegram_send import CosTelegramSend, delivery_id
from domains.cos.tool_listener import create_app as tools_app

ASK = "Send me that list on Telegram, I'm going for a walk."
OWNER = 8379221702


# ── his words are the gate ──
@pytest.mark.parametrize("words", [
    ASK, "Can you send me this on Telegram?", "Telegram me the list please", "Put it on my Telegram",
    "send the list to telegram", "Please text me the plan via TG", "Thanks. Send that to my Telegram and save a note.",
])
def test_his_request_for_a_telegram_is_heard(words):
    assert OT.asked(words) is True


@pytest.mark.parametrize("words", [
    "Why didn't the Telegram alert fire?", "Did you send it to Telegram?", "Don't send this to Telegram",
    "Is Telegram down?", 'He wrote "send it to my telegram" in the log', "send this to MC", "I got your telegram", "",
    "> send it to my telegram",
])
def test_words_that_do_not_ask_are_not_a_request(words):
    assert OT.asked(words) is False


# ── the text: plain, capped, never cut ──
def test_text_over_the_cap_is_refused_never_cut():
    assert OT.clean("x" * OT.TEXT_MAX) == ("x" * OT.TEXT_MAX, None)
    assert OT.clean("x" * (OT.TEXT_MAX + 1)) == (None, "too_long")
    assert OT.clean("  \n ") == (None, "empty")
    assert OT.clean("a​b\x07c\n- d\te") == ("abc\n- d\te", None)


# ── where it goes: staging never reaches the phone unless asked ──
@pytest.mark.parametrize("env, expected", [
    ({"MINIMOI_ROLE": "production"}, "phone"), ({"MINIMOI_ROLE": "standby"}, "file"), ({}, "file"),
    ({"MINIMOI_ROLE": "standby", OT.MODE_VAR: "phone"}, "phone"),
    ({"MINIMOI_ROLE": "production", OT.MODE_VAR: "file"}, "file"), ({"MINIMOI_ROLE": "standby", OT.MODE_VAR: "x"}, "file"),
])
def test_only_production_or_a_chosen_phone_test_reaches_the_phone(env, expected):
    assert OT.mode(env) == expected


def test_the_recipient_is_only_the_owner_chat_from_host_config():
    assert OT.owner_chat_id({"TELEGRAM_CHAT_ID": str(OWNER)}) == OWNER
    assert OT.owner_chat_id({"TELEGRAM_CHAT_ID": "-100123"}) is None        # a group or channel is never a recipient
    assert OT.owner_chat_id({}) is None


class Api:
    def __init__(self, answer=None, error=None):
        self.calls, self.answer, self.error = [], answer, error

    def __call__(self, url, *, json, timeout, allow_redirects):
        self.calls.append((url, json))
        if self.error:
            raise self.error
        status, body = self.answer or (200, {"ok": True, "result": {"message_id": 77}})
        return SimpleNamespace(status_code=status, json=lambda: body)


def phone(api, chat=OWNER, token="T0K"):
    return OT.OwnerTelegram(partner="cos", mode="phone", token=lambda: token, chat_id=chat, post=api)


def test_a_phone_send_is_plain_text_to_his_chat_with_a_receipt():
    api = Api()
    out = phone(api).send("1. milk\n2. bread")
    assert out["state"] == "sent" and out["message_id"] == 77 and out["message"] == OT.SENT
    url, body = api.calls[0]
    assert url.endswith("/botT0K/sendMessage") and body == {"chat_id": OWNER, "text": "1. milk\n2. bread",
                                                            "disable_web_page_preview": True}


@pytest.mark.parametrize("api, state, code", [
    (Api(answer=(400, {"ok": False, "description": "chat not found"})), "refused", "telegram_refused"),
    (Api(error=requests.ConnectTimeout("no route")), "refused", "telegram_unreachable"),
    (Api(error=requests.ReadTimeout("late")), "unknown", "unknown"),
    (Api(answer=(502, {})), "unknown", "unknown"),
])
def test_failures_say_not_sent_or_not_confirmed(api, state, code):
    out = phone(api).send("hello")
    assert (out["state"], out["code"]) == (state, code) and out["message"]


def test_no_token_or_no_chat_is_not_set_up_and_nothing_goes():
    api = Api()
    assert phone(api, token="").send("hi")["code"] == "not_set_up"
    assert phone(api, chat=None).send("hi")["code"] == "not_set_up"
    assert not api.calls


def test_staging_writes_the_test_file_and_says_so(tmp_path):
    path = tmp_path / "tg" / "outbox.jsonl"
    sender = OT.from_environ({"MINIMOI_ROLE": "standby", OT.FILE_VAR: str(path), "TELEGRAM_CHAT_ID": str(OWNER)}, partner="cos")
    out = sender.send("the list", ref="cos:t1")
    assert out["state"] == "sent" and out["where"] == "file" and "test file" in out["message"]
    row = json.loads(path.read_text().splitlines()[-1])
    assert (row["partner"], row["to"], row["text"], row["ref"]) == ("cos", "owner", "the list", "cos:t1")


# ── Chief of Staff's bound tool ──
class Sender:
    def __init__(self, out=None, error=None):
        self.sent, self.out, self.error = [], out, error

    def send(self, text, *, ref=""):
        self.sent.append((text, ref))
        if self.error:
            raise self.error
        return self.out or OT.outcome("sent", "sent", where="phone", message_id=5, chars=len(text))


class Rig:
    def __init__(self, tmp_path, sender=None):
        self.bindings = BindingStore(tmp_path / "b" / "b.sqlite3", "dev")
        self.bindings.start_epoch("e1")
        self.bindings.register_instance("a" * 32)
        self.history = History(tmp_path / "h", "dev")
        self.cid = self.history.ensure_default()["conversation_id"]
        self.sender = sender or Sender()
        self.tool = CosTelegramSend(bindings=self.bindings, history=self.history, sender=self.sender)

    def turn(self, text, tid):
        turn, _ = self.history.begin({"schema": "minimoi.cos.send/1", "conversation_id": self.cid,
                                      "turn_id": "t-" + tid * 32, "text": text, "channel": "web"})
        return turn

    def bound(self, text, *, tid="2", origin="owner", scope="owner"):
        if origin == "service:telegram":
            self.bindings.record("tg-" + tid, principal="robert", origin=origin, scope="owner", audience="owner",
                                 agent_entry="cos-agent-a", session_user="cos-confer:" + "0" * 32, lifetime_s=600,
                                 owner_words=text)
            return Binding("tg-" + tid, "dev", "robert", origin, "owner", "owner", None, "r", "cos-agent-a")
        t = self.turn(text, tid)
        return Binding("turn-" + tid, "dev", "robert", origin, scope, "owner", None, "r", "cos-agent-a",
                       source_ref={"conversation_id": self.cid, "turn_id": t["turn_id"]})


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_her_tool_sends_his_list_once_with_a_receipt(rig):
    binding = rig.bound(ASK)
    first = rig.tool.serve(binding, "send", {"text": "1. milk\n2. bread"})
    again = rig.tool.serve(binding, "send", {"text": "1. milk\n2. bread"})
    assert first["status"] == "sent" and first["body"]["message"] == OT.SENT
    assert again["status"] == "refused" and again["body"]["code"] == "already_sent"
    assert rig.sender.sent == [("1. milk\n2. bread", "cos:turn-2")]
    assert rig.bindings.delivery(delivery_id("dev", "turn-2"))["state"] == "sent"


def test_without_his_request_nothing_is_sent(rig):
    out = rig.tool.serve(rig.bound("What's on my list for today?"), "send", {"text": "the list"})
    assert out["status"] == "refused" and out["body"]["code"] == "not_asked" and not rig.sender.sent


def test_too_long_is_refused_before_anything_is_claimed(rig):
    binding = rig.bound(ASK)
    out = rig.tool.serve(binding, "send", {"text": "x" * (OT.TEXT_MAX + 1)})
    assert out["body"]["code"] == "too_long" and not rig.sender.sent
    assert rig.tool.serve(binding, "send", {"text": "short"})["status"] == "sent"


def test_it_works_from_her_telegram_bot_too(rig):
    assert rig.tool.serve(rig.bound(ASK, origin="service:telegram"), "send", {"text": "x"})["status"] == "sent"


@pytest.mark.parametrize("binding", [
    Binding("m", "dev", "robert", "meeting", "meeting", "room", None, "r", "cos-meeting"),
    Binding("x", "dev", "robert", "service:mc", "owner", "owner", None, "r", "cos-agent-a"),
])
def test_a_meeting_or_a_turn_mc_relayed_is_refused(rig, binding):
    assert rig.tool.serve(binding, "send", {"text": "x"})["status"] == "refused" and not rig.sender.sent


def test_the_model_cannot_name_a_recipient(rig):
    out = rig.tool.serve(rig.bound(ASK), "send", {"text": "x", "chat_id": 1})
    assert out["status"] == "refused" and not rig.sender.sent


def test_an_unknown_outcome_is_never_sent_again(tmp_path):
    rig = Rig(tmp_path, Sender(error=RuntimeError("boom")))
    binding = rig.bound(ASK)
    assert rig.tool.serve(binding, "send", {"text": "x"})["status"] == "unknown"
    assert rig.tool.serve(binding, "send", {"text": "x"})["status"] == "unknown" and len(rig.sender.sent) == 1


def test_a_draft_turn_may_not_send():
    assert draft.cos_blocked("cos_send_telegram", "send") is True
    assert ("cos_send_telegram", "send") in draft.cos_acting()


def test_through_the_bound_listener_with_the_receipt_line(rig, tmp_path):
    token = "t" * 40
    h = {"Authorization": "Bearer " + token, "X-CoS-Session": "agent:cos-agent-a:openai-user:cos-confer:" + "0" * 32,
         "X-CoS-Agent": "cos-agent-a", "X-CoS-Run": "chatcmpl_00000000-0000-0000-0000-000000000001",
         "X-CoS-Tool-Call": "call-1", "X-CoS-Instance": "a" * 32}
    digest = hashlib.sha256(token.encode()).hexdigest()
    writer = StoreWriter(tmp_path / "store2", "dev")
    body = {"arguments": {"operation": "send", "text": "1. milk"}}
    off = tools_app(bindings=rig.bindings, writer=writer, token_sha256=digest, wait_s=0).test_client()
    assert off.post("/internal/cos/v1/tools/cos_send_telegram", json=body, headers=h).json["code"] == "tool_unavailable"
    turn = rig.turn(ASK, "3")
    rig.bindings.record("turn-3", principal="robert", origin="owner", scope="owner", audience="o",
                        agent_entry="cos-agent-a", session_user="cos-confer:" + "0" * 32, lifetime_s=600,
                        source_ref={"conversation_id": rig.cid, "turn_id": turn["turn_id"]})
    assert rig.bindings.attach_run("turn-3", h["X-CoS-Run"])
    on = tools_app(bindings=rig.bindings, writer=writer, token_sha256=digest, wait_s=0,
                   telegram_send=rig.tool).test_client()
    out = on.post("/internal/cos/v1/tools/cos_send_telegram", json=body, headers=h).json
    assert (out["status"], out["code"]) == ("done", "sent") and out["message"].startswith(OT.SENT)
    assert rig.sender.sent == [("1. milk", "cos:turn-3")]
