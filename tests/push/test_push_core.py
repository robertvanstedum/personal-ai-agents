"""core/push (#787): the subscription store, the VAPID key file, the payload and the caps."""
from __future__ import annotations

import json
import logging
import os
import stat

import pytest

from core.push import sender as snd
from core.push.files import Folder
from core.push.service import PushService
from core.push.settings import DAILY_CEILING, Settings
from core.push.store import NAME, Refused, SubscriptionStore, endpoint_hash
from core.push.vapid import KeyRefused, load_key
from push_fakes import BASE, Clock, make_key, settings_for, subscription
from push_fakes import clock, fake, keyed, service

PYTEST_FIXTURES = (clock, fake, keyed, service)


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# ---- the store ---------------------------------------------------------------------------------------------------

def test_store_file_is_0600_and_a_resubscribe_replaces_the_entry(tmp_path):
    store = SubscriptionStore(Folder(tmp_path / "push"))
    sid, new = store.upsert("robert", subscription(1), 100.0, device="phone-0001")
    assert new and len(sid) == 16
    assert _mode(tmp_path / "push" / NAME) == 0o600
    again, new = store.upsert("robert", subscription(1), 200.0, device="phone-0001")
    assert again == sid and not new and store.count() == 1
    # The same device with a rotated endpoint replaces its old entry, never adds one beside it.
    store.upsert("robert", subscription(2), 300.0, device="phone-0001")
    entries = store.entries()
    assert list(entries) == [endpoint_hash(subscription(2)["endpoint"])]
    # Another device is its own entry.
    store.upsert("robert", subscription(3), 400.0, device="ipad-00001")
    assert store.count() == 2
    assert _mode(tmp_path / "push" / NAME) == 0o600


def test_store_prunes_on_404_410_and_after_five_failures(tmp_path):
    store = SubscriptionStore(Folder(tmp_path / "push"))
    for n in (1, 2, 3, 4):
        store.upsert("robert", subscription(n), 1.0)
    h = {n: endpoint_hash(subscription(n)["endpoint"]) for n in (1, 2, 3, 4)}
    assert store.record({h[1]: 404, h[2]: 410, h[3]: 500, h[4]: 201}, 2.0) == 2
    assert set(store.entries()) == {h[3], h[4]}
    assert store.entries()[h[3]]["failures"] == 0                      # a 500 is the push service's, not the device's
    for _ in range(4):
        store.record({h[3]: 400}, 3.0)
    # Busy, down, our own network or our own encryption step never count against the device.
    store.record({h[3]: 429, h[4]: "seal_failed"}, 3.5)
    store.record({h[3]: "http_failed:Timeout", h[4]: 503}, 3.6)
    assert store.entries()[h[3]]["failures"] == 4 and store.entries()[h[3]]["last_code"] == "http_failed:Timeout"
    store.record({h[3]: 403}, 4.0)                                      # the fifth refusal in a row
    assert set(store.entries()) == {h[4]}
    store.record({h[4]: 400}, 5.0)
    store.record({h[4]: 201}, 6.0)                       # a success resets the run of failures
    assert store.entries()[h[4]]["failures"] == 0 and store.entries()[h[4]]["last_ok_at"] == 6.0


def test_store_refuses_a_non_push_endpoint_and_bad_keys(tmp_path):
    store = SubscriptionStore(Folder(tmp_path / "push"))
    for bad in (subscription(1, host="evil.example.com"), dict(subscription(1), endpoint="http://web.push.apple.com/x"),
                dict(subscription(1), endpoint="https://web.push.apple.com:8443/x"),
                dict(subscription(1), keys={"p256dh": "abc", "auth": "def"}), "not a dict"):
        with pytest.raises(Refused):
            store.upsert("robert", bad, 1.0)
    with pytest.raises(Refused):
        store.upsert("robert", subscription(1), 1.0, device="no spaces allowed")
    assert not (tmp_path / "push" / NAME).exists()
    store.upsert("robert", subscription(1, host="fcm.googleapis.com"), 1.0)      # desktop Chrome, for the first test


