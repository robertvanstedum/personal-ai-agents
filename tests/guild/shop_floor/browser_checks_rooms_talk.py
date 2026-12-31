"""The meeting page keeps its room for the talk: what is said about the agents scrolls with it (the owner, 31 December, P3-14)."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import expect

from browser_checks_b1 import (browser, server, fresh_queue, floor, rooms, _context, go, _errors, _records_fetch)  # noqa: F401

PEOPLE = (("codex", "Codex", "away", None), ("claude-code", "Claude Code", "reachable", None), ("mc", "Master Craftsman", "reachable", "mc_paused"),
          ("cos", "Chief of Staff", "reachable", None), ("grok-build", "Grok Build", "reachable", None))


def _turn(who, seq, state, disposition=None, n=0, **more):
    made = datetime.now(timezone.utc) - timedelta(seconds=20 + n)
    return {"id": f"{who}-{seq}-{state}", "addressee": who, "trigger_seq": seq, "state": state, "disposition": disposition, "attempt": 0,
            "created": made.isoformat(), "event_id": None, **more}


def _meeting(browser, server, width, height, turns):
    ctx, page = _context(browser, server, width, height)
    errors = _errors(page)
    base = f"{server['url']}/guild-next/guild/rooms"
    go(page, base)
    made = _records_fetch(page, "/v1/rooms", {"title": "Talk first", "purpose": "Synthetic", "mode": "meeting", "recording_acknowledged": True}, f"talk-{width}-{height}-{len(turns)}")
    room = made["body"]["result"]["id"]

    def answer(route):
        got = route.fetch()
        doc = got.json()
        if "participants" not in doc:                    # the page is closing: pass on what Records said
            return route.fulfill(response=got)
        doc["participants"] = [p for p in doc["participants"] if not p.get("teammate")] + [
            {"id": i, "label": label, "kind": "agent", "teammate": True, "rsvp": "accepted", "waiting": False, "available_here": True,
             "needs_proof": False, "reach": {"state": state, "held": held}} for i, label, state, held in PEOPLE]
        doc["turns"], doc["routing_notes"] = turns, []
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))
    page.route(f"**/v1/rooms/{room}/turns", answer)
    go(page, f"{base}?room={room}")
    for n in range(8):
        page.fill("[data-rm-input]", f"Message {n}: what did we build overnight, and what is left to do today?")
        page.click("[data-rm-send]")
        expect(page.locator(".rm-msg")).to_have_count(n + 1, timeout=20000)
        expect(page.locator("[data-rm-input]")).to_have_value("")
    seqs = page.locator(".rm-msg").evaluate_all("els => els.map(e => Number(e.dataset.seq))")
    return ctx, page, errors, seqs


def _shot(page, name):
    if os.environ.get("ROOMS_TALK_SHOTS"):
        page.screenshot(path=f"{os.environ['ROOMS_TALK_SHOTS']}/{name}.png")


@pytest.mark.parametrize("width,height", [(1000, 640), (1280, 720), (390, 760)])
@pytest.mark.parametrize("case", ["answering", "all-failed"])
def test_only_the_message_box_stands_under_the_talk(browser, server, rooms, width, height, case):
    turns = []
    ctx, page, errors, seqs = _meeting(browser, server, width, height, turns)
    if case == "answering":
        turns += [_turn("codex", seqs[-1], "running"), _turn("claude-code", seqs[-1], "running", n=9)]
    else:
        turns += [_turn(who, seqs[-1], "failed", "not_proven_with_this_runner", n) for n, (who, *_) in enumerate(PEOPLE)]
    page.reload()
    page.wait_for_selector("body[data-ready=true]")
    expect(page.locator("[data-rm-turns] .rm-turn")).to_have_count(len(turns))
    page.wait_for_timeout(300)
    _shot(page, f"{width}x{height}-{case}")
    box = page.evaluate("""() => { const r = s => document.querySelector(s).getBoundingClientRect();
        const main = r('.rm-main'), scroll = r('[data-rm-scroll]'), write = r('[data-rm-composer]'), last = [...document.querySelectorAll('[data-rm-turns] .rm-turn')].pop().getBoundingClientRect();
        return { main: main.height, scroll: scroll.height, gap: write.top - scroll.bottom, inside: write.bottom <= main.bottom + 1, lastSeen: last.bottom <= scroll.bottom + 1 }; }""")
    assert box["gap"] < 12 and box["inside"] and box["scroll"] > box["main"] * 0.5, box       # nothing between the talk and the message box
    assert box["lastSeen"], box                                                                # and at its end the newest notice is in sight
    page.evaluate("() => { document.querySelector('[data-rm-scroll]').scrollTop = 0; }")
    page.wait_for_timeout(100)
    seen = page.evaluate("""() => { const s = document.querySelector('[data-rm-scroll]').getBoundingClientRect(), t = document.querySelector('[data-rm-turns]').getBoundingClientRect(); return t.top < s.bottom - 1; }""")
    assert not seen, "the notices stayed in sight while the talk was scrolled"
    assert not [e for e in errors if "409" not in e]                                          # this server has no handoff ledger
    ctx.close()


def test_a_notice_that_is_over_stays_with_its_message_and_wait_stands_by_the_name(browser, server, rooms):
    turns = []
    ctx, page, errors, seqs = _meeting(browser, server, 1280, 720, turns)
    turns += [_turn("codex", seqs[2], "failed", "not_proven_with_this_runner")]
    page.reload()
    page.wait_for_selector("body[data-ready=true]")
    note = page.locator(".rm-settled")
    expect(note).to_contain_text("Codex needs a new proof first")
    note.locator("[data-rm-prove=codex]").click()                                               # the first click only asks
    expect(note.locator("[data-rm-prove=codex]")).to_have_text("Confirm: use one paid turn")
    expect(page.locator("[data-rm-turns]")).to_be_hidden()
    assert note.evaluate("e => Number(e.previousElementSibling.dataset.seq)") == seqs[2]
    note.locator("[data-rm-turn-action=continue]").click()                                      # its buttons still work there
    expect(page.locator(".rm-settled")).to_have_count(0)
    if not page.locator("[data-rm-people]").is_visible():
        page.click("[data-rm-panel-toggle]")
    expect(page.locator("[data-rm-end]")).to_be_visible()                                        # ending needs no hidden menu
    person = page.locator("[data-person=mc]")
    expect(person).to_contain_text("paused, waiting for you")
    expect(person.get_by_role("button", name="Wait Master Craftsman")).to_be_visible()
    _shot(page, "panel")
    with page.expect_request(lambda r: r.method == "POST" and "mc" in (r.url + (r.post_data or ""))):
        person.get_by_role("button", name="Wait Master Craftsman").click()
    ctx.close()
