"""Waiting messages in a real browser (issue #346 P3): the real portal and page, the real routes and the scripted
streaming relay from browser_checks_b1, and an in-memory turn ledger with the store's queue rules (the real-Postgres
rules are test_mc_turn_queue_postgres.py). Covers: Send is free while an answer runs; each message keeps its own
files; one at a time, in order; Cancel; a pause and its Continue; reload; two tabs; desktop and phone widths."""
from __future__ import annotations

import threading
import time

import pytest
from playwright.sync_api import expect

from browser_checks_b1 import (browser, server, streaming_mc, fresh_queue, floor,  # noqa: F401
                               _context, go, _script, FINISH)
from minimoi_portal.guild_ui.mc import ledger_gate
from minimoi_portal.guild_ui.mc.turn_ledger import QUEUE_MAX, Admission, Claim, _clean_outcome


class BrowserLedger:
    """The store's queue rules in memory, thread-safe (the browser's requests arrive on server threads)."""

    def __init__(self):
        self.rows, self.barrier, self.lock = [], None, threading.Lock()

    def _waiting(self, principal):
        # The store's order (turn_ledger._ORDER): Send now, a command sent first and a retry are ahead.
        ahead = lambda r: bool({"send_now", "first", "retry"} & {k for k, v in (r.get("outcome") or {}).items() if v})
        return sorted((r for r in self.rows if r["state"] == "queued" and r["principal"] == principal),
                      key=lambda r: not ahead(r))

    def _pos(self, row):
        return [r["id"] for r in self._waiting(row["principal"])].index(row["id"]) + 1

    def _same(self, kw):
        return next((r for r in self.rows if r["note_request_id"] == kw["note_request_id"]
                     or r["turn_request_id"] == kw["turn_request_id"]), None)

    def admit(self, **kw):
        with self.lock:
            if self._same(kw):
                row = self._same(kw)
                return Admission("queued" if row["state"] == "queued" else "done", entry=row,
                                 position=self._pos(row) if row["state"] == "queued" else None)
            if self.barrier:
                return Admission("paused", barrier=self.barrier)
            if any(r["state"] == "claimed" for r in self.rows):
                return Admission("busy", entry=next(r for r in self.rows if r["state"] == "claimed"))
            if self._waiting(kw["principal"]):
                return Admission("queue_pending")
            row = {"id": len(self.rows) + 1, "state": "claimed", "queued_at": None, "outcome": {}, **kw}
            self.rows.append(row)
            return Admission("claimed", entry=dict(row), claim=Claim(row["id"], "tok", 1))

    def enqueue(self, **kw):
        first = kw.pop("first", False)
        with self.lock:
            same = self._same(kw)
            if same:
                return Admission("queued", entry=same, position=self._pos(same), barrier=self.barrier)
            if len(self._waiting(kw["principal"])) >= QUEUE_MAX:
                return Admission("queue_full", barrier=self.barrier)
            row = {"id": len(self.rows) + 1, "state": "queued", "queued_at": "2026-10-19T22:00:00+00:00",
                   "claim_generation": 0, "outcome": {}, "kind": "typed", **kw}
            if first:
                row["outcome"]["first"] = True      # a platform command sent with Send now: ahead, interrupts nothing
            elif kw.get("send_now"):
                prior = next((r for r in self.rows if r["state"] == "claimed" and
                              r["conversation_id"] == kw["conversation_id"]), None)
                if prior:
                    row["outcome"].update(send_now=True, previous_id=prior["id"], previous_note=prior["note_request_id"])
            self.rows.append(row)
            return Admission("queued", entry=dict(row), position=self._pos(row), barrier=self.barrier)

    def claim_queued(self, principal, ledger_id):
        with self.lock:
            if self.barrier:
                return Admission("paused", barrier=self.barrier)
            if any(r["state"] == "claimed" for r in self.rows):
                return Admission("busy")
            row = next((r for r in self.rows if r["id"] == ledger_id and r["principal"] == principal), None)
            if row is None or row["state"] != "queued":
                return Admission("gone", entry=row)
            if self._waiting(principal)[0]["id"] != ledger_id:
                return Admission("not_next", entry=row, position=self._pos(row))
            row["state"] = "claimed"
            row["claim_generation"] += 1
            return Admission("claimed", entry=dict(row), claim=Claim(row["id"], "tok", row["claim_generation"]))

    def requeue(self, claim):
        with self.lock:
            row = self.rows[claim.ledger_id - 1]
            if row["state"] != "claimed" or not row.get("queued_at"):
                return False
            row["state"] = "queued"
            return True

    def cancel(self, principal, ledger_id):
        with self.lock:
            row = next((r for r in self.rows if r["id"] == ledger_id and r["principal"] == principal), None)
            if row is not None and row["state"] == "queued":
                row["state"] = "cancelled"
                return {"result": "cancelled", "ledger_id": ledger_id}
            return {"result": "not_queued", "ledger_id": ledger_id, "state": row["state"] if row else None}

    def retry_after(self, principal, ledger_id):
        """The store's rule (turn_ledger.retry_after): only a confirmed failure; back to waiting, first, pause lifted."""
        with self.lock:
            if not self.barrier or self.barrier["ledger_id"] != ledger_id:
                return {"result": "not_paused"}
            row = next((r for r in self.rows if r["id"] == ledger_id and r["principal"] == principal), None)
            if self.barrier["reason"] != "failed" or row is None or row["state"] != "failed":
                return {"result": "unknown_outcome", "reason": self.barrier["reason"]}
            before = row.get("outcome") or {}
            row["outcome"] = {**{k: before[k] for k in ("lines", "first") if k in before}, "retry": True,
                              "retries": int(before.get("retries") or 0) + 1}
            row["state"], row["queued_at"], self.barrier = "queued", "2026-10-19T23:00:00+00:00", None
            row.setdefault("claim_generation", 0)
            return {"result": "retrying", "ledger_id": ledger_id, "retries": row["outcome"]["retries"],
                    "message": "Retrying.", "turn_request_id": row["turn_request_id"]}

    def held(self, claim, interval_s=30):
        class Hold:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return Hold()

    def finish(self, claim, state, outcome=None):
        clean = _clean_outcome(outcome)
        with self.lock:
            row = self.rows[claim.ledger_id - 1]
            if row["state"] != "claimed":
                return False
            row["state"], row["outcome"] = state, {**row["outcome"], **(clean or {})}
            if state in ("failed", "unknown") and self.barrier is None:
                self.barrier = {"principal": row["principal"], "ledger_id": row["id"], "reason": state,
                                "created_at": "2026-10-19T22:00:00+00:00"}
            return True

    def status(self, principal, recent=10, conversation_id=None):
        with self.lock:
            mine = [dict(r) for r in self.rows if r["principal"] == principal]
            pause = dict(self.barrier) if self.barrier else None
        return {"running": next((r for r in mine if r["state"] == "claimed"), None), "pause": pause,
                "queued": [r for r in mine if r["state"] == "queued"],
                "recent": list(reversed(mine))[:recent], "released": []}

    def continue_after(self, principal, ledger_id):
        with self.lock:
            if not self.barrier or self.barrier["ledger_id"] != ledger_id:
                return {"result": "not_paused"}
            self.barrier = None
            return {"result": "continued", "ledger_id": ledger_id, "reason": "unknown", "message": "Continuing."}