def test_unsubscribe_by_endpoint_or_device_only_the_users_own(tmp_path):
    store = SubscriptionStore(Folder(tmp_path / "push"))
    store.upsert("robert", subscription(1), 1.0, device="phone-0001")
    store.upsert("robert", subscription(2), 1.0)
    assert store.remove("someone", endpoint=subscription(1)["endpoint"]) == 0
    assert store.remove("robert", device="phone-0001") == 1
    assert store.remove("robert", endpoint=subscription(2)["endpoint"]) == 1
    assert store.count() == 0


def test_status_never_shows_an_endpoint_or_keys(service):
    service.store.upsert("robert", subscription(1), 1.0)
    shown = json.dumps(service.status())
    sub = subscription(1)
    assert sub["endpoint"] not in shown and "QG0001" not in shown
    assert sub["keys"]["p256dh"] not in shown and sub["keys"]["auth"] not in shown
    assert service.status()["devices"] == 1 and service.status()["key"] == "ok"


# ---- the key file -----------------------------------------------------------------------------------------------

def test_a_key_file_others_can_read_is_refused(tmp_path):
    for mode in (0o640, 0o604, 0o644):
        path, public = make_key(tmp_path / f"k{mode:o}", mode=mode)
        with pytest.raises(KeyRefused) as err:
            load_key(Settings(enabled=True, key_file=str(path), public_key=public))
        assert err.value.code == "key_file_permissions"


def test_key_loader_checks_the_public_key_and_the_contact(tmp_path):
    path, public = make_key(tmp_path / "a")
    _, other = make_key(tmp_path / "b")
    assert load_key(Settings(enabled=True, key_file=str(path), public_key=public)).public == public
    cases = {"public_key_mismatch": Settings(enabled=True, key_file=str(path), public_key=other),
             "public_key_unset": Settings(enabled=True, key_file=str(path)),
             "key_file_missing": Settings(enabled=True, key_file=str(tmp_path / "none.pem"), public_key=public),
             "key_file_unset": Settings(enabled=True, public_key=public),
             "contact_not_role_address": Settings.from_environ(
                 {"MINIMOI_PUSH": "on", "MINIMOI_PUSH_VAPID_KEY_FILE": str(path), "MINIMOI_PUSH_VAPID_PUBLIC": public,
                  "MINIMOI_PUSH_CONTACT": "mailto:someone@example.com"})}
    for code, settings in cases.items():
        with pytest.raises(KeyRefused) as err:
            load_key(settings)
        assert err.value.code == code
    garbage = tmp_path / "garbage.pem"
    garbage.write_text("not a key")
    os.chmod(garbage, 0o600)
    with pytest.raises(KeyRefused) as err:
        load_key(Settings(enabled=True, key_file=str(garbage), public_key=public))
    assert err.value.code == "key_invalid"


def test_settings_default_contact_is_the_no_reply_role_address():
    s = Settings.from_environ({})
    assert not s.enabled and s.contact == "mailto:no-reply@minimoi.ai" and s.contact_ok
    assert Settings.from_environ({"MINIMOI_PUSH": "on"}).enabled
    assert not Settings.from_environ({"MINIMOI_PUSH": "1"}).enabled            # only the word "on" turns it on


# ---- the payload ------------------------------------------------------------------------------------------------

def test_payload_is_declarative_web_push_with_no_message_text(service, fake):
    service.store.upsert("robert", subscription(1), 1.0)
    assert service.raise_message("master_craftsman", "c-0123456789ab", "floor-77") == "sent"
    (message,) = fake.payloads
    assert message == {"web_push": 8030, "notification": {
        "title": "Master Craftsman", "body": "New message", "lang": "en", "dir": "ltr", "silent": False,
        "navigate": f"{BASE}/guild-next/guild/build?c=c-0123456789ab"}}
    (_, data, headers, contact) = fake.sealed[0]
    assert headers["TTL"] == "3600" and headers["Urgency"] == "normal" and headers["Topic"] == "mastercraftsman"
    assert contact == "mailto:no-reply@minimoi.ai"
    assert len(data) < 4096


