"""The id maker: make, read back, store, refusals, thread show, T- and IF- read only."""
import uuid

import pytest

from core.platform_ids import IdRefused, from_uuid, make, parse, read, show_thread, to_uuid


MAKEABLE = ("lib", "sav", "itm", "exc", "cnv", "trn", "act", "cmt", "rem", "his", "rcp", "hlt", "dep", "tst")


@pytest.mark.parametrize("kind", MAKEABLE)
def test_every_listed_kind_is_made_read_and_stored(kind):
    made = make(kind)
    parsed = parse(made)
    assert parsed.kind == kind and parsed.hex == made.split("-", 1)[1]
    assert parsed.code + parsed.hex == made
    stored = to_uuid(made)
    assert from_uuid(kind, stored) == made
    assert from_uuid(kind + "-", stored) == made


def test_thr_is_not_made_and_an_existing_id_is_shown():
    with pytest.raises(IdRefused) as e:
        make("thr")
    assert e.value.code == "kind_not_made"
    existing = uuid.UUID("6f0a4c1e-5b0e-4d55-9a53-2f8f6f1d7c10")
    shown = show_thread(existing)
    assert shown == "thr-" + existing.hex
    assert parse(shown).kind == "thr"
    assert show_thread(existing.hex) == shown
    with pytest.raises(IdRefused):
        show_thread("T-6f0a4c1e")


def test_unknown_kind_is_refused():
    with pytest.raises(IdRefused) as e:
        make("src")
    assert e.value.code == "unknown_kind"
    with pytest.raises(IdRefused) as e:
        parse("src-" + "a" * 32)
    assert e.value.code == "unknown_kind"


def test_wrong_shape_is_refused():
    with pytest.raises(IdRefused) as e:
        parse("act-" + "a" * 31)
    assert e.value.code == "wrong_shape"
    with pytest.raises(IdRefused):
        parse("act" + "a" * 32)
    with pytest.raises(IdRefused):
        parse("")


def test_capitals_in_the_hex_are_refused():
    with pytest.raises(IdRefused) as e:
        parse("act-" + "A" * 32)
    assert e.value.code == "hex_not_lowercase"


def test_stored_kind_that_disagrees_is_refused():
    made = make("act")
    with pytest.raises(IdRefused) as e:
        parse(made, stored_kind="cmt")
    assert e.value.code == "kind_disagrees"
    assert parse(made, stored_kind="act").kind == "act"


def test_t_and_if_are_read_and_never_made():
    short = read("T-0a1b2c3d")
    assert short.form == "thread_short" and short.kind == "thr" and short.hex == "0a1b2c3d"
    moved = read("IF-old-row_1")
    assert moved.form == "in_flight" and moved.code == "IF-"
    with pytest.raises(IdRefused):
        make("T")
    with pytest.raises(IdRefused):
        make("IF")


def test_make_does_not_repeat():
    assert make("act") != make("act")


def test_action_log_prefix_form_is_accepted():
    made = make("act-")
    assert made.startswith("act-") and len(made) == 36
    assert parse(made).kind == "act"