@pytest.fixture
def queued(server, streaming_mc):
    ext = server["app"].extensions["guild_ui_next"]
    services = ext["services"]
    saved = (getattr(services, "turn_ledger", None), dict(ext.get("feature_environ") or {}))
    ledger = BrowserLedger()
    services.turn_ledger = ledger
    ext["feature_environ"] = {**saved[1], ledger_gate.FLAG: "1"}
    yield {"ledger": ledger, "runtime": streaming_mc["runtime"]}
    streaming_mc["runtime"].gate.set()
    services.turn_ledger = saved[0]
    ext["feature_environ"] = saved[1]


def _chat_posts(runtime):
    return [p for p in runtime.posts if p["url"].endswith("/chat/completions")]


def _say(page, text):
    page.fill("#mc-input", text)
    page.click("[data-mc-send]")


def _wait(cond, timeout=20, page=None):
    """Poll ``cond``. With ``page``, Playwright's events keep flowing meanwhile (route handlers run only then)."""
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        if page is not None:
            page.wait_for_timeout(100)
        else:
            time.sleep(0.1)
    return False


BUILD = "/guild-next/guild/build"


class _Held(list):
    """A relay script that holds before its first line until the test sets the runtime's gate (up to 60 s; the
    fixture's own WAIT gives up after 5 s). Once released, every later answer runs straight through."""

    def __init__(self, gate, items):
        super().__init__(items)
        self.gate = gate

    def __iter__(self):
        self.gate.wait(60)
        return super().__iter__()