def test_payload_badge_is_optional_and_numeric():
    assert "app_badge" not in snd.payload("Chief of Staff", BASE + "/app/cos/")["notification"]
    assert snd.payload("Chief of Staff", BASE + "/app/cos/", app_badge=3)["notification"]["app_badge"] == 3


def test_chief_of_staff_push_uses_her_title_topic_and_link(service, fake):
    service.store.upsert("robert", subscription(1), 1.0)
    assert service.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-" + "a" * 32) == "sent"
    message = fake.payloads[0]["notification"]
    assert message["title"] == "Chief of Staff" and message["navigate"] == f"{BASE}/app/cos/?c=cosc-0123456789abcdef"
    assert fake.sealed[0][2]["Topic"] == "chiefofstaff"


def test_send_logs_counts_only(service, fake, caplog):
    service.store.upsert("robert", subscription(1), 1.0)
    fake.status[subscription(1)["endpoint"]] = 410
    with caplog.at_level(logging.DEBUG):
        service.raise_message("master_craftsman", "shop-floor-thread", "floor-1")
    assert subscription(1)["endpoint"] not in caplog.text and "QG0001" not in caplog.text
    assert service.store.count() == 0                                     # 410 forgot the device
    assert service.status()["last_error"] == "410"


# ---- the caps ---------------------------------------------------------------------------------------------------

def test_each_message_is_pushed_once(service, fake, clock):
    service.store.upsert("robert", subscription(1), 1.0)
    assert service.raise_message("master_craftsman", "shop-floor-thread", "floor-1") == "sent"
    clock.advance(60)
    assert service.raise_message("master_craftsman", "shop-floor-thread", "floor-1") == "duplicate"
    assert len(fake.posted) == 1


def test_messages_within_20_seconds_join_the_next_push(service, fake, clock):
    service.store.upsert("robert", subscription(1), 1.0)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-1") == "sent"
    clock.advance(5)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-2") == "joined"
    clock.advance(5)
    assert service.raise_message("master_craftsman", "c-bbbbbbbbbbbb", "floor-3") == "joined"
    assert service.raise_message("master_craftsman", "c-bbbbbbbbbbbb", "floor-3") == "duplicate"
    # The other partner has its own window.
    assert service.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-1") == "sent"
    assert service.flush() == {}                                           # not yet 20 s since the last push
    assert len(fake.posted) == 2
    clock.advance(10.5)
    assert service.flush() == {"master_craftsman": "sent"}
    assert len(fake.posted) == 3
    assert fake.payloads[-1]["notification"]["navigate"].endswith("?c=c-bbbbbbbbbbbb")       # the newest message's chat
    assert service.flush() == {}
    clock.advance(30)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-2") == "duplicate"   # joined counts as pushed


def test_daily_ceiling(tmp_path, keyed, fake):
    clock = Clock()
    svc = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post)
    svc.store.upsert("robert", subscription(1), 1.0)
    for n in range(DAILY_CEILING):
        assert svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", f"t-{n}") == "sent"
        clock.advance(21)
    assert svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-over") == "ceiling"
    assert len(fake.posted) == DAILY_CEILING
    assert svc.status()["sent_today"] == DAILY_CEILING
    clock.advance(24 * 3600)                                               # the next day counts afresh
    assert svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-next-day") == "sent"


def test_no_push_while_the_owner_has_that_chat_visible(service, fake, clock):
    service.store.upsert("robert", subscription(1), 1.0)
    service.seen("master_craftsman", "c-aaaaaaaaaaaa")
    clock.advance(44)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-1") == "visible"
    assert service.raise_message("master_craftsman", "c-bbbbbbbbbbbb", "floor-2") == "sent"      # another chat pushes
    clock.advance(25)                                                      # 69 s after the report: no longer visible
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-3") == "sent"
    # A joined push for a chat the owner opened meanwhile is dropped.
    clock.advance(5)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-4") == "joined"
    service.seen("master_craftsman", "c-aaaaaaaaaaaa")
    clock.advance(20)
    assert service.flush() == {"master_craftsman": "visible"}
    # The page saying it is hidden ends the suppression at once.
    service.seen("master_craftsman", "c-aaaaaaaaaaaa", visible=False)
    clock.advance(21)
    assert service.raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-5") == "sent"
    assert len(fake.posted) == 3


