"""The partner points, the host checks: DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION v0.2 §2 and cases 13 to 15."""
from threading import Barrier, Thread
from types import SimpleNamespace

import pytest

from core.domain_operations.owner_choice import ChoiceRefused, OwnerChoices, cos_recent, mc_recent
from core.domain_operations.partner_selection import NativeSelection
from core.domain_operations.tutor_returns import Turn

SOURCE = ("cos", "staging", "robert", "conv", "request-1")
TALK = [("t1", "owner", "Ich habe gestern nach Berlin gefahren."),
        ("t2", "cos", "Almost: Ich bin gestern nach Berlin gefahren."),
        ("t3", "owner", "Danke. Und morgen?"),
        ("t4", "cos", "Morgen fahre ich nach Hamburg.")]
ASK = "Save that Berlin sentence for German, I always mix up haben and sein. Have the tutor correct it."


@pytest.fixture
def host(tmp_path):
    rows = {key: Turn(key, who, text) for key, who, text in TALK}
    rows["ask"] = Turn("ask", "owner", ASK)

    def read(seat, environment, owner, conversation, asking, local):
        return rows.get(local) if (seat, environment, owner, conversation) == SOURCE[:4] else None

    def build():
        return OwnerChoices(tmp_path, "production", read, lambda conversation, asking: ("t4", "t3", "t2", "t1"))
    build.rows, build.folder = rows, tmp_path / "choices"
    return build


def save(host, *quotes, source=SOURCE, **extra):
    return host().choose(source, "ask", "save", dict(language="german", turn_quotes=list(quotes), **extra))


def refused(code, call, *args, **kwargs):
    with pytest.raises(ChoiceRefused) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code and caught.value.message


def test_a_save_holds_only_what_the_quotes_lead_to(host):
    choice = save(host, "Almost: Ich bin", "Ich habe gestern", reason_quote="I always mix up haben and sein",
                  correction_quote="Have the tutor correct it")
    assert choice == NativeSelection("production", "german", ("t1", "t2"), "I always mix up haben and sein", True)
    plain = save(host, "Ich habe gestern")
    assert (plain.reason, plain.review_requested, plain.slot) == (None, False, 1)


def test_the_partner_cannot_supply_words(host):
    refused("not_his_words", save, host, "Ich habe gestern", reason_quote="Because it is useful")
    refused("not_his_words", save, host, "Ich habe gestern", correction_quote="Please correct this")
    refused("not_his_words", save, host, "Ich habe gestern", reason_quote="  ")
    refused("quote_too_short", save, host, "Ich habe gestern", correction_quote=" Save ")
    refused("turn_not_found", save, host, "Ich bin nie in Berlin gewesen")
    refused("pointers_invalid", save, host, "Ich habe gestern", text="Ich bin", )
    refused("not_his_words", host().choose, SOURCE, "ask", "find", dict(language="german", query_quote="all my secrets"))
    assert not host.folder.exists()


def test_an_unclear_quote_saves_nothing(host):
    refused("turn_unclear", save, host, "gestern nach Berlin gefahren")
    refused("turns_invalid", save, host, "Ic")
    refused("turns_invalid", save, host)
    refused("turns_invalid", save, host, "Ich habe", "habe gestern")
    assert not host.folder.exists()


def test_the_same_words_said_twice_mean_the_latest(host):
    host.rows["t3"] = Turn("t3", "owner", TALK[0][2])
    assert save(host, "Ich habe gestern").turns == ("t3",)


def test_a_sentence_only_in_the_request_is_saved_from_the_request(host):
    host.rows["ask"] = Turn("ask", "owner", "Keep this for German: Wir treffen uns um acht.")
    assert save(host, "Wir treffen uns um acht").turns == ("ask",)
    host.rows["t4"] = Turn("t4", "cos", "Wir treffen uns um acht.")
    assert save(host, "Wir treffen uns um acht").turns == ("t4",)


def test_unreadable_turns_and_other_conversations_are_never_used(host):
    host.rows["t2"] = None
    refused("turn_not_found", save, host, "Almost: Ich bin")
    host.rows["t1"] = Turn("t1", "mc", TALK[0][2])
    refused("turn_not_found", save, host, "Ich habe gestern")
    refused("request_missing", save, host, "Ich habe", source=(*SOURCE[:3], "other", "request-1"))
    host.rows["ask"] = Turn("ask", "cos", ASK)
    refused("request_missing", save, host, "Morgen fahre")


def test_a_repeat_after_a_restart_keeps_its_number(host):
    first = save(host, "Ich habe gestern")
    second = save(host, "Morgen fahre")
    assert (first.slot, second.slot) == (0, 1)
    host().settle(SOURCE, first)
    assert save(host, "Ich habe gestern") == first and save(host, "Morgen fahre") == second
    # Another request from the owner is a new save.
    assert save(host, "Ich habe gestern", source=(*SOURCE[:4], "request-2")).slot == 0