def _held(runtime, reply="First answer."):
    runtime.script = _Held(runtime.gate, _script(reply, *FINISH))     # the first answer waits until the test lets it go


@pytest.mark.parametrize("width", [1440, 390])
def test_send_is_free_while_an_answer_runs_and_the_next_message_waits_with_its_own_files(browser, server, queued, width, tmp_path):
    runtime = queued["runtime"]
    _held(runtime)
    attachment = tmp_path / "only-first.txt"
    attachment.write_text("Synthetic source for the first message only.")
    ctx, page = _context(browser, server, width, 900)
    go(page, f"{server['url']}{BUILD}")
    expect(page.locator("[data-mc-queue-bar]")).to_be_hidden()
    page.set_input_files("[data-mc-file]", str(attachment))
    expect(page.locator('.att[data-state="ok"]')).to_have_count(1)
    _say(page, "First question, with the file")
    assert _wait(lambda: len(_chat_posts(runtime)) == 1)
    expect(page.locator("[data-mc-send]")).to_be_enabled()          # Send is free while the first answer runs
    _say(page, "Second question, no file")
    chip = page.locator("[data-queued-chip]")
    expect(chip).to_have_count(1)
    expect(chip).to_contain_text("Held · MC answers this when the current reply ends")   # never "Not sent": it will be answered
    expect(page.locator("[data-mc-queue-bar]")).to_contain_text("1 message waiting")
    expect(page.locator("[data-mc-queue-text]")).to_have_text("1 message waiting")
    time.sleep(1.0)
    assert len(_chat_posts(runtime)) == 1                           # nothing is sent while the first runs
    if width < 641:
        box = page.locator("[data-queued-cancel]").bounding_box()
        assert box["height"] >= 44
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    runtime.gate.set()
    assert _wait(lambda: len(_chat_posts(runtime)) == 2)
    first, second = (p["body"]["messages"][0]["content"] for p in _chat_posts(runtime))
    assert "First question" in first and "Synthetic source for the first message only." in first
    assert "Second question" in second and "Synthetic source" not in second      # the second never borrowed the first's file
    expect(chip).to_have_count(0)
    expect(page.locator("[data-mc-queue-bar]")).to_be_hidden()
    states = [r["state"] for r in queued["ledger"].rows]
    assert states == ["answered", "answered"]
    ctx.close()


def test_cancel_a_waiting_message(browser, server, queued):
    runtime = queued["runtime"]
    _held(runtime)
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    _say(page, "First question")
    assert _wait(lambda: len(_chat_posts(runtime)) == 1)
    _say(page, "Second question, then cancelled")
    page.locator("[data-queued-cancel]").click()
    expect(page.locator("[data-not-sent]")).to_have_text("Not sent · cancelled")
    expect(page.locator("[data-queued-chip]")).to_have_count(0)
    runtime.gate.set()
    assert _wait(lambda: queued["ledger"].rows[0]["state"] == "answered")
    time.sleep(1.5)
    assert len(_chat_posts(runtime)) == 1
    ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_pause_holds_waiting_messages_until_continue(browser, server, queued, width):
    runtime = queued["runtime"]
    runtime.script = _script("Answered after Continue.", *FINISH)
    queued["ledger"].barrier = {"principal": "robert", "ledger_id": 99, "reason": "unknown", "created_at": "x"}
    ctx, page = _context(browser, server, width, 900)
    go(page, f"{server['url']}{BUILD}")
    bar = page.locator("[data-mc-queue-bar]")
    expect(bar).to_contain_text("It may have run, or may still be running.")
    expect(page.locator("[data-mc-queue-retry]")).to_be_hidden()      # an unknown outcome is never offered for retry
    _say(page, "Held behind the pause")
    expect(bar).to_contain_text("1 waiting message is held; Continue sends it.")
    time.sleep(1.0)
    assert _chat_posts(runtime) == []
    cont = page.locator("[data-mc-queue-continue]")
    if width < 641:
        assert cont.bounding_box()["height"] >= 44
    cont.click()
    assert _wait(lambda: len(_chat_posts(runtime)) == 1)
    expect(bar).to_be_hidden()
    ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_confirmed_failure_offers_continue_and_retry(browser, server, queued, width):
    """1.3, with held lines in (owner, 23 Dec): a failed turn pauses that chat; Continue sends the rest, and Retry is
    offered because the failure is confirmed. What Retry does is the next-but-one test."""
    runtime = queued["runtime"]
    runtime.script = _script("Answered after Continue.", *FINISH)
    queued["ledger"].barrier = {"principal": "robert", "ledger_id": 99, "reason": "failed", "created_at": "x"}
    ctx, page = _context(browser, server, width, 900)
    try:
        go(page, f"{server['url']}{BUILD}")
        bar = page.locator("[data-mc-queue-bar]")
        expect(bar).to_contain_text("didn't get an answer")
        expect(page.locator("[data-mc-queue-continue]")).to_be_visible()
        expect(page.locator("[data-mc-queue-retry]")).to_be_visible()
        expect(bar).to_contain_text("Retry sends the failed message again first.")
        _say(page, "Held behind the pause")
        expect(bar).to_contain_text("1 waiting message is held; Continue sends it.")
        if width < 641:
            assert page.locator("[data-mc-queue-continue]").bounding_box()["height"] >= 44
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        ctx.close()