def test_no_devices_and_a_missing_key_never_raise(tmp_path, keyed, fake, clock):
    svc = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post)
    assert svc.raise_message("master_craftsman", "shop-floor-thread", "floor-1") == "no_devices"
    gone = PushService(settings_for(tmp_path, keyed, key_file=str(tmp_path / "none.pem")), clock=clock,
                       seal=fake.seal, post=fake.post)
    gone.store.upsert("robert", subscription(1), 1.0)
    assert gone.raise_message("master_craftsman", "shop-floor-thread", "floor-2") == "key_unavailable:key_file_missing"
    assert gone.status()["key"] == "key_file_missing"
    fake.status[subscription(1)["endpoint"]] = ConnectionError("down")
    assert svc.store.upsert("robert", subscription(1), 1.0)
    assert svc.raise_message("master_craftsman", "shop-floor-thread", "floor-3") == "failed"
    assert svc.status()["last_error"] == "http_failed:ConnectionError"
    assert fake.posted == [subscription(1)["endpoint"]]


def test_a_malformed_call_is_refused(service):
    for args in (("grok", "c-1", "m-1"), ("master_craftsman", "", "m-1"), ("master_craftsman", "c 1", "m-1"),
                 ("chief_of_staff", "c-1", "x" * 200)):
        with pytest.raises(ValueError):
            service.raise_message(*args)


def test_the_caps_survive_a_restart(tmp_path, keyed, fake, clock):
    first = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post)
    first.store.upsert("robert", subscription(1), 1.0)
    assert first.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-1") == "sent"
    second = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post)
    assert second.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-1") == "duplicate"
    assert second.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-2") == "joined"
    assert _mode(tmp_path / "push" / "push_state.json") == 0o600


def test_test_notification_goes_to_every_device(service, fake):
    service.store.upsert("robert", subscription(1), 1.0)
    service.store.upsert("robert", subscription(2), 1.0)
    assert service.test() == "sent"
    assert len(fake.posted) == 2
    assert fake.payloads[0]["notification"]["title"] == "mini-moi"
    assert fake.sealed[0][2]["Topic"] == "minimoitest"


def test_two_raises_at_once_never_push_twice(tmp_path, keyed, fake, clock):
    """Chief of Staff's door is threaded: a raise that arrives while another push for the same partner is being sent
    (here, from inside the first send's key load) joins the next push, and the same message again is a duplicate."""
    nested = []

    def key_loader(settings):
        if not nested:
            nested.append(svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-1"))   # the same message
            nested.append(svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-2"))   # another one
        return load_key(settings)

    svc = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post, key_loader=key_loader)
    svc.store.upsert("robert", subscription(1), 1.0)
    assert svc.raise_message("chief_of_staff", "cosc-0123456789abcdef", "t-1") == "sent"
    assert nested == ["duplicate", "joined"]
    assert len(fake.posted) == 1
    assert svc.flush() == {}                                   # the joined one waits out the 20 s window
    clock.advance(21)
    assert svc.flush() == {"chief_of_staff": "sent"}
    assert len(fake.posted) == 2


def test_a_push_without_devices_opens_no_window(tmp_path, keyed, fake, clock):
    svc = PushService(settings_for(tmp_path, keyed), clock=clock, seal=fake.seal, post=fake.post)
    assert svc.raise_message("master_craftsman", "shop-floor-thread", "floor-1") == "no_devices"
    svc.store.upsert("robert", subscription(1), 1.0)
    assert svc.raise_message("master_craftsman", "shop-floor-thread", "floor-2") == "sent"


def test_every_topic_is_letters_and_digits_only():
    # #790: Apple's push service refuses "-" in a Topic (400 BadWebPushTopic), so no push reached an iPhone.
    assert set(snd.TOPICS) == {"master_craftsman", "chief_of_staff", "test"}
    for partner, topic in snd.TOPICS.items():
        assert snd.TOPIC_RE.match(topic), (partner, topic)
        assert snd.headers_for(topic)["Topic"] == topic
