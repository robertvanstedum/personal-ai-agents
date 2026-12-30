/**
 * realtime-lesson.js: one lesson, however many realtime models it is held on, for German and Portuguese.
 * Serves specs/realtime-model-switching-2026-12-30.md.
 *
 * A call is bound to its model from the start, so a switch is a new call. This class owns what must outlive one call: the
 * turns, the time limit, the measurements, and the rule that a second call never starts while the first is open. It runs
 * one RealtimeVoiceController at a time and hands the page one result for the whole lesson, so there is one card and one
 * review. The page supplies words and buttons (realtime-lesson-view.js) and never touches a controller.
 *
 * A comparison run uses the same calls and the same switch, but every call begins the exercise afresh and the result
 * carries no turns: there is nothing a page could save or review.
 */
import { CallMeasure, NO_RESPONSE_MS, conditions, median } from "./realtime-measure.js?v=20261230-lesson1";

export const BUILD = "20261230-lesson1";
// Said to the tutor in place of the greeting when a lesson goes on after a switch.
const GO_ON = "This lesson is already under way. In character, go on from the last line with one short sentence that " +
  "picks up what was being said, then let the learner speak. Do not greet, do not introduce yourself and do not mention " +
  "a change or a connection.";
const TICK_MS = 100;
const SETTLE_MS = 400;               // both sides quiet this long: the turn is over (a start of speech is reported late)
const TRANSCRIPT_MS = 5000;          // the learner's last words are waited for this long, so a switch does not lose them
const REPLY_MS = 60000;              // a reply that never reports its end holds a switch at most this long,
const DRAIN_MS = 30000;              // and one that is done but never reports that its sound ended, this long
const RELEASE_MS = 8000;             // how long the old call may take to close
const START_MS = 30000;              // how long the next call may take to connect
const PRIOR_TURNS = 40;              // the server bounds them again
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