def test_reload_restores_waiting_messages_and_sends_them_afterwards(browser, server, queued):
    runtime = queued["runtime"]
    _held(runtime)
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    _say(page, "First question")
    assert _wait(lambda: len(_chat_posts(runtime)) == 1)
    _say(page, "Second question survives reload")
    expect(page.locator("[data-queued-chip]")).to_have_count(1)
    go(page, page.url)
    expect(page.locator("[data-queued-chip]")).to_have_count(1)
    expect(page.locator("[data-mc-queue-bar]")).to_contain_text("1 message waiting")
    runtime.gate.set()
    assert _wait(lambda: len(_chat_posts(runtime)) == 2, timeout=30)    # the reloaded page looks again and sends it
    assert "Second question survives reload" in _chat_posts(runtime)[1]["body"]["messages"][0]["content"]
    ctx.close()


def test_two_tabs_send_each_waiting_message_once(browser, server, queued):
    runtime = queued["runtime"]
    _held(runtime)
    ctx, one = _context(browser, server, 1280, 900)
    go(one, f"{server['url']}{BUILD}")
    two = ctx.new_page()
    go(two, one.url)
    _say(one, "First question")
    assert _wait(lambda: len(_chat_posts(runtime)) == 1)
    _say(one, "Second question")
    expect(one.locator("[data-queued-chip]")).to_have_count(1)         # recorded as waiting before the second tab looks
    go(two, two.url)                                                   # the second tab sees it waiting
    expect(two.locator("[data-queued-chip]")).to_have_count(1)
    runtime.gate.set()
    assert _wait(lambda: len(_chat_posts(runtime)) == 2, timeout=30)
    time.sleep(6)                                                      # both tabs have looked again by now
    assert len(_chat_posts(runtime)) == 2
    assert [r["state"] for r in queued["ledger"].rows] == ["answered", "answered"]
    ctx.close()


def test_a_lost_queued_answer_is_asked_again_with_the_same_ids_and_never_called_not_sent(browser, server, queued):
    import json as _json
    runtime = queued["runtime"]
    runtime.script = _script("Answered once.", *FINISH)
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    dropped, bodies = [], []

    def lose_first(route):
        body = _json.loads(route.request.post_data or "{}")
        if body.get("queue") is True:
            bodies.append(body)
            if not dropped:
                route.fetch()                       # the server records it ...
                dropped.append(True)
                route.abort()                       # ... and the answer never arrives
                return
        route.continue_()
    page.route("**/api/v1/mc/turns", lose_first)
    _say(page, "Answer lost on the way back")
    assert _wait(lambda: len(_chat_posts(runtime)) == 1, page=page)
    assert len(bodies) == 2 and bodies[0] == bodies[1]                 # asked again with exactly the same ids
    assert len(queued["ledger"].rows) == 1                              # recorded once
    expect(page.locator("[data-turn-failure]")).to_have_count(0)        # never "nothing was sent"
    page.wait_for_timeout(1500)
    assert len(_chat_posts(runtime)) == 1
    ctx.close()


