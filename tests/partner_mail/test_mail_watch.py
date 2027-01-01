"""The owner is told once when a mailbox he forwards to is not read, and the notice goes when it is read again (issue 958)."""
from types import SimpleNamespace

import pytest

from minimoi_portal import mail_watch as W
from minimoi_portal.action_waiting.service import Service
from minimoi_portal.action_waiting.settings import Settings


@pytest.fixture
def desk(tmp_path):
    service = Service(Settings.from_environ({"MINIMOI_ACTION_NOTICES": "record", "MINIMOI_ACTION_NOTICES_ENV": "dev",
                                             "MINIMOI_ACTION_NOTICES_DIR": str(tmp_path)}, base_url="https://portal.example"))
    state = {"on": True, "problem": "", "for_s": 5, "gave_up": 2}
    return service, W.Watch(service, {"cos": lambda: state}), state


def waiting(service):
    return [i for i in service.store.read()["items"].values() if i["state"] == "open"]


def test_a_long_trouble_is_told_once_in_plain_words_and_settled_when_it_is_over(desk):
    service, watch, state = desk
    watch()
    state.update(problem="sign_in_refused", for_s=W.AFTER_S - 1)
    watch()
    assert waiting(service) == []
    state.update(for_s=W.AFTER_S)
    watch(), watch()
    (item,) = waiting(service)
    assert "Google refuses the sign-in to Chief of Staff's mailbox" in item["words"] and "@" not in item["words"]
    from minimoi_portal.action_waiting import words
    assert words.headline(item) == "Chief of Staff is blocked on you" and "session" not in words.answer(item)
    service.dismiss(item["code"])
    watch()
    assert waiting(service) == []                       # dismissed: not told again for the same trouble
    state.update(problem="not_reached")
    watch()
    assert len(waiting(service)) == 1                   # another trouble
    state.update(problem="", for_s=3)
    watch()
    assert waiting(service) == []


def test_a_notice_from_before_a_restart_is_settled_too(desk):
    service, watch, state = desk
    state.update(problem="no_password", for_s=4000)
    watch()
    assert len(waiting(service)) == 1
    state.update(for_s=10)                              # the portal and the reader started again, still no password
    again = W.Watch(service, watch.readers)
    again()
    assert len(waiting(service)) == 1
    state.update(problem="")
    again()
    assert waiting(service) == []


def test_a_mail_that_was_given_up_is_told_and_an_old_one_is_not(desk):
    service, watch, state = desk
    watch()
    assert waiting(service) == []
    state.update(gave_up=3)
    watch(), watch()
    (item,) = waiting(service)
    assert "could not be put in the chat" in item["words"]


def test_a_partner_that_is_off_silent_or_failing_says_nothing_and_hides_no_other(desk):
    service, _, state = desk
    state.update(problem="not_reached", for_s=9999)

    def broken():
        raise OSError("no answer")
    W.Watch(service, {"mc": broken, "cos": lambda: state})()
    assert len(waiting(service)) == 1
    answer = lambda code, body: lambda url, **kw: SimpleNamespace(status_code=code, json=lambda: body)  # noqa: E731
    assert W.cos_status("http://cos:8769/", answer(200, {"on": False})) is None
    assert W.cos_status("http://cos:8769/", answer(503, {})) is None
    assert W.cos_status("http://cos:8769/", answer(200, {"on": True, "for_s": 1})) == {"on": True, "for_s": 1}


def test_the_portal_finds_mcs_reader_and_the_round_survives_a_failing_check(desk):
    service, _, _ = desk
    app = SimpleNamespace(extensions={"guild": {"mc_mail": SimpleNamespace(
        status=lambda: {"on": True, "problem": "no_password", "for_s": 9999, "gave_up": 0})}, "other": object()})
    assert W.attach(app, None, "http://cos") is None
    watch = W.attach(app, service, "http://cos")
    assert service.checks == [watch] and watch.readers["mc"]()["problem"] == "no_password"
    called = []
    service.checks[:] = [lambda: 1 / 0, lambda: called.append(1)]
    service.sweep()
    assert called == [1]


def test_every_sentence_passes_the_secret_filter_unchanged():
    """Staging, 31 December 2026: "No mail password is saved" reached the store as "No mail password is [credential removed]"."""
    from minimoi_portal import mail_watch
    from minimoi_portal.action_waiting import sources
    for agent, name in mail_watch.NAMES.items():
        for words in (*mail_watch.WORDS.values(), mail_watch.GAVE_UP):
            said = words.format(name=name, agent=agent, n=2)
            assert sources.scrub_words(said) == said