const token = (value) => String(value ?? "").replace(/[^\p{L}\p{N}_.:/-]/gu, "_").replace(/^[^\p{L}\p{N}_]+/u, "").slice(0, 80) || "unknown";
const newId = () => globalThis.crypto?.randomUUID?.() || `l-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

/** Whether somebody is speaking or about to, from one call's events. */
class Floor {
  constructor(now) {
    this._now = now;
    this._speaking = null; this._owed = null; this._unheard = null; this._replies = new Map(); this._changed = now();
  }
  event(name, detail) {
    const t = this._now(), id = detail?.response_id || null;
    this._changed = t;
    if (name === "greeting") this._owed = t;
    if (name === "speech_started") { this._speaking = t; this._owed = null; }
    if (name === "speech_stopped") { this._speaking = null; this._owed = t; this._unheard = t; }
    if (name === "transcript") this._unheard = null;
    if (name === "response_started") { this._owed = null; this._replies.set(id, { at: t, done: null }); }
    if (name === "response_done" && this._replies.has(id)) this._replies.get(id).done = t;
    if (name === "drained") this._replies.delete(id);
  }
  free() {
    const t = this._now(), since = (at, ms) => at !== null && t - at < ms;
    if (since(this._speaking, REPLY_MS) || since(this._owed, NO_RESPONSE_MS) || since(this._unheard, TRANSCRIPT_MS)) return false;
    for (const reply of this._replies.values()) if (reply.done === null ? since(reply.at, REPLY_MS) : since(reply.done, DRAIN_MS)) return false;
    return t - this._changed >= SETTLE_MS;
  }
}

export class RealtimeLesson {
  /**
   * Controller: RealtimeVoiceController, passed in so that the page's cache key and the lesson's are the same file.
   * measure: "off", "compare" or "all" (the host's setting): whether numbers are kept and whether levels are read.
   * onPhase({phase, state, active, next, usable, failure}): phase is idle, starting, live, waiting, switching, stopped or
   *   ended. "active" is set only while a call is connected. "stopped": a switch did not work, the lesson and its turns are
   *   kept, and usable is the last model that worked.
   * onFinish(result): once, with every call's turns. onMeasured(calls): after each call, for the page to show.
   */
  constructor({ Controller, bootstrapUrl, measurementsUrl = null, persona, scene, comparison = false, measure = "off",
    onPhase = () => {}, onInputState = () => {}, onWarning = () => {}, onStop = () => {}, onFatalError = () => {},
    onProviderError = () => {}, onFinish = () => {}, onMeasured = () => {}, now = () => performance.now() }) {
    this._Controller = Controller;
    this._bootstrapUrl = bootstrapUrl;
    this._measurementsUrl = measure === "off" ? null : measurementsUrl;
    this._persona = persona; this._scene = scene;
    this._comparison = comparison;
    this._levels = measure === "all" || (measure === "compare" && comparison);
    this._on = { onPhase, onInputState, onWarning, onStop, onFatalError, onProviderError, onFinish, onMeasured };
    this._now = now;
    this._id = newId();
    this._calls = [];                // every call of this lesson in order, also the ones that never connected
    this._call = null;               // the last one; at most one is open
    this._phase = "idle";
    this._next = null;
    this._usable = null;             // the last choice that connected
    this._clock = { seconds: 0, warned: false };
    this._freedAt = null;            // when the call before a switch had ended
    this._ending = false;
    this._over = false;
  }

  phase() { return this._phase; }

  _show(phase, extra = {}) {
    this._phase = phase;
    this._on.onPhase({ phase, state: this._call?.controller.state() || "idle", next: this._next, usable: this._usable,
      active: ["live", "waiting"].includes(phase) ? this._call.choice : null, failure: null, ...extra });
  }

  /** Start the lesson on choice {provider, model, label}. */
  start(choice) { return this._open(choice); }

  async _open(choice) {
    const first = !this._calls.length, turns = this._comparison ? [] : this._turns();
    const measure = new CallMeasure({ levels: this._levels, now: this._now });
    const floor = new Floor(this._now);
    const call = { id: newId(), number: this._calls.length, choice, measure, floor, connected: false, closed: false, turns: [],
      requested: choice.model, served: null, voice: null, startedAt: new Date().toISOString(), switchMs: null, failure: null };
    this._calls.push(call);
    // Every report of a call is dropped once it is not the lesson's call any more or has been closed.
    const mine = (work) => (...args) => { if (this._call === call && !call.closed) return work(...args); };
    call.controller = new this._Controller({
      bootstrapUrl: this._bootstrapUrl,
      ...(turns.length ? { openingInstruction: GO_ON } : {}),
      clock: { ...this._clock },
      measure: {
        microphone: (...args) => measure.microphone(...args), speaker: (...args) => measure.speaker(...args),
        playing: (...args) => measure.playing(...args),
        event: (name, detail) => { floor.event(name, detail); measure.event(name, detail); },
      },
      onCredential: mine((minted) => {
        measure.mark("credential_ms");
        call.requested = minted.requested_model || call.requested; call.served = minted.served_model; call.voice = minted.voice;
      }),
      onStateChange: mine((state) => this._state(call, state)),
      onInputState: mine((phase) => {
        if (["understood", "not_transcribed"].includes(phase)) floor.event("transcript");
        if (phase === "not_transcribed") measure.event("not_transcribed");
        if (["starting", "live", "waiting"].includes(this._phase)) this._on.onInputState(phase);
      }),
      onPlaybackDrained: mine((id) => floor.event("drained", { response_id: id })),
      onWarning: mine((seconds) => { this._clock.warned = true; this._on.onWarning(seconds); }),
      onStop: mine((seconds) => this._on.onStop(seconds)),
      onFatalError: mine((info) => { call.failure = info; measure.event("provider_error"); if (first) this._on.onFatalError(info); }),
      onProviderError: mine((info) => { call.failure = info; measure.event("provider_error"); this._on.onProviderError(info); }),
      onFinalize: mine((result) => this._closed(call, result)),
    });
    this._call = call;
    this._show(first ? "starting" : "switching");
    // Only a switch is bounded: at the first start the learner may still be answering the microphone question.
    const bound = first ? null : setTimeout(() => {
      if (this._call === call && !call.connected && !call.closed) {
        call.failure = { reason: "connection_timeout" };
        call.controller.endSession("connection_timeout");
      }
    }, START_MS);
    try {
      await call.controller.startSession({ provider: choice.provider, model: choice.model, persona: this._persona, scene: this._scene,
        ...(turns.length ? { prior_turns: turns.slice(-PRIOR_TURNS).map(({ speaker, text }) => ({ speaker, text })) } : {}) });
    } catch (error) {
      call.failure ||= { reason: "start_failed" };
      if (!call.closed) call.controller.endSession("start_failed");
    } finally {
      if (bound) call.bound = bound;
      if (call.closed || call.connected) clearTimeout(bound);
    }
    // Refused before there was a call (the bootstrap): the controller is idle again and finalizes nothing.
    if (this._call === call && !call.closed && call.controller.state() === "idle") {
      this._close(call, "not_started", 0);
      if (this._usable) this._stopped(call.failure); else { this._over = true; this._show("idle"); }
    }
  }

  _state(call, state) {
    if (state === "active") {
      call.connected = true;
      clearTimeout(call.bound);
      call.measure.mark("connected_ms");
      if (this._freedAt !== null) { call.switchMs = this._now() - this._freedAt; this._freedAt = null; }
      call.floor.event("greeting");
      this._usable = call.choice;
      this._next = null;
      this._show("live");
    } else if (this._phase === "starting") this._show("starting");
  }

  /** Move the lesson to `choice` once nobody is speaking. Asked again while waiting, the newer choice counts; the active
   *  choice cancels. Returns false when there is no live call to switch. */
  requestSwitch(choice) {
    if (!["live", "waiting"].includes(this._phase)) return false;
    const same = choice.provider === this._call.choice.provider && choice.model === this._call.choice.model;
    if (same) { this.cancelSwitch(); return false; }
    this._next = choice;
    this._show("waiting");
    this._watch ||= setInterval(() => { if (this._call.floor.free()) this._switch(); }, TICK_MS);
    return true;
  }

  cancelSwitch() {
    if (this._phase !== "waiting") return;
    this._unwatch();
    this._next = null;
    this._show("live");
  }

  _unwatch() { clearInterval(this._watch); this._watch = null; }

  async _switch() {
    this._unwatch();
    const call = this._call, next = this._next;
    this._show("switching");
    call.leaving = true;
    call.controller.endSession("model_switch");     // synchronous: the turns are kept in _closed before this returns
    this._freedAt = this._now();
    await this._openWhenFree(next);
  }

  /** Go on after a switch that did not work, on any choice. */
  async resume(choice) {
    if (this._phase !== "stopped") return;
    this._next = choice;
    this._show("switching");
    await this._openWhenFree(choice);
  }

  // The one way to a further call: the one before has ended, its microphone is stopped and its connection is closed.
  async _openWhenFree(choice) {
    const before = this._call.controller, until = this._now() + RELEASE_MS;
    while (!before.released() && this._now() < until && !this._over) await wait(TICK_MS);
    if (this._over) return;
    if (!before.released()) { this._stopped({ reason: "not_released" }); return; }
    await this._open(choice);
  }

  _stopped(failure) {
    const tried = this._next;
    this._next = null;
    this._freedAt = null;
    this._show("stopped", { failure: { ...(failure || { reason: "connection_failed" }), choice: tried } });
  }

  _closed(call, result) {
    call.turns = (result.turns || []).filter((turn) => turn.text && turn.text.trim());
    this._close(call, result.partial_reason || "user_ended", result.duration_seconds || 0);
    if (call.leaving && !this._ending) return;                                       // a switch: _switch goes on
    if (!call.connected && this._usable && !this._ending) { this._stopped(call.failure || { reason: result.partial_reason }); return; }
    this._finish({ partial: result.partial, partial_reason: result.partial_reason, provider: result.provider });
  }

  _close(call, reason, seconds) {
    call.closed = true;
    clearTimeout(call.bound);
    call.endedAt = new Date().toISOString();
    call.endReason = reason;
    call.seconds = seconds;
    this._clock.seconds += seconds;
    call.numbers = call.measure.finish();
    if (this._measurementsUrl) {
      this._send({ type: "segment", ...this._names(call), segment: call.number, started_at: call.startedAt, ended_at: call.endedAt,
        build: BUILD, served_model: token(call.served), voice: call.voice ? token(call.voice) : null,
        persona: token(this._persona), scene: token(this._scene), ...conditions(globalThis.navigator?.userAgent),
        connected: call.connected, switch_ms: call.switchMs === null ? null : Math.round(call.switchMs), end_reason: token(reason),
        ...call.numbers });
      this._on.onMeasured(this.calls());
    }
  }

  _names(call) {
    return { kind: this._comparison ? "comparison" : "lesson", lesson_id: this._id, segment_id: call.id,
      provider: call.choice.provider, requested_model: token(call.requested) };
  }

  // Numbers are never worth a word to the learner: a failed send is dropped. keepalive: it may be the page's last act.
  _send(body) {
    try {
      Promise.resolve(fetch(this._measurementsUrl, { method: "POST", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).catch(() => {});
    } catch (_) { /* no network */ }
  }

  /** The closed calls' numbers, for the page: what was measured beside how many turns were not. */
  calls() {
    return this._calls.filter((call) => call.closed).map((call) => {
      const turns = call.numbers.turns;
      return { id: call.id, label: call.choice.label, connected: call.connected, method: call.numbers.method,
        wait_ms: median(call.numbers.waits_ms), measured: turns.valid,
        missed: Object.values(turns).reduce((sum, n) => sum + n, 0) - turns.valid,
        connected_ms: call.numbers.startup.connected_ms, switch_ms: call.switchMs };
    });
  }

  /** The learner's optional 1 to 5 for one closed call. */
  rate(id, { naturalness = null, delay = null }) {
    const call = this._calls.find((one) => one.id === id && one.closed);
    if (!call || !this._measurementsUrl || (naturalness === null && delay === null)) return false;
    this._send({ type: "rating", ...this._names(call), naturalness, delay });
    return true;
  }

  /** End the lesson at any point, also between two calls. What was said in every call is kept. */
  end(reason) {
    if (this._over || !this._call) return;
    this._ending = true;
    this._unwatch();
    const controller = this._call.controller;
    if (!this._call.closed && !["idle", "ended"].includes(controller.state())) controller.endSession(reason);
    if (!this._over) this._finish({ partial: reason !== "user_ended", partial_reason: reason === "user_ended" ? null : reason });
  }

  _turns() { return this._calls.flatMap((call) => call.turns); }

  _finish({ partial, partial_reason, provider }) {
    if (this._over) return;
    this._over = true;
    this._unwatch();
    this._next = null;
    const held = this._calls.filter((call) => call.connected);
    this._show("ended");
    this._on.onFinish({
      comparison: this._comparison,
      turns: this._comparison ? [] : this._turns(),
      partial, partial_reason,
      provider: held.length ? held[held.length - 1].choice.provider : provider || this._call.choice.provider,
      duration_seconds: this._clock.seconds,
      segments: held.map((call) => ({ provider: call.choice.provider, requested_model: token(call.requested),
        served_model: token(call.served), voice: call.voice ? token(call.voice) : null, started_at: call.startedAt,
        ended_at: call.endedAt, end_reason: token(call.endReason), turns: call.turns.filter((turn) => turn.speaker === "user").length })),
    });
  }
}