def test_choices_made_while_a_note_saves_stay_for_the_next_message(browser, server, queued, tmp_path):
    import json as _json
    runtime = queued["runtime"]
    runtime.script = _script("Answered.", *FINISH)
    first, later = tmp_path / "first.txt", tmp_path / "later.txt"
    first.write_text("File chosen at Send.")
    later.write_text("File chosen while the note saved.")
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    page.set_input_files("[data-mc-file]", str(first))
    expect(page.locator('.att[data-state="ok"]')).to_have_count(1)
    held, sent = [], []
    page.route("**/api/v1/notes", lambda route: held.append(route) if route.request.method == "POST" else route.continue_())
    page.on("request", lambda r: sent.append(_json.loads(r.post_data or "{}"))
            if r.method == "POST" and r.url.endswith("/api/v1/mc/turns") else None)
    _say(page, "Carries only what was chosen at Send")
    assert _wait(lambda: bool(held), page=page)
    # While the note is saving: a topic item and another file are chosen, for the NEXT message.
    page.evaluate("() => { window.guildTopicContext = [{topic_id: 't-aaaaaaaaaaaa', item_id: 'i-aaaaaaaaaaaa'}]; }")
    page.set_input_files("[data-mc-file]", str(later))
    expect(page.locator('.att[data-state="ok"]')).to_have_count(1)
    held[0].continue_()                          # the note save finishes only now
    page.unroute("**/api/v1/notes")
    assert _wait(lambda: bool(sent), page=page)
    queued_body = sent[0]
    assert queued_body["queue"] is True and "topic_context" not in queued_body
    assert len(queued_body.get("attachment_ids", [])) == 1
    assert _wait(lambda: len(_chat_posts(runtime)) == 1, page=page)
    content = _chat_posts(runtime)[0]["body"]["messages"][0]["content"]
    assert "File chosen at Send." in content and "File chosen while the note saved." not in content
    assert page.evaluate("() => window.guildTopicContext.length") == 1                     # the later choice is still there
    expect(page.locator('.att[data-state="ok"]')).to_have_count(1)                         # and so is the later file
    ctx.close()


@pytest.mark.parametrize("state", ["private", "unknown"])
def test_off_the_record_or_unknown_sends_nothing_and_does_not_spin(browser, server, queued, state):
    runtime = queued["runtime"]
    runtime.script = _script("Answered after the record came back.", *FINISH)
    ledger = queued["ledger"]
    ledger.rows.append({"id": 1, "state": "claimed", "queued_at": None, "outcome": {}, "principal": "robert",
                        "conversation_id": "c-elsewhere", "note_request_id": "n-running-0001", "turn_request_id": "t-running-0001",
                        "kind": "typed", "claim_generation": 1})
    ledger.rows.append({"id": 2, "state": "queued", "queued_at": "2026-10-19T22:00:00+00:00", "outcome": {}, "principal": "robert",
                        "conversation_id": "c-elsewhere", "note_request_id": "n-waiting-0001", "turn_request_id": "t-waiting-0001",
                        "kind": "typed", "claim_generation": 0})
    ctx, page = _context(browser, server, 1280, 900)
    reads, writes = [], []
    page.on("request", lambda r: (reads if r.method == "GET" else writes).append(r.url) if "/mc/turns" in r.url else None)
    go(page, f"{server['url']}{BUILD}")
    expect(page.locator("[data-mc-queue-bar]")).to_contain_text("1 message waiting")
    if state == "private":
        # While messages are recorded the lock cannot be chosen; this is a tab that was already in Private.
        page.evaluate("async () => { const s = await import(document.querySelector('link[href*=\"/js/state.js\"]').href);"
                      " s.setOff(true); }")
        expect(page.locator("body")).to_have_attribute("data-off-record", "true")
    else:
        page.evaluate("async () => { const s = await import(document.querySelector('link[href*=\"/js/state.js\"]').href);"
                      " s.live.known = false; s.changed(); }")
        expect(page.locator("body")).to_have_attribute("data-record-known", "false")
    ledger.rows[0]["state"] = "answered"                                 # the earlier answer ends: the head could go now
    reads.clear()
    page.wait_for_timeout(12000)
    assert [u for u in writes if "/dispatch" in u] == []                  # nothing was sent from this tab
    assert len(reads) <= 3                                                # and it did not spin
    if state == "private":
        page.click("[data-private-exit]")                                                         # back on the record
    else:
        page.evaluate("async () => { const s = await import(document.querySelector('link[href*=\"/js/state.js\"]').href);"
                      " s.live.known = true; s.changed(); }")
    assert _wait(lambda: any("/dispatch" in u for u in writes), page=page)   # it carries on
    ctx.close()