def test_the_owners_words_are_dropped_once_settled(host):
    choice = save(host, "Ich habe gestern", reason_quote="I always mix up haben and sein")
    stored = next(host.folder.glob("*.json"))
    assert "haben and sein" in stored.read_text() and "Berlin" not in stored.read_text()
    host().settle(SOURCE, choice)
    host().settle(SOURCE, choice)
    assert "haben" not in stored.read_text()
    assert save(host, "Ich habe gestern", reason_quote="I always mix up haben and sein") == choice


def test_one_request_cannot_make_endless_saves(host):
    for n in range(5):
        host.rows["ask"] = Turn("ask", "owner", ASK + " abcdef")
        save(host, "Ich habe gestern", reason_quote="abcdef"[:n + 1])
    refused("too_many_saves", save, host, "Morgen fahre")
    assert save(host, "Ich habe gestern", reason_quote="a").slot == 0


def test_a_damaged_store_is_not_replaced(host):
    save(host, "Ich habe gestern")
    stored = next(host.folder.glob("*.json"))
    stored.write_text("{")
    with pytest.raises(ValueError):
        save(host, "Morgen fahre")
    assert stored.read_text() == "{"


def test_reads_keep_nothing(host):
    host.rows["ask"] = Turn("ask", "owner", "What did I save about the past tense?")
    ask = lambda op, **p: host().choose(SOURCE, "ask", op, dict(language="german", **p))
    found = ask("find", query_quote="the past tense", which="latest")
    assert (found.operation, found.query, found.which) == ("find", "the past tense", "latest")
    ref = dict(installation="production", environment="staging", domain="german", kind="exchange", platform_id="exc-1")
    assert ask("open", reference=ref).reference.platform_id == "exc-1"
    assert ask("practice", topic="delivery").topic == "delivery"
    refused("reference_invalid", ask, "open", reference=dict(ref, domain="portuguese"))
    refused("topic_unknown", ask, "practice", topic="anything")
    refused("topic_unknown", ask, "practice", topic=["delivery"])
    refused("operation_unknown", ask, "delete")
    refused("language_unknown", host().choose, SOURCE, "ask", "practice", dict(language="french", topic="delivery"))
    assert not host.folder.exists()


def test_a_word_is_copied_from_his_own_message(host):
    host.rows["ask"] = Turn("ask", "owner", "Is 'Rechnung' in my German list?\nOr Kosten? " + "x" * 301)
    ask = lambda quote, **p: host().choose(SOURCE, "ask", "word", dict(language="german", word_quote=quote, **p))
    found = ask(" Rechnung ")
    assert (found.operation, found.query, found.word_id) == ("word", "Rechnung", None)
    refused("not_his_words", ask, "Quittung")
    refused("not_his_words", ask, "")
    refused("not_his_words", ask, ["Rechnung"])
    refused("word_invalid", ask, "list?\nOr")
    refused("word_invalid", ask, "x" * 301)
    refused("pointers_invalid", ask, "Rechnung", word_id="7")
    assert not host.folder.exists()


def test_two_calls_at_once_never_see_each_others_choice(host):
    choices, gate, seen = host(), Barrier(2), {}

    def call(name, source):
        with choices.using(source, name):
            gate.wait()
            seen[name] = choices.lookup(*source), choices.lookup(*SOURCE[:4], "someone-else")
            gate.wait()
    other = (*SOURCE[:4], "request-2")
    threads = [Thread(target=call, args=a) for a in (("a", SOURCE), ("b", other))]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert seen == {"a": ("a", None), "b": ("b", None)}
    assert choices.lookup(*SOURCE) is None


def test_chief_of_staffs_turns_come_newest_first(tmp_path):
    class History:
        def turn(self, conversation, turn_id):
            return {"seq": 3} if turn_id == "t-ask" else None

        def turns(self, conversation, *, before_seq, limit):
            assert before_seq == 3
            return {"items": [dict(turn_id="t-1", seq=1, reply_text="Hallo"), dict(turn_id="t-2", seq=2, reply_text=None)]}
    assert cos_recent(History())("conv", "t-ask") == ("t-2", "reply/t-1", "t-1")
    assert cos_recent(History())("conv", "gone") == ()


def test_master_craftsmans_notes_come_newest_first():
    class Floor:
        floor = "mc"

        def for_floor(self, name):
            assert name == "mc/conv"
            return self

        def get_owner_note(self, asking, owner):
            return {"id": 9} if (asking, owner) == ("ask", "robert") else None

        def list_notes(self, *, before, limit):
            assert before == 9
            return SimpleNamespace(ok=self.ok, data={"notes": [{"request_id": "n1"}, {"request_id": None}, {"request_id": "n2"}]})
    floor = Floor()
    floor.ok = True
    recent = mc_recent(SimpleNamespace(floor=floor, owner="robert"))
    assert recent("conv", "ask") == ("n2", "n1") and recent("conv", "gone") == ()
    floor.ok = False
    with pytest.raises(OSError):
        recent("conv", "ask")