def test_private_is_shown_off_while_messages_are_recorded_and_exit_still_works(browser, server, queued):
    ctx, page = _context(browser, server, 390, 900)
    go(page, f"{server['url']}{BUILD}")
    page.click("[data-mc-options] summary")
    lock = page.locator("[data-mc-record]")
    expect(lock).to_be_disabled()
    expect(lock).to_have_attribute("title", "Private is off here: every message is recorded before it is sent")
    expect(page.locator("body")).to_have_attribute("data-mc-private", "false")
    # A tab that was already in Private when it became unavailable: sending is refused with the reason, and Exit returns.
    page.evaluate("async () => { const s = await import(document.querySelector('link[href*=\"/js/state.js\"]').href);"
                  " s.setOff(true); }")
    expect(page.locator("[data-private-chip]")).to_be_visible()
    page.fill("#mc-input", "Should not go anywhere")
    page.click("[data-mc-send]")
    expect(page.locator("[data-mc-refusal]")).to_contain_text("Private is off here: every message is recorded before it is sent. Nothing was sent.")
    assert queued["ledger"].rows == [] and _chat_posts(queued["runtime"]) == []
    page.click("[data-private-exit]")
    expect(page.locator("body")).to_have_attribute("data-off-record", "false")
    # As everywhere: what was typed in Private is not carried back on the record (browser_checks_chat_history).
    expect(page.locator("#mc-input")).not_to_have_value("Should not go anywhere")
    assert queued["ledger"].rows == [] and _chat_posts(queued["runtime"]) == []
    ctx.close()


def test_with_the_ledger_off_nothing_waits_and_send_is_unchanged(browser, server, streaming_mc):
    streaming_mc["runtime"].script = _script("Plain answer.", *FINISH)
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    _say(page, "Plain question")
    assert _wait(lambda: len(_chat_posts(streaming_mc["runtime"])) == 1)
    expect(page.locator("[data-mc-queue-bar]")).to_be_hidden()
    expect(page.locator("[data-queued-chip]")).to_have_count(0)
    ctx.close()


def test_lost_stream_receipt_recovers_saved_answer_without_failure_or_redispatch(browser, server, queued):
    import json
    runtime = queued['runtime']
    runtime.script = _script('The saved recovery answer.', *FINISH)
    ctx, page = _context(browser, server, 1280, 900)
    go(page, f"{server['url']}{BUILD}")
    dropped = []
    def lose_stream(route):
        body = json.loads(route.request.post_data or '{}')
        if body.get('stream') is True and not dropped:
            route.fetch()  # The real server finishes and persists before transport is lost.
            dropped.append(route.request.url)
            route.abort()
        else:
            route.continue_()
    page.route('**/api/v1/mc/turns/**', lose_stream)
    _say(page, 'Recover the saved answer after losing the connection')
    assert _wait(lambda: bool(dropped), page=page)
    expect(page.locator('[data-note]').filter(has_text='The saved recovery answer.')).to_have_count(1, timeout=15000)
    expect(page.locator('[data-interrupted-request]')).to_have_count(0, timeout=15000)
    expect(page.locator('[data-turn-failure]')).to_have_count(0)
    assert len(_chat_posts(runtime)) == 1
    assert len(queued['ledger'].rows) == 1
    go(page, page.url)
    expect(page.locator('[data-note]').filter(has_text='The saved recovery answer.')).to_have_count(1)
    assert len(_chat_posts(runtime)) == 1
    ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_send_now_posts_priority_while_a_typed_reply_runs(browser, server, queued, monkeypatch, width):
    from minimoi_portal.guild_ui.mc import send_now
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    runtime = queued["runtime"]
    _held(runtime)
    ctx, page = _context(browser, server, width, 900)
    try:
        go(page, f"{server['url']}{BUILD}")
        _say(page, "Start a comparison")
        assert _wait(lambda: len(_chat_posts(runtime)) == 1)
        page.fill("#mc-input", "Focus on operations")
        page.locator("[data-mc-send-now]").click(timeout=6000)
        assert _wait(lambda: len(queued["ledger"].rows) == 2, timeout=8)
        assert queued["ledger"].rows[1]["send_now"] is True
        assert len(_chat_posts(runtime)) == 1
    finally:
        runtime.gate.set()
        ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_failed_message_offers_retry_and_retry_sends_it_again_first(browser, server, queued, width):
    """In-flight notes build spec, section 15: after a confirmed failure the pause offers Retry; the same ledger
    entry goes again, ahead of what waits, and is answered once."""
    runtime, ledger = queued["runtime"], queued["ledger"]
    runtime.status, runtime.error_text = 502, '{"error": {"message": "upstream"}}'
    ctx, page = _context(browser, server, width, 900)
    try:
        go(page, f"{server['url']}{BUILD}")
        _say(page, "This one fails first")
        assert _wait(lambda: ledger.rows and ledger.rows[0]["state"] == "failed", page=page), [r["state"] for r in ledger.rows]
        bar, retry = page.locator("[data-mc-queue-bar]"), page.locator("[data-mc-queue-retry]")
        expect(bar).to_contain_text("Retry sends the failed message again first.")
        expect(retry).to_be_visible()
        if width < 641:
            assert retry.bounding_box()["height"] >= 44
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        _say(page, "Held behind the pause")
        expect(bar).to_contain_text("1 waiting message is held")
        sent = len(_chat_posts(runtime))
        runtime.status, runtime.script = 200, _script("Answered on the retry.", *FINISH)
        retry.click()
        assert _wait(lambda: [r["state"] for r in ledger.rows] == ["answered", "answered"], page=page), ledger.rows
        posts = _chat_posts(runtime)[sent:]
        assert len(posts) == 2 and "This one fails first" in posts[0]["body"]["messages"][0]["content"]   # the retry went first
        assert ledger.rows[0]["outcome"].get("retries") == 1
        expect(bar).to_be_hidden()
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_command_sent_with_send_now_is_held_first_and_the_reply_goes_on(browser, server, queued, monkeypatch, width):
    """In-flight notes build spec, section 4: a platform command with Send now is held first; the chip says so,
    the running reply is not stopped, and the command is not sent to Master Craftsman."""
    from minimoi_portal.guild_ui.mc import send_now
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    runtime, ledger = queued["runtime"], queued["ledger"]
    _held(runtime)
    ctx, page = _context(browser, server, width, 900)
    try:
        go(page, f"{server['url']}{BUILD}")
        _say(page, "Start a comparison")
        assert _wait(lambda: len(_chat_posts(runtime)) == 1)
        _say(page, "And add the costs")                               # a held conversation line, sent before the command
        expect(page.locator("[data-queued-chip]")).to_have_count(1)
        page.fill("#mc-input", "dismiss W-12")
        page.locator("[data-mc-send-now]").click(timeout=6000)
        assert _wait(lambda: len(ledger.rows) == 3, timeout=8, page=page)
        assert ledger.rows[2]["outcome"].get("first") is True and not ledger.rows[2]["outcome"].get("send_now")
        chips = page.locator("[data-queued-chip]")
        expect(chips).to_have_count(2)
        first = page.locator('[data-queued-chip][data-ledger-id="3"]')
        expect(first).to_contain_text("Held · this command runs first when the reply ends")
        assert first.locator("[data-queued-now]").count() == 0 or first.locator("[data-queued-now]").is_hidden()
        page.wait_for_timeout(800)
        assert len(_chat_posts(runtime)) == 1 and not runtime.stopped.is_set()      # the reply was not stopped
        assert ledger.rows[0]["state"] == "claimed"
        if width < 641:
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        runtime.gate.set()
        ctx.close()


@pytest.mark.parametrize("width,partial", [(390, ""), (1440, "An unfinished greeting")])
def test_happy_friday_interrupt(browser, server, queued, monkeypatch, width, partial):
    from minimoi_portal.guild_ui.mc import send_now
    monkeypatch.setattr(send_now, "enabled", lambda: True)
    runtime = queued["runtime"]
    runtime.script = _script(*([partial] if partial else []), "WAIT", *FINISH)
    ctx, page = _context(browser, server, width, 900)
    try:
        go(page, f"{server['url']}{BUILD}")
        _say(page, "Happy Friday!")
        assert _wait(runtime.waiting.is_set, page=page)
        if partial:
            expect(page.locator("[data-live-turn]")).to_contain_text(partial)
        runtime.script = _script("Schönen Freitag!", *FINISH)
        page.fill("#mc-input", "how do you say that in german")
        page.locator("[data-mc-send-now]").click(timeout=6000)
        thread = page.locator("[data-mc-thread]")
        for replay in ("live", "reload", "older"):
            if replay == "older":
                status = queued["ledger"].status
                monkeypatch.setattr(queued["ledger"], "status", lambda *a, **kw: {**status(*a, **kw), "recent": []})
            if replay != "live":
                page.reload()
                page.wait_for_selector("body[data-ready=true]")
            expect(thread).to_contain_text("Schönen Freitag!", timeout=12000)
            details = thread.locator('[data-author-kind="owner"] [data-send-now-details]')
            expect(details).to_have_count(1)
            expect(details.locator("summary")).to_be_visible()
            assert "No reply text was shown" not in thread.inner_text()
            assert "cancellation confirmed" not in thread.inner_text().lower()
            assert "relay confirmed" not in thread.inner_text()
            expect(thread.locator('[data-stop-notice]')).to_have_count(0)
            from browser_checks_b1 import SHOTS
            if SHOTS and replay == "reload":
                page.screenshot(path=f"{SHOTS}/send-now-{width}.png")
            details.locator("summary").click()
            expect(details).to_contain_text("billed")
            if partial:
                expect(details).to_contain_text(partial)
    finally:
        runtime.gate.set()
        ctx.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_new_chat_protects_old_chat_during_creation(browser, server, queued, width):
    from browser_checks_b1 import _fresh_conversation

    runtime = queued["runtime"]
    runtime.script = ["WAIT", *_script("A response", *FINISH)]
    ctx, page = _context(browser, server, width=width, height=844)
    pending = []

    def hold(route):
        if route.request.method == "POST":
            pending.append(route)
        else:
            route.continue_()

    try:
        page.clock.install()
        a = _fresh_conversation(page, server)
        _say(page, "Synthetic A")
        assert runtime.waiting.wait(3)
        expect(page.locator("[data-mc-send]")).to_be_enabled()
        page.route("**/conversations", hold)
        new = page.locator("[data-conv-new]:visible,[data-conv-new-proxy]:visible").first
        box = page.locator("#mc-input")
        box.fill("draft belongs to A")
        new.click()
        assert _wait(lambda: pending, timeout=3, page=page)
        new.click()
        expect(box).not_to_be_editable()
        page.locator("[data-mc-composer]").dispatch_event("submit")
        assert not _wait(lambda: len(pending) > 1 or len(queued["ledger"].rows) > 1, timeout=0.4, page=page)
        pending.pop().fulfill(status=409, json={"message": "Denied for test"})
        expect(box).to_be_editable()
        expect(box).to_have_value("draft belongs to A")
        page.get_by_role("button", name="Dismiss notice").click()
        new.click()
        assert _wait(lambda: pending, timeout=3, page=page)
        expect(box).not_to_be_editable()
        page.clock.fast_forward(12500)
        expect(box).to_be_editable()
        expect(box).to_have_value("draft belongs to A")
        pending.pop().fulfill(status=200, json={"conversation": {"id": "c-late"}})
        page.get_by_role("button", name="Dismiss notice").click()
        assert "c=" + a in page.url
        assert len(queued["ledger"].rows) == 1
        new.click()
        assert _wait(lambda: pending, timeout=3, page=page)
        pending.pop().continue_()
        page.wait_for_url(lambda url: "c=" in url and a not in url)
        page.wait_for_selector("body[data-ready=true]")
        expect(box).to_be_editable()
        expect(box).to_have_value("")
        _say(page, "Synthetic B in B")
        rows = queued["ledger"].rows
        assert _wait(lambda: len(rows) == 2, timeout=3, page=page)
        assert rows[0]["conversation_id"] == a
        assert rows[1]["conversation_id"] != a
        assert "c=" + rows[1]["conversation_id"] in page.url
        page.go_back()
        page.wait_for_selector("body[data-ready=true]")
        expect(box).to_be_editable()
        expect(box).to_have_value("draft belongs to A")
    finally:
        runtime.gate.set()
        ctx.close()
