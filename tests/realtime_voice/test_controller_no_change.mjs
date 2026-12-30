// The shared controller and adapters after Spec 165 A1, its fix round and its binding pass, for German and Portuguese:
// byte-for-byte the files they ran before, plus additive parts. Some of those parts run in every session (the listeners see
// every German transcript and response, and xAI's per-response accounting runs; review FR S2), so the behaviour half below
// drives German's transcript path through them, on a browser without Array.prototype.at too. The additions are: the
// controller's public methods (sessionId(), state(), speak(), speakLine(), speakTracked(), inputOf(), placeOf()), its optional onPlaybackDrained
// callback, its oncePerItem option (review F2: a host hears each owner item's completion once; German passes none and hears
// every completion as before, pinned in test_response_binding.mjs), and its pageResponses and onUnbound options (the binding
// pass, Robert's C2 decision of 28 Oct 2026, "tie by construction": a host page asks for its responses one at a time, each
// tagged, and where the bootstrap says page_responses it creates every response that may act for one committed item of
// his; German passes neither, so every request is sent at once, untagged, with the same arguments as before: checked
// below); the adapter events it listens to (response_started, response_done, playback_drained, input_item: nothing reaches
// a page that passes no callback); the adapters' response tracking that emits those events (Spec 165 §5.1, §5.3; how each
// response's playback ended, v0.3 G3; each response's end and status, the binding pass), the response id on each function
// call, the OpenAI adapter's optional response tag (sent only when one is passed; German's bytes are unchanged, checked
// below), each adapter's createResponse() and sendFunctionOutput() (called only where the page asks for its own responses;
// German never does), and new
// adapter cache keys; and the v3 fix round's opt-in onAudioStarted with the adapters' audio_started event (review M2:
// nothing reaches a page that passes no callback). The strip pairs below are generated from a line diff against 93bf00c6 and checked to give its bytes
// exactly. Pinned two ways: each source with exactly those additions taken out hashes to its 93bf00c6 file (the Chunk B
// baseline; what production German, Portuguese and CoS receive at merge from origin/main is listed in A1_FIX_RESULT.md);
// and the methods, driven on a synthetic transport, send nothing unless a host calls them, and nothing on the managed
// path. No provider, microphone or network.
import fs from 'node:fs';
import crypto from 'node:crypto';
import assert from 'node:assert/strict';

const PATH = new URL('../../core/realtime_voice/static/realtime-voice-controller.js', import.meta.url);
const BEFORE = '682906489b0b3f9f02cd3df951da6fbaaef74c2aa49927d5905827ea3b8c7f05';     // 93bf00c6, as German loads it today
const CONTROLLER = [
  // 30 Dec 2026, a partner's named voice (specs/partner-voices-2026-12-30.md), taken out first: the start body may carry the
  // voice_revision MC's and CoS's pages pass. German and Portuguese pass none, so their body is unchanged.
  [`    // them, for German and Portuguese. MC and CoS pass onCredential alone, to say which voice speaks.
`,
   `    // them, for German and Portuguese. MC and CoS pass none and nothing changes for them.
`],
  [`conversation_id, model, prior_turns, voice_revision }) {
`,
   `conversation_id, model, prior_turns }) {
`],
  [`...(prior_turns ? { prior_turns } : {}),
          ...(Number.isInteger(voice_revision) ? { voice_revision } : {}) }),
`,
   `...(prior_turns ? { prior_turns } : {}) }),
`],
  // 30 Dec 2026, a lesson on several models (specs/realtime-model-switching-2026-12-30.md), taken out next: options only
  // realtime-lesson.js passes, the model and prior turns in the start body, released(), and new adapter keys.
  [`import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261230-lesson1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261230-lesson1";
`,
   `import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261230-voice1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261230-voice1";
`],
  [`const CONTINUATION_INSTRUCTION = "Continue naturally in character.";
// The adapter events a call's measurement counts (realtime-measure.js).
const MEASURED = ["speech_started", "speech_stopped", "response_started", "response_done"];
`,
   `const CONTINUATION_INSTRUCTION = "Continue naturally in character.";
`],
  [`    quietCheck = null, onQuiet = null, quietBusy = null,
    measure = null, clock = null, onCredential = null,
  }) {
    // Optional, a lesson on several models (specs/realtime-model-switching-2026-12-30.md); only realtime-lesson.js passes
    // them, for German and Portuguese. MC and CoS pass none and nothing changes for them.
    // - measure: a CallMeasure, given to the adapter and to the call's events. It only listens.
    // - clock {seconds, warned}: what the lesson's earlier calls already used, so the time limit is the lesson's.
    // - onCredential({requested_model, served_model, voice}): what the server minted, before anything connects.
    this._measure = measure;
    this._clock = clock || { seconds: 0, warned: false };
    this._onCredential = typeof onCredential === "function" ? onCredential : null;
`,
   `    quietCheck = null, onQuiet = null, quietBusy = null,
  }) {
`],
  [`  /** True once this call holds nothing: its microphone is stopped and its connection is closed on this side. A provider's
   *  own end of the session cannot be seen from here. */
  released() {
    return ["idle", "ended"].includes(this._state) && (!this._adapter || this._adapter.released());
  }

  async startSession({ provider, persona, scene, learner_name, conversation_id, model, prior_turns }) {
`,
   `  async startSession({ provider, persona, scene, learner_name, conversation_id }) {
`],
  [`...(conversation_id ? { conversation_id } : {}),
          ...(model ? { model } : {}), ...(prior_turns ? { prior_turns } : {}) }),
        ...(bound`,
   `...(conversation_id ? { conversation_id } : {}) }),
        ...(bound`],
  [`    if (this._onCredential) this._onCredential({ requested_model: bootstrap.requested_model || null,
      served_model: bootstrap.served_model || null, voice: bootstrap.voice || null });

    this._adapter = bootstrap.provider === "openai" ? new OpenAIWebRTCAdapter() : new XAIWebSocketAdapter();
    if (this._measure) {
      this._adapter.measure = this._measure;
      for (const name of MEASURED) this._adapter.on(name, (event) => this._measure.event(name, event));
    }
`,
   `    this._adapter = bootstrap.provider === "openai" ? new OpenAIWebRTCAdapter() : new XAIWebSocketAdapter();
`],
  [`      this._startedAt = Date.now();
      if (this._clock.warned) this._warned = true;
      this._startDurationWatch();
`,
   `      this._startedAt = Date.now();
      this._startDurationWatch();
`],
  [`      const elapsedSeconds = this._clock.seconds + (Date.now() - this._startedAt) / 1000;
`,
   `      const elapsedSeconds = (Date.now() - this._startedAt) / 1000;
`],
  // 30 Dec 2026, the voice defects (specs/voice-defects-2026-12-30.md), taken out first: an End at any point of a start stops it, a
  // provider error ends the call (no reconnecting state), the served model is the one recorded, new adapter keys.
  [` *   idle -> requesting_mic -> connecting -> active -> ending -> ended
 *   There is no reconnecting state: a provider error or a lost line ends the call, and a host that wants to go on starts a
 *   new one (MC's walk does).
`,
   ` *   idle -> requesting_mic -> connecting -> active
 *        -> reconnecting -> ending -> ended
`],
  [` *     onFinalize(result) { ... },   // {turns, partial, partial_reason, provider, model, session_id}; model: as served
`,
   ` *     onFinalize(result) { ... },   // {turns, partial, partial_reason, provider, model, session_id}
`],
  [`import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261230-voice1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261230-voice1";
`,
   `import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261205-stall1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261107-context1";
`],
  [`    if (["requesting_mic", "connecting", "active"].includes(state)) this.hold();
`,
   `    if (["requesting_mic", "connecting", "active", "reconnecting"].includes(state)) this.hold();
`],
  [`// What a transport may still report after its call has ended (a microphone answer, a socket closed while opening): dropped,
// so an ended call never reads as connected, is never finalized twice, and says no late error.
const DROPPED_ONCE_ENDED = new Set(["connected", "recoverable_error", "fatal_error"]);
`,
   ``],
  [`    this._sessionId = null;
`,
   `    this._sessionId = null;
    this._reconnectAttempted = false;
`],
  [`        ok: true, json: async () => ({provider: "openai", served_model: "gpt-realtime-2.1", warning_minutes: 13, max_minutes: 15}),
`,
   `        ok: true, json: async () => ({provider: "openai", model: "gpt-realtime-2.1", warning_minutes: 13, max_minutes: 15}),
`],
  [`      if (generation !== this._generation) return;      // ended meanwhile: finalized once already, and nothing more to say
`,
   ``],
  [`      if (generation !== this._generation) { bound?.clear(); return; }
`,
   ``],
  [`      if (generation !== this._generation) return;
`,
   ``],
  [`    // A start ended while its bootstrap was in flight (Gate 2 Q S3: endSession advanced the generation): it never builds an
    // adapter, connects or takes the microphone. The host is told the session it was given, so it ends it there.
    if (generation !== this._generation) {
      if (bootstrap && bootstrap.voice_session_id) this._onSessionInfo({ provider: bootstrap.provider, model: bootstrap.served_model,
`,
   `    // A direct start ended while its bootstrap was in flight (Gate 2 Q S3: endSession advanced the generation): it never
    // builds an adapter, connects or takes the microphone. The host is told the session it was given, so it ends it there.
    if (this._pageResponses && generation !== this._generation) {
      if (bootstrap && bootstrap.voice_session_id) this._onSessionInfo({ provider: bootstrap.provider, model: bootstrap.model,
`],
  [`        voice_session_id: bootstrap.voice_session_id, voice_notices: [] });
      return;
    }
`,
   `        voice_session_id: bootstrap.voice_session_id, voice_notices: [] });
      return;
    }
    if (generation !== this._generation) return;
`],
  [`    this._model = bootstrap.served_model;       // for the record: what the provider named, or "unknown"
    this._owned = this._pageResponses && bootstrap.page_responses === true;
    // A start ended while its adapter still waits for the microphone permission (Gate 2 V S2) or opens its transport: at
    // each step the adapter asks isCurrent(), stops every track it was given and connects nothing.
    if (!this._managedBootstrap) {
`,
   `    this._model = bootstrap.model;
    this._owned = this._pageResponses && bootstrap.page_responses === true;
    // A direct start (pageResponses) ended while its adapter still waits for the microphone permission (Gate 2 V S2): once
    // the request resolves, the adapter asks isCurrent(), stops every track it was given and connects nothing.
    if (this._pageResponses && !this._managedBootstrap) {
`],
  [`    this._onSessionInfo({provider: bootstrap.provider, model: bootstrap.served_model, voice_session_id: bootstrap.voice_session_id || null,
`,
   `    this._onSessionInfo({provider: bootstrap.provider, model: bootstrap.model, voice_session_id: bootstrap.voice_session_id || null,
`],
  [`      if (DROPPED_ONCE_ENDED.has(name) && (generation !== this._generation || ["ending", "ended"].includes(this._state))) return;
`,
   ``],
  [`      this._endOnProviderError(info);
`,
   `      this._attemptReconnectOrEndVisibly(info);
`],
  [`  /** The session's state (idle, requesting_mic, connecting, active, ending, ended). For a host page (Spec 165
`,
   `  /** The session's state (idle, requesting_mic, connecting, active, reconnecting, ending, ended). For a host page (Spec 165
`],
  [`          if (["ending", "ended"].includes(this._state)) return null;
`,
   ``],
  [`    // Without a managed bootstrap (German, Portuguese, the direct page, MC's walk) End stays synchronous.
    if(!this._managedBootstrap){
      ++this._generation;                          // also stops a start still in flight, at any point (Gate 2 Q S3)
`,
   `    // Legacy German/PT flow remains synchronous and otherwise unchanged.
    if(!this._managedBootstrap){
      if(this._pageResponses)++this._generation;   // a direct-path end also stops a start still in flight (Gate 2 Q S3)
`],
  [`  // A provider error ends the call at once: transport and microphone released, what was said kept, one finalize. There is no
  // retry here, and no state that claims one: a page offers a new start, and MC's walk makes a new call itself.
  _endOnProviderError(info) {
`,
   `  _attemptReconnectOrEndVisibly(info) {
`],
  [`    // One utterance the provider could not transcribe (noise, a cough) is not a broken session: the call goes on, and the page
    // is told, so it can say those words were not taken down.
    if (info?.reason === "input_transcription_failed") { this._onInputState("not_transcribed"); return; }
    // Notices a healthy session also sees, such as interrupting when nothing is playing: never an ending or an error.
    if ([info?.code, info?.detail?.code, info?.detail?.type].some((code) => BENIGN_PROVIDER_ERRORS.has(code))) return;
`,
   `    // Notices a healthy session also sees, such as interrupting when nothing is playing: never an ending or an error.
    if (BENIGN_PROVIDER_ERRORS.has(info?.detail?.code) || BENIGN_PROVIDER_ERRORS.has(info?.detail?.type)) return;
    // Section 11: one automatic reconnect attempt is allowed only before
    // meaningful state would be lost. Kept conservative for this release
    // -- one attempt, then end visibly and preserve the partial transcript
    // rather than loop.
`],
  [`    if (this._onProviderError) this._onProviderError(error);
    this.endSession("recoverable_error_no_retry");
`,
   `    if (this._reconnectAttempted) {
      if (this._onProviderError) this._onProviderError(error);
      this.endSession("recoverable_error_no_retry");        // releases the microphone too, never left open behind "ended"
      return;
    }
    this._reconnectAttempted = true;
    this._setState("reconnecting");
    if (this._onProviderError) this._onProviderError(error);
    // Actual reconnect (re-running startSession with the same params) is
    // the domain page's responsibility to trigger via onStateChange
    // observing "reconnecting" and offering the user "Reconnect" / "Start
    // a new session" (Section 11) -- the controller does not silently
    // retry on its own, matching "end visibly... offer Reconnect."
`],
  // #799: the optional quiet check (the owner's design: after a long quiet the voice asks whether he is there, then
  // the call ends).
  [`// #799: the quiet check's settings, from a host's quietCheck option (or none). Bounded, so a bad value cannot ask every
// second or never end: the question at 20 s to 10 minutes of quiet (default 2 minutes), the end 10 s to 5 minutes after
// it (default 2 minutes; the owner, 5 Dec 2026: "2x two minutes quiet ... it should be able to end the call").
// Nothing may hold the check off for good: a busy state (a lookup, a reply, his turn) counts as quiet once it has lasted
// QUIET_BUSY_MAX_MS, so a state that never clears cannot keep a call open; noise that never becomes words does not count
// as him speaking. QUIET_NOTES_MAX diagnostics a call say why a quiet stretch was held.
const QUIET_BUSY_MAX_MS = 120000;
const QUIET_NOTE_MS = 60000;
const QUIET_NOTES_MAX = 20;
const WORDS = /[\\p{L}\\p{N}]/u;
const QUIET_ASK = "The person you are talking with has been quiet for a while. In one short sentence, in your own voice, " +
  "ask whether they are still there. Say nothing else.";
function quietCheckOf(option) {
  if (!option || typeof option !== "object") return null;
  const within = (value, low, high, fallback) => {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? Math.min(high, Math.max(low, n)) : fallback;
  };
  return {
    askAfterMs: within(option.askAfterMs, 20000, 600000, 120000),
    endAfterMs: within(option.endAfterMs, 10000, 300000, 120000),
    ask: typeof option.ask === "string" && option.ask.trim() ? option.ask : QUIET_ASK,
  };
}

`,
   ``],
  [`    this._quietFollow(state);
`,
   ``],
  [`  // #799: the quiet check (see the constructor). It runs while the call is active, once a second; a page that is suspended
  // (a locked phone) runs it again on waking, and the time asleep counts as quiet.
  _quietFollow(state) {
    if (state === "active" && this._quietCheck && !this._quietTimer) {
      this._quietAt = Date.now(); this._quietAsked = false;
      this._quietHeldSince = null; this._quietNoise = 0; this._quietNotes = 0; this._quietNoteAt = 0; this._quietNoteWhy = "";
      this._quietTimer = setInterval(() => this._quietTick(), 1000);
    } else if (state !== "active" && this._quietTimer) {
      clearInterval(this._quietTimer); this._quietTimer = null;
    }
  }

  // His words start the clock again and take back the question; the voice's own speech only starts the clock again.
  _quietHeard(his) {
    this._quietAt = Date.now();
    if (his) this._quietAsked = false;
  }

  _quietTick() {
    if (this._state !== "active" || !this._quietCheck) return;
    const now = Date.now(), q = this._quietCheck;
    let host = false;
    try { host = this._quietBusy?.() || false; } catch (_) { host = false; }
    // A lookup, a reply or a queued line is the voice at work: it starts the clock again. His turn (the provider heard a
    // start of speech) only waits for it to end, so the voice never asks over him; it never starts the clock again,
    // because background noise starts "turns" too. Only his words do (_quietHeard). Either one lasting past
    // QUIET_BUSY_MAX_MS no longer holds anything.
    const work = host ? \`busy:\${typeof host === "string" ? host : "host"}\`
      : this._inflight ? "busy:response" : this._queue.length ? "busy:queue" : "";
    const why = work || (this._utterance === "speaking" ? "his_turn" : "");
    if (why) {
      if (this._quietHeldSince == null) this._quietHeldSince = now;
      if (now - this._quietHeldSince < QUIET_BUSY_MAX_MS) {
        if (work) this._quietAt = now;
        this._quietNote("quiet_held", why, now);
        return;
      }
      this._quietNote("quiet_held", \`\${why}:overdue\`, now);     // held too long: from here on it counts as quiet
    } else {
      this._quietHeldSince = null;
    }
    if (this._quietNoise && now - this._quietNoteAt >= QUIET_NOTE_MS) {
      this._quietNote("quiet_noise", \`starts:\${this._quietNoise}\`, now); this._quietNoise = 0;
    }
    if (!this._quietAsked) {
      if (now - this._quietAt < q.askAfterMs) return;
      this._quietAsked = true; this._quietAt = now;
      try { this._onQuiet?.("asked"); } catch (_) { /* the call goes on */ }
      this.speak(q.ask);
      return;
    }
    if (now - this._quietAt < q.endAfterMs) return;
    clearInterval(this._quietTimer); this._quietTimer = null;
    try { this._onQuiet?.("ending"); } catch (_) { /* the call still ends */ }
    if (!["ending", "ended"].includes(this._state)) this.endSession("quiet");
  }

  // One diagnostic line for the server's log: why a quiet stretch is held (a new reason, or once a minute), or how many
  // starts of speech never became words. At most QUIET_NOTES_MAX a call; the host's sink never breaks the call.
  _quietNote(state, why, now) {
    if (this._quietNotes >= QUIET_NOTES_MAX) return;
    if (state === "quiet_held" && why === this._quietNoteWhy && now - this._quietNoteAt < QUIET_NOTE_MS) return;
    this._quietNotes += 1; this._quietNoteAt = now; this._quietNoteWhy = why;
    try { this._onDiagnostic?.({ kind: "client", state, why }); } catch (_) { /* the call goes on */ }
  }

`,
   ``],
  // #799: the optional onDiagnostic hook, which hears the adapter's line, microphone and audio diagnostics.
  [`    onDiagnostic = null,
    quietCheck = null, onQuiet = null, quietBusy = null,
`,
   ``],
  [`    // Optional (#799): onDiagnostic({kind, state, ...}) hears the adapter's line, microphone and audio changes (state, never
    // content), for a host page that sends them to its server's log. A host that passes none hears nothing.
    this._onDiagnostic = typeof onDiagnostic === "function" ? onDiagnostic : null;
    // Optional (#799, the owner's design, 5 Dec 2026): "if I don't speak for a long time it asks me if I'm there. waits
    // some more, then stops". quietCheck {askAfterMs, endAfterMs, ask}: after askAfterMs with nobody speaking (and nothing
    // in flight, and quietBusy() false: a lookup still running is not quiet), the voice asks once, with the ask line,
    // whether he is still there; any word of his starts the clock again. No word within endAfterMs after that: onQuiet
    // ("ending"), then the call ends with the reason "quiet". onQuiet("asked") when it asks. A host that passes none has
    // no quiet check: German and Portuguese are unchanged.
    this._quietCheck = quietCheckOf(quietCheck);
    this._onQuiet = typeof onQuiet === "function" ? onQuiet : null;
    this._quietBusy = typeof quietBusy === "function" ? quietBusy : null;
    this._quietTimer = null;
`,
   ``],
  [`    on("diagnostic", (d) => { try { this._onDiagnostic?.(d); } catch (_) { /* a host's sink never breaks the call */ } });
    // #799: his WORDS start the quiet clock again; a detected start of speech alone (noise that never becomes words)
    // does not (it holds the clock only while his turn lasts, see _quietTick), and is counted for the diagnostics.
    on("speech_started", () => { this._quietNoise = (this._quietNoise || 0) + 1; });
    on("input_transcript", (e) => { if (WORDS.test(String(e?.text || ""))) { this._quietNoise = 0; this._quietHeard(true); } });
    on("assistant_started", () => this._quietHeard(false));
    on("assistant_stopped", () => this._quietHeard(false));
    on("output_transcript", () => this._quietHeard(false));
`,
   ``],
  // 4 Dec 2026 walk tests (additive, every session including German and Portuguese): the screen stays on while a call is
  // live, and OpenAI's adapter under a new key for its lost-connection report.
  [`import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261205-stall1";
`,
   `import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261107-context1";
`],
  [`
// Keeps the phone's screen on while a voice call is live (owner's walk tests, 4 Dec 2026: on an iPhone a sleeping screen
// suspends the page, the microphone stops and the call is lost; only the MC walk held a wake lock, and production's
// 12-minute call was the one that lasted). The browser drops a wake lock whenever the page is hidden, so it is asked for
// again each time the page is shown while a call is still live. Where the Screen Wake Lock API is missing, nothing happens.
let awakeHeld = false;
let awakeLock = null;
let awakeListening = false;

async function requestAwake() {
  if (!awakeHeld || awakeLock || typeof document === "undefined" || (document.visibilityState || "visible") !== "visible") return;
  try {
    const wl = typeof navigator !== "undefined" ? navigator.wakeLock : null;
    if (!wl || typeof wl.request !== "function") return;
    const next = await wl.request("screen");
    if (!awakeHeld) { try { await next.release(); } catch (_) { /* already released */ } return; }
    awakeLock = next;
    next.addEventListener?.("release", () => { if (awakeLock === next) awakeLock = null; });
  } catch (_) { /* refused (battery saver, no user gesture yet): the call goes on without it */ }
}

function onVisibleAwake() {
  if (document.visibilityState === "visible") requestAwake();
}

const ScreenAwake = {
  // Called with every controller state: held from connecting to the end of the call, released when it ends.
  follow(state) {
    if (["requesting_mic", "connecting", "active", "reconnecting"].includes(state)) this.hold();
    else if (["ending", "ended", "idle"].includes(state)) this.release();
  },
  hold() {
    awakeHeld = true;
    if (!awakeListening && typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", onVisibleAwake);
      awakeListening = true;
    }
    requestAwake();
  },
  release() {
    awakeHeld = false;
    const current = awakeLock;
    awakeLock = null;
    if (current) { try { current.release(); } catch (_) { /* already released */ } }
    if (awakeListening && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("visibilitychange", onVisibleAwake);
      awakeListening = false;
    }
  },
  held: () => awakeHeld,
};
`,
   ``],
  [`    ScreenAwake.follow(state);                               // the screen stays on from connecting until the call ends
`,
   ``],
  // 7 Nov 2026: additive, and German and Portuguese never call it.
  [`  // A line the model sees with no response asked for. Only the direct page's typed-during-a-call note calls it.
  addContext(text) {
    if (typeof this._adapter?.addContextItem !== "function") return false;
    this._adapter.addContextItem(text);
    return true;
  }

`,
   ``],
  // Benign provider notices (PR #281): interrupting twice must not end a call now that a second error ends it.
  [`
// Provider "error" events that a healthy session also sees; they never end it.
const BENIGN_PROVIDER_ERRORS = new Set([
  "conversation_already_has_active_response",
  "response_cancel_not_active",
  "input_audio_buffer_commit_empty",
]);
`,
   ``],
  [`    // Notices a healthy session also sees, such as interrupting when nothing is playing: never an ending or an error.
    if (BENIGN_PROVIDER_ERRORS.has(info?.detail?.code) || BENIGN_PROVIDER_ERRORS.has(info?.detail?.type)) return;
`,
   ``],
  // PR #281's part: a provider error said in plain text, through the opt-in onProviderError German and Portuguese pass.
  [`    respondFor = null, onResponseStarted = null, refuseCalls = false, onAudioStarted = null, onProviderError = null,
`,
   `    respondFor = null, onResponseStarted = null, refuseCalls = false, onAudioStarted = null,
`],
  [`    // Optional: onProviderError({reason, detail}) says a provider error in plain text, on the path without a managed
    // bootstrap. German and Portuguese show it; a host that passes none hears nothing.
    this._onProviderError = typeof onProviderError === "function" ? onProviderError : null;
`,
   ``],
  [`    // OpenAI hands over its error object, xAI a string: the page gets words either way.
    const raw = info?.detail, words = raw && typeof raw === "object" ? raw.message || raw.code || JSON.stringify(raw) : raw;
    const error = {reason: info?.reason || raw?.code || "provider_error", detail: words || ""};
    if (this._reconnectAttempted) {
      if (this._onProviderError) this._onProviderError(error);
`,
   `    if (this._reconnectAttempted) {
`],
  [`    if (this._onProviderError) this._onProviderError(error);
`,
   ``],
  // PR #274, the one deliberate change to what German and Portuguese run: a provider close or a second provider error ends
  // through endSession, so the microphone is released (driven on the real adapters in tests/realtime_voice_provider_end.mjs).
  [`        // The provider ended it. Through endSession on every path, because an adapter's own close leaves the microphone open.
        this.endSession("disconnect");
`,
   `        if (this._managedBootstrap) this.endSession("disconnect");
        else this._finalizeAndEnd("disconnect");
`],
  [`      this.endSession("recoverable_error_no_retry");        // releases the microphone too, never left open behind "ended"
`,
   `      this._finalizeAndEnd("recoverable_error_no_retry");
`],
  // The v3 fix round (REVIEW_v3_build M2): the controller's opt-in onAudioStarted option and its audio_started listener,
  // and the adapters' new cache keys, taken out first (back to v3's file); German and Portuguese pass no such option.
  [`// an interim transcript's status, LV2), and xAI's for a microphone granted after the start ended (Gate 2 V S2), and both
// for each response's first audio (audio_started; the v3 fix round, review M2), and OpenAI's for the page's lines as system
// items (the v3 live check, fault 1): new keys so browsers fetch them (Spec 165 §4.3, §5.1, §5.3; review FR N3, V R2-M1;
// v0.3 G3; the C2 binding pass).
import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261107-context1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261107-context1";
`,
   `// an interim transcript's status, LV2), and xAI's for a microphone granted after the start ended (Gate 2 V S2): new keys
// so browsers fetch them (Spec 165 §4.3, §5.1, §5.3; review FR N3, V R2-M1; v0.3 G3; the C2 binding pass).
import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261028-live1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261029-gate2";
`],
  [`    respondFor = null, onResponseStarted = null, refuseCalls = false, onAudioStarted = null,
`,
   `    respondFor = null, onResponseStarted = null, refuseCalls = false,
`],
  [`    // - onAudioStarted(responseId): the first audio of a response began to play, where the transport reports it (the v3
    //   fix round, review M2): a host counts a question from then, not from response.created. Evidence, never authority.
    this._onAudioStarted = typeof onAudioStarted === "function" ? onAudioStarted : null;
`,
   ``],
  [`    on("audio_started", (evt) => {
      if (this._onAudioStarted) { try { this._onAudioStarted(evt.response_id || null); } catch (_) { /* an observer only */ } }
    });
`,
   ``],
  // Confirm by voice, v3 (V3_BUILD_BRIEF): the controller's opt-in respondFor, onResponseStarted and refuseCalls options,
  // NO_ACTIONS and ownsResponses(), taken out first (generated from a line diff against the binding pass's file); German
  // and Portuguese pass none of the options. Then A1's additions, as before.
  [`const PENDING = { ok: false, outcome: "pending", spoken: "That's still running. I'll tell you when it's back." };
// Confirm by voice, v3 (the app acts; the voice only talks): a host that refuses every model call (refuseCalls) answers
// one that arrives anyway with this output and asks no reply for it. No tools are offered on either provider.
const NO_ACTIONS = { ok: false, outcome: "not_done", error: "no_model_actions",
  spoken: "Not run: on this voice the app acts, only after he confirms. Nothing was done." };
const LATE_LINE = "Say this briefly, adding nothing: ";
`,
   `const PENDING = { ok: false, outcome: "pending", spoken: "That's still running. I'll tell you when it's back." };
const LATE_LINE = "Say this briefly, adding nothing: ";
`],
  [`    onSessionInfo, onPlaybackDrained = null, pageResponses = false, oncePerItem = false, onUnbound = null, bootstrapTimeoutMs = 0,
    respondFor = null, onResponseStarted = null, refuseCalls = false,
    openingInstruction = OPENING_INSTRUCTION,
`,
   `    onSessionInfo, onPlaybackDrained = null, pageResponses = false, oncePerItem = false, onUnbound = null, bootstrapTimeoutMs = 0,
    openingInstruction = OPENING_INSTRUCTION,
`],
  [`    this._pageResponses = pageResponses;
    // Optional, confirm by voice v3 (V3_BUILD_BRIEF "Asking, per provider"); the direct page passes them, German and
    // Portuguese pass none, so nothing changes for them:
    // - respondFor(itemId): where the page creates every response (OpenAI), each committed item's response waits for the
    //   host's word on it (its server decision, at most the host's own bound): a Promise of {instruction} (the response
    //   is created with that page instruction), {skip: true} (no response for this item: the host speaks for it later), or
    //   null (a normal response). A newer turn of his while it waits supersedes it, as before.
    // - onResponseStarted({response_id, owner, page}): a response started (owner: his item id, where the page made it for
    //   one; page: whether it was a page request of the host's). Evidence of when something started playing, never
    //   authority to act.
    // - refuseCalls: every model function call is answered NO_ACTIONS, with no reply asked, and never passed to the host.
    this._respondFor = typeof respondFor === "function" ? respondFor : null;
    this._onResponseStarted = typeof onResponseStarted === "function" ? onResponseStarted : null;
    this._refuseCalls = refuseCalls === true;
    this._owned = false;             // every response of this session is the page's (the bootstrap said page_responses)
`,
   `    this._pageResponses = pageResponses;
    this._owned = false;             // every response of this session is the page's (the bootstrap said page_responses)
`],
  [`      if (this._once(call) || this._refused(call)) return;
      if (this._refuseCalls) {                                   // v3: no model action, on any provider
        this._outstanding.delete(call.call_id);
        try { this._adapter.sendFunctionOutput(call.call_id, NO_ACTIONS); } catch (_) { /* the transport is closed */ }
        this._onUnbound({ reason: "model_call", response_id: call.response_id || null, name: call.name || null });
        return;
      }
      if (!this._onFunctionCall) {
`,
   `      if (this._once(call) || this._refused(call)) return;
      if (!this._onFunctionCall) {
`],
  [`  sessionId() { return this._sessionId; }

  /** Whether the page creates every response of this session (the bootstrap's page_responses: OpenAI's direct path).
   *  For the direct page (v3); German and Portuguese do not call it. */
  ownsResponses() { return this._owned; }

`,
   `  sessionId() { return this._sessionId; }

`],
  [`    if (!item) this._onUnbound({ reason: "commit_without_item" });
    const respond = (word) => {
      const instruction = word && typeof word.instruction === "string" && word.instruction ? word.instruction : null;
      try {
        this._ask(item, (tag) => (instruction ? this._instruct(instruction, tag) : this._adapter.createResponse(tag)), null, "turn");
      } catch (_) { /* the transport is closed */ }
    };
    if (!this._respondFor || !item) { respond(null); return; }
    // v3: the host's word on this item first (its decision), then one response, or none. A newer turn of his meanwhile
    // supersedes it: it gets no response, exactly as a commit overtaken in the queue.
    const turn = this._turn, generation = this._generation;
    Promise.resolve().then(() => this._respondFor(item)).catch(() => null).then((word) => {
      if (generation !== this._generation || !this._owned || !this._adapter) return;
      if (turn !== this._turn) { this._onUnbound({ reason: "superseded", owner: item, kind: "turn" }); return; }
      if (word && word.skip === true) return;
      respond(word);
    });
  }
`,
   `    if (!item) this._onUnbound({ reason: "commit_without_item" });
    try { this._ask(item, (tag) => this._adapter.createResponse(tag), null, "turn"); } catch (_) { /* the transport is closed */ }
  }
`],
  [`    const f = this._inflight;
    if (this._onResponseStarted) {                               // v3: when it started, never who may act
      const mine = Boolean(f && !f.started && (evt.tag ? evt.tag === f.tag : !this._echoed));
      try { this._onResponseStarted({ response_id: id, owner: mine && f.owner ? f.owner : null, page: mine, kind: mine ? f.kind : null }); }
      catch (_) { /* a host's observer never stops the binding */ }
    }
    const theirs = !this._owned && !evt.tag && this._owed > 0;  // possibly the provider's own reply to a turn of his
`,
   `    const f = this._inflight;
    const theirs = !this._owned && !evt.tag && this._owed > 0;  // possibly the provider's own reply to a turn of his
`],
  [`// Both adapters changed for the playback events and response attribution, OpenAI's again for the response tag on every
// request, both again for how a response's playback ended, and both again for the page's own responses (each response's
// end, and creating one for a committed item), and both for the live probes (OpenAI: a reply's end reported once, LV1; xAI:
// an interim transcript's status, LV2), and xAI's for a microphone granted after the start ended (Gate 2 V S2): new keys
// so browsers fetch them (Spec 165 §4.3, §5.1, §5.3; review FR N3, V R2-M1; v0.3 G3; the C2 binding pass).
import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261028-live1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20261029-gate2";
`,
   `import { OpenAIWebRTCAdapter } from "./adapters/openai-webrtc-adapter.js?v=20261015-managed-end1";
import { XAIWebSocketAdapter } from "./adapters/xai-websocket-adapter.js?v=20260725-transcript1";
`],
  [`// The page's own responses (Spec 165 §5.1 as amended for Robert's C2 decision, 28 Oct 2026: "tie by construction"): a page
// request whose response has not started in this long is let go; so is a started one that has shown no sign of life (no
// output of any response) in RESPONSE_IDLE_MS, or has not finished in RESPONSE_TTL_MS. A bound only lets a request go (its
// response keeps the owner it started with, and a later start of a request let go answers no one); it never names an owner.
const REQUEST_TTL_MS = 10000;
const RESPONSE_IDLE_MS = 20000;
const RESPONSE_TTL_MS = 120000;
// A call from a page response that may not act: what its function output says, so the model's context is true. No response
// is asked for it (review B S3). It says which (Gate 1 n2): overtaken (cancelled at his speech, or his next words began
// while it was in flight), or cut short (ended incomplete or failed, with no speech of his).
const SUPERSEDED = { ok: false, outcome: "not_done", error: "superseded",
  spoken: "Not run: superseded by what he said next. Nothing was done." };
const CUT_SHORT = { ok: false, outcome: "not_done", error: "cut_short",
  spoken: "Not run: the reply was cut short before it could run. Nothing was done." };
// A call passed to the host whose output is not sent yet, when the page must make another reply (live probes, LV4): its
// honest answer for now, as the sentence the voice should say, since the model reads it out word for word (Gate 2 E N2).
// Its result is said later, as a page line.
const PENDING = { ok: false, outcome: "pending", spoken: "That's still running. I'll tell you when it's back." };
const LATE_LINE = "Say this briefly, adding nothing: ";
const LATE_DONE = "That earlier check has finished; its answer is in the conversation.";
`,
   ``],
  [`    onSessionInfo, onPlaybackDrained = null, pageResponses = false, oncePerItem = false, onUnbound = null, bootstrapTimeoutMs = 0,
`,
   `    onSessionInfo,
`],
  [`    this._onPlaybackDrained = onPlaybackDrained;     // optional (Spec 165 §5.3): a host that waits for a response's audio
    // Optional (review W N3): the direct-mode bootstrap POST, and the reading of its answer, aborted after this long (the
    // direct page passes it). At the bound it is the bootstrap's network failure. German and Portuguese pass none: unbounded.
    this._bootstrapTimeoutMs = Number(bootstrapTimeoutMs) > 0 ? Number(bootstrapTimeoutMs) : 0;
    // Optional (Spec 165 §5.1 as amended 28 Oct 2026; Robert's C2 decision, "tie by construction"): a host page that asks
    // for its responses one at a time, each tagged (pageResponses: MC's direct page). Where the bootstrap also says
    // page_responses (a provider eligible for the model's own actions: it names the committed item and creates no response
    // of its own), the page creates every response that may act, one for each committed owner item, and a call acts on
    // that item's words alone. German and Portuguese pass no option: every request is sent at once, untagged, as before.
    this._pageResponses = pageResponses;
    this._owned = false;             // every response of this session is the page's (the bootstrap said page_responses)
    this._queue = [];                // page requests waiting their turn, in order: {kind, owner, turn, tag, send, done}
    this._inflight = null;           // the one page request in flight, from its response.create to its response.done
    this._answers = new Map();       // response id -> {owner: his item id or null, turn, acts}, or null: not the page's
    this._turn = 0;                  // his turns: each speech start and each commit begins a new one
    this._lost = false;              // a page request was let go before it started: from then on no untagged start is ours
    this._owed = 0;                  // where the provider replies itself: its replies to his turns not yet started (G-S1)
    this._utterance = null;          // his utterance so far: "speaking", then "stopped" or "committed" (counted once)
    this._done = new Set();          // replies whose response.done was handled: a later one only informs playback (LV1)
    this._calls = new Set();         // function calls passed to the host, by call_id: each once (LV1)
    this._outstanding = new Map();   // call_id -> {pending}: a call passed to the host whose output is not sent yet (LV4)
    this._repeat = null;             // the reply whose repeated response.done is being handled: its calls are dropped (Q N15)
    this._active = new Map();        // where the provider replies itself (xAI): its replies under way, id -> {seen} (LV3)
    this._speaking = false;          // there: his speech is under way (LV3)
    this._due = 0;                   // there: when his last counted turn ended, until a reply starts (LV3)
    this._holding = false;           // no page request is sent while a start is being read (LV3)
    this._echoed = false;            // the provider has echoed a page request's tag: from then on an untagged start is not ours
    this._tags = 0;
    this._expiry = null;
    this._onUnbound = onUnbound || ((info) => console.warn?.("[realtime-voice] a response bound to nothing", info));
    // Optional (review F2): a host that hears each owner item's completion once (MC's page). A replayed provider event, or
    // a second completion of an item already completed, is not a new turn. German and Portuguese pass no option.
    this._fresh = true;              // the completion being handled is the first of its item
    if (oncePerItem && onUserTurn) this._onUserTurn = (text) => { if (this._fresh) onUserTurn(text); };
`,
   ``],
  [`    const bound = this._bootstrapBound();
`,
   ``],
  [`        ...(bound ? { signal: bound.signal } : {}),
`,
   ``],
  [`      bound?.clear();
      this._setState("idle");
`,
   `      this._setState("idle");
`],
  [`      bound?.clear();
      this._onFatalError({ reason: "bootstrap_rejected", status: resp.status, detail: body.error });
`,
   `      this._onFatalError({ reason: "bootstrap_rejected", status: resp.status, detail: body.error });
`],
  [`    const bootstrap = bound ? await bound.read(resp) : await resp.json();
    if (bound && bootstrap === null) return;          // the bound passed while the answer was read: said already
`,
   `    const bootstrap = await resp.json();
`],
  [`    this._owned = this._pageResponses && bootstrap.page_responses === true;
    // A direct start (pageResponses) ended while its adapter still waits for the microphone permission (Gate 2 V S2): once
    // the request resolves, the adapter asks isCurrent(), stops every track it was given and connects nothing.
    if (this._pageResponses && !this._managedBootstrap) {
      bootstrap.isCurrent = () => generation === this._generation && !["ending", "ended"].includes(this._state);
    }
`,
   ``],
  [`    // The page's own responses (Spec 165 §5.1), first, so a host asking inputOf() from any callback below sees them current.
    on("connected", () => this._reset());
    on("closed", () => this._reset(true));
    on("speech_started", () => { this._turn += 1; this._utterance = "speaking"; this._overtaken(); });
    on("speech_stopped", () => this._ended("stopped"));
    on("output_transcript", () => this._alive());
    on("assistant_started", () => this._alive());
    on("input_item", (evt) => this._committed(evt.item_id || null));
    on("input_transcript", (evt) => { if (this._interim(evt)) evt.completed = false; this._fresh = this._firstCompletion(evt); });
    on("response_started", (evt) => this._started(evt));
    on("response_done", (evt) => this._finished(evt));
`,
   ``],
  [`        this._ask(null, (tag) => this._instruct(this._openingInstruction, tag));
`,
   `        this._adapter.sendContinuationInstruction(this._openingInstruction);
`],
  [`    // How it ended (v0.3 §5.3, G3): drained, barged_in, cancelled, cleared or no_audio, or null when the adapter did not say.
    on("playback_drained", (evt) => { if (this._onPlaybackDrained) this._onPlaybackDrained(evt.response_id || null, evt.outcome || null); });
`,
   ``],
  [`      if (this._once(call) || this._refused(call)) return;
`,
   ``],
  [`        this._sendResult(call, {
          error: "Function bridge unavailable",
`,
   `        this._adapter.sendFunctionResult(call.call_id, {
          error: "Function bridge unavailable",
`],
  [`        this._sendResult(call, output);
`,
   `        this._adapter.sendFunctionResult(call.call_id, output);
`],
  [`        this._sendResult(call, {
          error: error?.message || "COS function failed",
`,
   `        this._adapter.sendFunctionResult(call.call_id, {
          error: error?.message || "COS function failed",
`],
  [`    if (!this._managedBootstrap && this._adapter) this._ask(null, (tag) => this._instruct(CONTINUATION_INSTRUCTION, tag));
  }

  /** The session's id (the server's voice_session_id when it issued one), or null. For a host page (Spec 165 §4.3);
   *  German and Portuguese do not call it. */
  sessionId() { return this._sessionId; }

  /** The session's state (idle, requesting_mic, connecting, active, reconnecting, ending, ended). For a host page (Spec 165
   *  §4.3), so it never reads a private field; German and Portuguese do not call it. */
  state() { return this._state; }

  /** A host's one-off instruction to the voice on the direct path (a holding line, "say this briefly"): true when the
   *  session's transport took it (with pageResponses: when it is sent or waits its turn). Its response answers none of his
   *  inputs. Never on the managed path. German and Portuguese do not call it. */
  speak(instruction) {
    if (this._managedBootstrap || !this._adapter) return false;
    try { this._ask(null, (tag) => this._instruct(instruction, tag)); return true; } catch (_) { return false; }
  }

  /** speak(), for a line that may stop being true before it is said (a holding line; review B N4): {withdraw()} or null
   *  when the transport refused it. withdraw() lets the line go while it still waits its turn (true), never once it is
   *  sent (false). German and Portuguese do not call it. */
  speakLine(instruction) {
    if (this._managedBootstrap || !this._adapter) return null;
    let entry = null;
    try { entry = this._ask(null, (tag) => this._instruct(instruction, tag)); } catch (_) { return null; }
    return { withdraw: () => { const i = this._queue.indexOf(entry); if (i < 0) return false; this._queue.splice(i, 1); return true; } };
  }

  /** The place of his item (the provider's id) in the transcript list the host is given, or null while its words have not
   *  appeared: what the host names it by (review B S3, N2: a commit or call not acted on). German and Portuguese do not call
   *  it. */
  placeOf(id) {
    const order = [...this._items.entries()].sort((a, b) => a[1].firstSeq - b[1].firstSeq);
    const index = order.findIndex(([key]) => key === id);
    return index < 0 ? null : index;
  }

  /** speak(), tracked (Spec 165 §5.3; review FR N3, V note D): resolves with the id of the response this instruction
   *  starts, or null when it has not started within maxMs, or the transport refused it. With pageResponses the response is
   *  known as every page request's is (see _started): by its echoed tag, or as the one page request in flight. A host
   *  passes onPlaybackDrained to learn when that response's audio has played out. German and Portuguese do not call it. */
  speakTracked(instruction, maxMs = 5000) {
    if (this._managedBootstrap || !this._adapter) return Promise.resolve(null);
    return new Promise((resolve) => {
      let timer = null, entry = null;
      try { entry = this._ask(null, (tag) => this._instruct(instruction, tag), (id) => { clearTimeout(timer); resolve(id); }); }
      catch (_) { resolve(null); return; }
      timer = setTimeout(() => { entry.done = null; resolve(null); }, maxMs);   // it keeps its turn; only the wait ends
    });
  }

  /** The owner input item a function call acts on (Spec 165 §5.1 as amended 28 Oct 2026, C2 "tie by construction"). Only
   *  where the page creates every response (pageResponses, and the bootstrap's page_responses). Then:
   *  - each response that may act was created by the page for one committed owner item, named by the provider's commit
   *    (input_audio_buffer.committed's item_id), or is a function result's follow-up, owned by the item of the call it
   *    continues;
   *  - a response is the page's by its echoed tag, or as the one page request in flight; any other response answers no one;
   *  - its calls act only if it completed and no new turn of his began while it was in flight (I5).
   *  No order and no timing names an owner. The call is bound to its response by response_id, and its words are that
   *  item's transcript, joined by the provider's item id alone: {state: "bound", index, text} once it has completed
   *  (index: its place in the transcript list the host is given), {state: "pending"} until then, or null when the call
   *  may act on no owner input. Never the latest input by default. German and Portuguese do not call it. */
  inputOf(call) {
    const r = this._owned && call && call.response_id ? this._answers.get(call.response_id) : null;
    if (!r || !r.owner || r.acts !== true) return null;
    const order = [...this._items.entries()].sort((a, b) => a[1].firstSeq - b[1].firstSeq);
    const index = order.findIndex(([id]) => id === r.owner);
    if (index < 0) return { state: "pending" };
    const item = order[index][1];
    return item.completed ? { state: "bound", index, text: item.text || "" } : { state: "pending" };
  }

  // An interim transcript that says it is completed (LV2: xAI's .completed with status "in_progress", while he still speaks):
  // on the direct path it completes nothing, so the words the page posts, shows and sends with Check are his final ones,
  // never the first fragment. German and Portuguese pass no pageResponses, and hear every completion as before.
  _interim(evt) {
    return this._pageResponses && evt && evt.status === "in_progress";
  }

  // Whether a transcript event completes its item for the first time (read before the event is recorded).
  _firstCompletion(evt) {
    if (!evt.completed || (evt.provider_event_id && this._seenEventIds.has(evt.provider_event_id))) return false;
    const item = this._items.get(evt.item_id);
    return !(item && item.completed);
  }

  // His input committed (OpenAI's input_audio_buffer.committed): a new turn of his. Where the page creates every response,
  // it asks now, in this same tick, for one response owned by the committed item. An earlier committed item still waiting
  // its turn is let go: it never gets a response of its own, so nothing acts on its words (the newest is answered; he says
  // the earlier one again if he needs it). A commit naming no item still gets a response, which may act on no one.
  _committed(item) {
    this._turn += 1;
    if (!this._owned) { this._ended("committed"); return; }
    for (const entry of this._queue.filter((e) => e.kind === "turn")) this._let(entry, "superseded");
    if (!item) this._onUnbound({ reason: "commit_without_item" });
    try { this._ask(item, (tag) => this._adapter.createResponse(tag), null, "turn"); } catch (_) { /* the transport is closed */ }
  }

  // His turn ended (speech_stopped) or was committed. Where the provider creates its own replies (xAI), each turn of his
  // may still get one: counted, once per utterance, not flagged (review G-S1), so a page line's own start can never use up
  // the provider's reply still owed to "Yes.". A commit after its own speech_stopped is the same utterance; one with no
  // stop before it is counted too. Too many only makes a tracked wait end at its bound (never heard): it fails safe.
  _ended(how) {
    if (this._owned) return;
    if (how === "committed" ? this._utterance !== "stopped" : !["stopped", "committed"].includes(this._utterance)) {
      this._owed += 1;
      this._due = Date.now();
    }
    this._utterance = how;
    this._speaking = false;
    this._arm();
  }

  // LV3 (live probes): where the provider replies itself (xAI), his speech overtakes every reply under way, its own and a
  // page line's. One cut by barge-in ends "completed" with no output; one overtaken before its audio gets no response.done
  // at all. Neither is waited on: they stop counting as under way, and a page request in flight is let go (its reply keeps
  // the owner it started with: none). Nothing new is sent while he speaks.
  _overtaken() {
    if (!this._pageResponses || this._owned) return;
    this._speaking = true;
    this._active.clear();
    const f = this._inflight;
    if (f && f.started) { this._inflight = null; this._let(f, "overtaken"); }
    this._arm();
  }

  // LV3: where the provider replies itself (xAI), it silently drops a response.create sent while a reply of its own is under
  // way (3 of 3). So a page request is sent only when none is: not while one of its replies is under way (until its done,
  // his next speech, or RESPONSE_IDLE_MS without a sign of it), not while he speaks, and not in the REQUEST_TTL_MS after his
  // turn ends while its reply may still start. Each wait has its bound, so nothing waits on a done that may never come.
  _blocked(now = Date.now()) {
    if (!this._pageResponses || this._owned) return false;
    return this._holding || this._speaking || this._active.size > 0 || (this._due > 0 && now - this._due < REQUEST_TTL_MS);
  }

  // When _blocked's own bounds would next lift it (ms from now), or null when only an event can (his speech ending).
  _unblockIn(now) {
    if (this._speaking || this._holding) return null;
    const bounds = [...this._active.values()].map((a) => RESPONSE_IDLE_MS - (now - a.seen));
    if (this._due > 0) bounds.push(REQUEST_TTL_MS - (now - this._due));
    return bounds.length ? Math.max(0, Math.min(...bounds)) : null;
  }

  // A response this controller asks for: his committed item's (turn), a function result's follow-up (follow), or the
  // page's own line, the opening or the continuation (line). Every response.create the controller sends goes through here.
  // Without pageResponses it is sent at once, untagged, as before. With it, it is tagged and waits its turn: one page
  // request is in flight at a time, from its response.create until that response is done. Throws if the transport refuses
  // it at once.
  _ask(owner, send, done = null, kind = "line", call = null) {
    if (!this._pageResponses) { send(null); return { done }; }
    const entry = { kind, owner, turn: this._turn, tag: \`minimoi-\${++this._tags}\`, send, done, at: 0, started: false, id: null,
      call };
    this._queue.push(entry);
    this._pump();
    if (entry.refused) throw new Error("Voice transport refused the request");
    return entry;
  }

  // Where the page creates every response (OpenAI's direct path), its lines go as system items: sent as his words, the
  // model could not tell the app's "Saved." from a claim he asked it to make, and refused it (the v3 live check, 31 Oct,
  // fault 1: 2 of 2; as system items, "Saved."). Everywhere else the bytes are as before.
  _instruct(text, tag) {
    if (this._owned) this._adapter.sendContinuationInstruction(text, tag, "system");
    else if (tag) this._adapter.sendContinuationInstruction(text, tag); else this._adapter.sendContinuationInstruction(text);
  }

  // A function result: its follow-up is owned by the item of the call it continues (V R2-M1, R2-S1).
  _sendResult(call, output) {
    const r = call && this._answers.get(call.response_id);
    const entry = this._ask(r ? r.owner : null, (tag) => {
      if (tag) this._adapter.sendFunctionResult(call.call_id, output, tag); else this._adapter.sendFunctionResult(call.call_id, output);
    }, null, "follow", call ? { id: call.call_id, output } : null);
    return entry;
  }

  // LV4 (live probes, oa2): OpenAI spoke its own placeholder ("Waiting for the tool result, please politely inform the user
  // that this tool call is still running …") when the page made a reply for his next words while a call it had passed on had
  // no output yet. So before the page makes any other reply, every such call is answered, honestly, with PENDING (no reply
  // is asked for that output), and its real result, when it lands, is said as a page line, which answers none of his inputs
  // (§5.1's pending path). A follow-up that carries a call's result sends that output itself, as before.
  _settleCalls(entry) {
    for (const [id, held] of this._outstanding) {
      if (held.pending || (entry.call && id === entry.call.id)) continue;
      held.pending = true;
      try { this._adapter.sendFunctionOutput(id, PENDING); } catch (_) { /* the transport is closed */ }
    }
    if (!entry.call) return;
    const held = this._outstanding.get(entry.call.id);
    this._outstanding.delete(entry.call.id);
    if (!held || !held.pending || entry.kind !== "follow") return;
    const out = entry.call.output, said = out && typeof out.spoken === "string" ? out.spoken.trim() : "";
    entry.kind = "line"; entry.owner = null;
    entry.send = (tag) => this._instruct(LATE_LINE + (said || LATE_DONE), tag);
  }

  // The next page request goes once none is in flight. A request in flight past its bound is let go first. His committed
  // item's request goes only while no newer turn of his has begun; otherwise it is let go (he is speaking again: the commit
  // that ends it asks for its own response).
  _pump() {
    const f = this._inflight;
    if (f && this._overdue(f, Date.now())) {
      this._inflight = null;
      if (!f.started) this._lost = true;
      this._let(f, f.started ? "unfinished" : "never_started");
    }
    for (const [id, a] of this._active) if (Date.now() - a.seen >= RESPONSE_IDLE_MS) this._active.delete(id);
    if (this._due > 0 && Date.now() - this._due >= REQUEST_TTL_MS) this._due = 0;
    while (!this._inflight && this._queue.length && !this._blocked()) {
      const entry = this._queue.shift();
      if (entry.kind === "turn" && entry.turn !== this._turn) { this._let(entry, "superseded"); continue; }
      entry.turn = this._turn; entry.at = Date.now();
      this._inflight = entry;
      this._settleCalls(entry);                                  // LV4: no reply while a call passed on has no output
      try { entry.send(entry.tag); } catch (_) { this._inflight = null; entry.refused = true; this._let(entry, "refused"); }
    }
    this._arm();
  }

  // One timer for the request in flight, so a bound passes even when no provider event comes. Unreferenced where the
  // runtime allows it (node's tests); cleared when the request settles and when the transport closes.
  // Whether the request in flight is past its bound: not started in REQUEST_TTL_MS; started, and no output of any response
  // for RESPONSE_IDLE_MS (review B N5), or not finished in RESPONSE_TTL_MS.
  _overdue(f, now) {
    return f.started ? now - f.seen >= RESPONSE_IDLE_MS || now - f.at >= RESPONSE_TTL_MS : now - f.at >= REQUEST_TTL_MS;
  }

  // Some response's output (its transcript, its audio): the started request in flight is alive. One page request is in
  // flight at a time; output of a response that is not the page's only keeps the wait going, never names an owner.
  _alive() {
    const f = this._inflight;
    for (const a of this._active.values()) a.seen = Date.now();
    if (f && f.started) { f.seen = Date.now(); this._arm(); }
  }

  _arm() {
    clearTimeout(this._expiry);
    this._expiry = null;
    const f = this._inflight;
    const now = Date.now();
    const waits = !f && this._queue.length && this._blocked(now) ? this._unblockIn(now) : null;   // LV3: a page request waiting
    if (!f && waits === null) return;
    const left = !f ? waits : f.started ? Math.min(RESPONSE_IDLE_MS - (now - f.seen), RESPONSE_TTL_MS - (now - f.at))
      : REQUEST_TTL_MS - (now - f.at);
    this._expiry = setTimeout(() => { this._expiry = null; this._pump(); }, Math.max(0, left));
    if (this._expiry && typeof this._expiry.unref === "function") this._expiry.unref();
  }

  // A page request let go: its wait ends with no response, and it answers no one.
  _let(entry, reason) {
    const i = this._queue.indexOf(entry);
    if (i >= 0) this._queue.splice(i, 1);
    if (entry.done) { const done = entry.done; entry.done = null; done(null); }
    if (this._owned && entry.kind !== "line") this._onUnbound({ reason, owner: entry.owner || null, kind: entry.kind });
  }

  // The transport opened or closed: every page request is dropped. At close (End, the page leaving, the provider closing)
  // each one owned by his item is named (Gate 1 n3), as a request let go is, so the reveal can say it was not acted on.
  _reset(closing = false) {
    const pending = this._inflight ? [this._inflight, ...this._queue] : this._queue.slice();
    this._queue = []; this._inflight = null; this._lost = false; this._echoed = false; this._owed = 0; this._utterance = null;
    this._done = new Set(); this._calls = new Set(); this._active = new Map(); this._speaking = false; this._due = 0;
    this._outstanding = new Map();
    for (const entry of pending) if (entry.done) { const done = entry.done; entry.done = null; done(null); }
    if (closing && this._owned) for (const entry of pending) {
      if (entry.kind !== "line") this._onUnbound({ reason: "closed", owner: entry.owner || null, kind: entry.kind });
    }
    this._arm();
  }

  // A response started (response.created). It is the page's when it echoes the tag of the page request in flight, or, with
  // no tag, while that request has not started yet and no tag has been echoed in this session: it is then that request's,
  // owned as the request is. Any other response (none in flight, one too many, another tag, or no tag once the provider has
  // shown it echoes them) answers no one; where the page creates every response it is logged. Once a request has been let
  // go before it started, no untagged start can be told from that request's late one, for the rest of the session (review
  // B S1): it settles the request in flight but answers no one ("say it again"); a tagged one still binds exactly. Where the
  // provider creates its own replies (xAI), an untagged start while a turn of his may still get the provider's reply cannot
  // be told from that reply (review B S2): it settles the request in flight but resolves no wait (a tracked summary then
  // ends at its bound, never heard). The replies still owed are counted, never flagged (review G-S1): such a start leaves
  // the count as it is (it was that reply or the request's own, and the other can still come); an untagged start with no
  // request of the page's to be is one of them, and the count goes down by one.
  _started(evt) {
    if (!this._pageResponses) return;
    const id = evt.response_id || null;
    if (id && this._answers.has(id)) return;                     // its start was already seen
    this._holding = true;
    try { this._pump(); } finally { this._holding = false; }     // a request past its bound is let go first; none is sent now
    const f = this._inflight;
    const theirs = !this._owned && !evt.tag && this._owed > 0;  // possibly the provider's own reply to a turn of his
    if (!this._owned && !evt.tag) this._due = 0;                // a reply has started: his turn's is no longer to come (LV3)
    if (evt.tag) this._echoed = true;
    if (!f || f.started || (evt.tag ? evt.tag !== f.tag : this._echoed)) {
      if (id) this._answers.set(id, null);
      if (theirs) this._owed -= 1;                                // one of the provider's replies still owed has started
      if (!this._owned && id) this._active.set(id, { seen: Date.now() });   // the provider's own reply, under way (LV3)
      if (this._owned) this._onUnbound({ reason: !f ? "unrequested" : f.started ? "one_too_many" : evt.tag ? "another_tag" : "untagged",
        response_id: id });
      this._arm();
      return;
    }
    const unsure = !evt.tag && this._lost;
    if (unsure && this._owned) this._onUnbound({ reason: "after_lost_request", response_id: id });
    f.started = true; f.id = id; f.at = f.seen = Date.now();
    if (id) this._answers.set(id, { owner: unsure ? null : f.owner, turn: f.turn, acts: null });
    this._arm();
    if (f.done) { const done = f.done; f.done = null; done(unsure || theirs ? null : id); }
  }

  // A response is done (response.done, before its function calls are passed on). Its calls act only if it completed and no
  // new turn of his began while it was in flight: one cancelled at his barge-in, cut short, or overtaken by his next words
  // is refused, never re-bound. The page request it answered is settled, and the next one goes.
  // A second response.done for a reply already done (live probes, LV1: OpenAI sends one, cancelled with turn_detected and
  // the same output, its function calls included, when he speaks while the finished reply's audio still plays) changes
  // nothing and dispatches nothing: every call it carries is dropped (_once), the same calls as already handled and a
  // call first seen there as never dispatched (Gate 2 Q N15). The adapter alone says what it means for playback
  // (barged_in, v0.3 G3).
  _finished(evt) {
    if (!this._pageResponses) return;
    const id = evt.response_id || null;
    this._repeat = id && this._done.has(id) ? id : null;           // the calls passed on right after this done are its own
    if (id && this._done.has(id)) return;
    if (id) this._done.add(id);
    const r = id ? this._answers.get(id) : null;
    if (r && r.acts === null) {
      r.acts = evt.status === "completed" && r.turn === this._turn;
      // Why it may not act (Gate 1 n2): his speech overtook it (a new turn of his, or cancelled at his barge-in), or it was cut
      // short (incomplete or failed) with no speech of his.
      if (!r.acts) r.why = r.turn !== this._turn || evt.status === "cancelled" ? "overtaken" : "cut_short";
    }
    const ended = id !== null && this._active.delete(id);           // the provider's own reply is no longer under way (LV3)
    const f = this._inflight;
    if (f && f.started && f.id === id) { this._inflight = null; this._pump(); }
    else if (ended) this._pump();
  }

  // Each function call is passed to the host once, by its call_id (LV1): the same call repeated in a later response.done is
  // dropped, so it is never dispatched twice, nor answered twice, nor followed up twice. Only where the page asks for its
  // own responses; German never gets here with a call.
  _once(call) {
    if (!this._pageResponses || !call || !call.call_id) return false;
    if (this._calls.has(call.call_id)) return true;
    this._calls.add(call.call_id);
    // A call first seen in a repeated response.done (OpenAI's second, cancelled at his speech; Gate 2 Q N15): never
    // dispatched, as LV1 says of that done. It is answered not run (his speech overtook that reply), with no reply asked.
    if (call.response_id && call.response_id === this._repeat) {
      const r = this._answers.get(call.response_id);
      try { this._adapter.sendFunctionOutput(call.call_id, SUPERSEDED); } catch (_) { /* the transport is closed */ }
      if (this._owned) this._onUnbound({ reason: "superseded_call", response_id: call.response_id, owner: (r && r.owner) || null, why: "overtaken" });
      return true;
    }
    this._outstanding.set(call.call_id, { pending: false });     // until its output is sent (LV4)
    return false;
  }

  // A call from a page response that may not act (cancelled, cut short or overtaken by his speech): nothing is dispatched,
  // and no follow-up is asked for it; the response that answers his newer words is the one that acts. Its function output
  // says it did not run, so the model's context is true (review B S3), and the host is told (onUnbound), so it can show
  // which of his turns was not acted on.
  _refused(call) {
    const r = this._pageResponses && call && call.response_id ? this._answers.get(call.response_id) : null;
    if (!r || r.acts !== false) return false;
    this._outstanding.delete(call.call_id);                     // answered here: not run
    const why = r.why === "cut_short" ? "cut_short" : "overtaken";
    try { this._adapter.sendFunctionOutput(call.call_id, why === "cut_short" ? CUT_SHORT : SUPERSEDED); } catch (_) { /* the transport is closed */ }
    this._onUnbound({ reason: "superseded_call", response_id: call.response_id, owner: r.owner || null, why });
    return true;
  }

  // The opt-in bootstrap bound (review W N3): {signal, clear, read(resp)}, or null when none was asked for (German and
  // Portuguese) or on the managed path. Past the bound the request, or the reading of its answer, is aborted and the start
  // fails as the bootstrap's network failure; read() then answers null (the failure already said).
  _bootstrapBound() {
    if (!this._bootstrapTimeoutMs || this._managedBootstrap || typeof AbortController !== "function") return null;
    const abort = new AbortController();
    let timer = setTimeout(() => { timer = null; abort.abort(); }, this._bootstrapTimeoutMs);
    if (timer && typeof timer.unref === "function") timer.unref();
    const clear = () => { if (timer) clearTimeout(timer); timer = null; };
    return {
      signal: abort.signal, clear,
      read: async (resp) => {
        try { return await resp.json(); }
        catch (err) {
          if (!abort.signal.aborted) throw err;
          this._setState("idle");
          this._onFatalError({ reason: "bootstrap_network_error", detail: "the server did not answer in time" });
          return null;
        } finally { clear(); }
      },
    };
`,
   `    if (!this._managedBootstrap) this._adapter?.sendContinuationInstruction(CONTINUATION_INSTRUCTION);
`],
  [`    // A direct start ended while its bootstrap was in flight (Gate 2 Q S3: endSession advanced the generation): it never
    // builds an adapter, connects or takes the microphone. The host is told the session it was given, so it ends it there.
    if (this._pageResponses && generation !== this._generation) {
      if (bootstrap && bootstrap.voice_session_id) this._onSessionInfo({ provider: bootstrap.provider, model: bootstrap.model,
        voice_session_id: bootstrap.voice_session_id, voice_notices: [] });
      return;
    }
`,
   ``],
  [`      if(this._pageResponses)++this._generation;   // a direct-path end also stops a start still in flight (Gate 2 Q S3)
`,
   ``],
  // #776: the transcriber's logprobs become a confidence on the turn. German sends none, so the turn is unchanged.
  [`/** Mean token probability, 0 to 1. Matches core/realtime_voice/command_gate.py score_from_logprobs. */
export function scoreFromLogprobs(rows) {
  if (!Array.isArray(rows) || rows.length === 0) return undefined;
  const values = [];
  for (const row of rows) {
    const n = row && typeof row === "object" ? row.logprob : undefined;
    if (typeof n === "number" && Number.isFinite(n)) values.push(n);
  }
  if (!values.length) return undefined;
  const score = Math.exp(values.reduce((sum, n) => sum + n, 0) / values.length);
  if (!Number.isFinite(score)) return undefined;
  return Math.min(1, Math.max(0, score));
}

`,
   ``],
  [`    const score = scoreFromLogprobs(evt.logprobs);
    const existing = this._items.get(evt.item_id);
    if (!existing) {
      this._items.set(evt.item_id, {
        speaker, text: evt.text, completed: evt.completed, firstSeq: this._seq++,
        ...(score !== undefined ? { confidence: score } : {}),
      });
    } else {
      existing.text = evt.is_delta ? existing.text + evt.text : evt.text;
      existing.completed = existing.completed || evt.completed;
      if (score !== undefined) existing.confidence = score;
    }
    // Optional host-owned display only. Never authorizes or persists an action.
    // confidence is present only when the transcriber sent logprobs (#776).
    this._onTranscriptUpdate([...this._items.values()]
      .sort((a,b) => a.firstSeq-b.firstSeq)
      .map(t => ({speaker:t.speaker,text:t.text,completed:t.completed,
        ...(typeof t.confidence === "number" ? {confidence: t.confidence} : {})})));
`,
   `    const existing = this._items.get(evt.item_id);
    if (!existing) {
      this._items.set(evt.item_id, {
        speaker, text: evt.text, completed: evt.completed, firstSeq: this._seq++,
      });
    } else {
      existing.text = evt.is_delta ? existing.text + evt.text : evt.text;
      existing.completed = existing.completed || evt.completed;
    }
    // Optional host-owned display only. Never authorizes or persists an action.
    this._onTranscriptUpdate([...this._items.values()]
      .sort((a,b) => a.firstSeq-b.firstSeq)
      .map(t => ({speaker:t.speaker,text:t.text,completed:t.completed})));
`],
];
let n = 0;

const source = fs.readFileSync(PATH, 'utf8');
{
  let before = source;
  for (const [now, then] of CONTROLLER) { assert.equal(before.split(now).length, 2, now.slice(0, 60)); before = before.replace(now, then); }
  assert.equal(crypto.createHash('sha256').update(before).digest('hex'), BEFORE);   // nothing else changed
  n++;
}
// The adapters: exactly the additions below, nothing else (each taken out, the file is its 93bf00c6 bytes).
const ADAPTERS = {
  'adapters/xai-websocket-adapter.js': ['afe83aa8aae73e4b47d6eaa920f8893932cf4bf04ee225e0918db06d5db3afbf', [
  // 30 Dec 2026, a lesson on several models: what a measurement may listen to, and released().
  [`    this.measure?.microphone(this._micStream, this._audioContext);   // it only listens (realtime-measure.js); MC and CoS set none
    source.connect(this._processor);
`,
   `    source.connect(this._processor);
`],
  [`  // Whether nothing of this call is left on this side: the microphone given back and the socket fully closed (3 is
  // CLOSED; closing takes a round trip). A lesson starts its next call only then.
  released() {
    return !this._micStream && (!this._ws || this._ws.readyState === 3);
  }

  end(reason) {
    clearTimeout(this._connectTimer);
`,
   `  end(reason) {
    clearTimeout(this._connectTimer);
`],
  [`    source.connect(this._audioContext.destination);
    this.measure?.playing(source, this._audioContext);
    this._playbackSources.add(source);
`,
   `    source.connect(this._audioContext.destination);
    this._playbackSources.add(source);
`],
  // 30 Dec 2026, the voice defects (specs/voice-defects-2026-12-30.md), taken out first: it connects with
  // requested_model, plays nothing more of a reply he spoke over, and names a provider error's code.
  [` * auto-truncate assistant audio on interruption -- this adapter stops
 * playback itself and never plays the interrupted response's later
 * chunks (build spec Section 9's barge-in requirement). It sends the
 * provider no cancel event: that xAI's protocol has one is not
 * established here, so xAI may go on generating (and billing) a reply
 * nobody hears.
`,
   ` * auto-truncate assistant audio on interruption -- this adapter must
 * manage that itself (stop playback immediately, cancel the in-flight
 * response) per build spec Section 9's barge-in requirement.
`],
  [`    this._replying = false;          // a response was created and is not done yet
    this._cut = new Set();           // ids of responses he spoke over: no later audio of theirs is played
`,
   ``],
  [`    // credentials: {ephemeral_token, requested_model, session_config} from
    // the bootstrap response. The URL takes requested_model, always a real
    // id; served_model is for the record and may say "unknown". Browsers
    // cannot set WebSocket headers, so the token travels as a
    // Sec-WebSocket-Protocol entry ("xai-client-secret." prefix), per xAI's
    // documented browser pattern.
    // The controller says whether the call this start belongs to is still wanted (Gate 2 V S2).
`,
   `    // credentials: {ephemeral_token, model, session_config} from the
    // bootstrap response. Browsers cannot set WebSocket headers, so the
    // token travels as a Sec-WebSocket-Protocol entry
    // ("xai-client-secret." prefix), per xAI's documented browser pattern.
    // A host that may end a start before the microphone is granted says so (isCurrent: the direct page only; Gate 2 V S2).
`],
  [`      \`wss://api.x.ai/v1/realtime?model=\${encodeURIComponent(credentials.requested_model)}\`,
`,
   `      \`wss://api.x.ai/v1/realtime?model=\${encodeURIComponent(credentials.model)}\`,
`],
  [`    if (!this._audioContext) throw new Error("ended_before_capture");   // end() ran meanwhile and released everything
`,
   ``],
  [`        // Manual barge-in (Section 9/11): stop what is queued, and drop what
        // still arrives of the replies under way. A reply already done keeps
        // no mark: all its audio is here, and _stopPlayback() stops it.
        if (this._replying) this._cut.add(this._responseId);
        for (const [id, r] of this._responses) if (id && !r.done) this._cut.add(id);
`,
   `        // Manual barge-in: xAI's WebSocket transport does not
        // auto-truncate playback the way OpenAI's WebRTC transport does
        // (Section 9/11) -- stop immediately and let the server's
        // response.cancelled (if sent) or a fresh response supersede it.
`],
  [`        this._replying = true;
        this._cut.delete(null);      // a new reply without an id is not the one he spoke over
`,
   ``],
  [`        if (this._cut.has(event.response_id || this._responseId)) break;
`,
   ``],
  [`        if (!event.response?.id || event.response.id === this._responseId) this._replying = false;
`,
   ``],
  [`          code: event.error?.code || null,
`,
   ``],
    [`  // A line for the model to see, with no response asked for. Only the direct page's typed-during-a-call note uses it.
  addContextItem(text) {
    this._ws?.send(JSON.stringify({
      type: "conversation.item.create",
      item: { type: "message", role: "user", content: [{ type: "input_text", text }] },
    }));
  }

`,
     ``],
  [`        // The v3 fix round (review M2): each response's first audio, for a host that counts a question from it. Nothing
        // listens unless a host passes onAudioStarted to the controller; German and Portuguese do not.
        if (event.response_id && event.response_id !== this._sounding) {
          this._sounding = event.response_id;
          this._emit("audio_started", { response_id: event.response_id });
        }
`,
   ``],
  [`    // A host that may end a start before the microphone is granted says so (isCurrent: the direct page only; Gate 2 V S2).
    this._isCurrent = typeof credentials.isCurrent === "function" ? credentials.isCurrent : null;
`,
   ``],
  [`    if (this._isCurrent && !this._isCurrent()) {       // ended while the permission prompt was open: release it at once
      for (const track of this._micStream.getTracks()) track.stop();
      this._micStream = null;
      throw new Error("ended_before_capture");
    }
`,
   ``],
  [`    this._responses = new Map();     // response id -> {sources, done, audio, status}: which response each chunk of audio belongs to
`,
   ``],
  [`  // Spec 165 §5.3: playback_drained {response_id, outcome} once a response is done and every chunk of its audio has played
  // out (or was stopped at barge-in); a response with no audio drains at its end. The outcome names how it ended (v0.3, G3):
  // drained (completed, and its audio played to the end), barged_in (stopped at his speech), cancelled (the provider
  // cancelled it, or ended it incomplete or failed), no_audio; or none claimed (null) when xAI gave no status.
  // Nothing listens unless a host passes onPlaybackDrained to the controller; German and Portuguese do not.
  _response(id) {
    const key = id || this._responseId || null;
    if (!this._responses.has(key)) this._responses.set(key, { sources: 0, done: false, audio: false, status: null });
    return [key, this._responses.get(key)];
  }

  _drainedIf(key, outcome = null) {
    const r = this._responses.get(key);
    if (r && r.done && r.sources <= 0) {
      this._responses.delete(key);
      const cut = ["cancelled", "incomplete", "failed"].includes(r.status);
      this._emit("playback_drained", { response_id: key,
        outcome: outcome || (cut ? "cancelled" : !r.audio ? "no_audio" : r.status === "completed" ? "drained" : null) });
    }
  }

`,
   ``],
  [`  }

  // Spec 165 §5.1 as amended (C2 by construction): a response the page asks for itself. xAI is not eligible for the page's
  // own responses until A4 shows it names the committed item and creates none of its own; nothing calls this until then.
  createResponse() {
    this._ws?.send(JSON.stringify({ type: "response.create" }));
  }

  // Spec 165 §5.1 (C2 by construction; review B S3): a function output that asks for no response, for a call that may not
  // act. Only a host that asks for its own responses calls it; German never does.
  sendFunctionOutput(callId, output) {
    this._ws?.send(JSON.stringify({
      type: "conversation.item.create",
      item: { type: "function_call_output", call_id: callId, output: typeof output === "string" ? output : JSON.stringify(output) },
    }));
`,
   ``],
  [`      case "response.created":
        this._responseId = event.response?.id || null;
        this._emit("response_started", { response_id: this._responseId });
        break;
      // Spec 165 §5.1: the owner input item a response answers (if xAI sends this OpenAI-shaped event; not verified).
      case "input_audio_buffer.committed":
        this._emit("input_item", { item_id: event.item_id || null });
        break;
`,
   ``],
  [`        this._playAudioChunk(event.delta || event.audio, event.response_id);
`,
   `        this._playAudioChunk(event.delta || event.audio);
`],
  [`        // Spec 165 §5.1 (C2 by construction): the response's end and how it ended, before its function calls are passed on.
        this._emit("response_done", { response_id: event.response?.id || this._responseId || null, status: event.response?.status || null });
`,
   ``],
  [`              response_id: event.response?.id || this._responseId || null,
`,
   ``],
  [`        }
        {
          const [key, r] = this._response(event.response?.id);
          r.done = true;
          // Cut short: cancelled, incomplete or failed is never heard to the end (review L N9). Only a response whose status
          // says completed is drained once its audio has played; with no status (xAI's status field is not verified) no
          // outcome is claimed (review W N1).
          r.status = event.response?.status || null;
          this._drainedIf(key);
`,
   ``],
  [`  _playAudioChunk(base64Audio, responseId) {
`,
   `  _playAudioChunk(base64Audio) {
`],
  [`    const [key, owner] = this._response(responseId);
    owner.sources += 1;
    owner.audio = true;
    source.addEventListener("ended", () => {
      this._playbackSources.delete(source);
      if (owner.sources > 0) { owner.sources -= 1; this._drainedIf(key); }
    }, { once: true });
`,
   `    source.addEventListener("ended", () => this._playbackSources.delete(source), { once: true });
`],
  [`    const cut = [...this._responses].filter(([, r]) => r.sources > 0).map(([key]) => key);
`,
   ``],
  [`    for (const key of cut) {                                // stopped at barge-in: what was queued is not going to play
      const r = this._responses.get(key);
      if (r) { r.sources = 0; r.done = true; this._drainedIf(key, "barged_in"); }
    }
`,
   ``],
  [`      case "conversation.item.input_audio_transcription.completed":
        // LV2 (live probes): xAI sends its interim transcripts as .completed with status "in_progress" (2 to 5 an utterance),
        // then the final one with status "completed". The status is passed on; only a host on the direct path reads it.
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false,
          completed: true, provider_event_id: event.event_id, status: event.status || null,
          ...(Array.isArray(event.logprobs) ? { logprobs: event.logprobs } : {}),
        });
`,
   `      case "conversation.item.input_audio_transcription.completed":
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false,
          completed: true, provider_event_id: event.event_id,
        });
`],
  ]],
  'adapters/openai-webrtc-adapter.js': ['dae118fd252add9a80755a363d64ce6b4ef377b004d177e8dc10bba5a3c274a7', [
  // 30 Dec 2026, a lesson on several models: what a measurement may listen to, and released().
  [`      this._remoteAudioEl.srcObject = event.streams[0];
      this.measure?.speaker(event.streams[0]);         // it only listens (realtime-measure.js); MC and CoS set none
`,
   `      this._remoteAudioEl.srcObject = event.streams[0];
`],
  [`    this._watchMic();
    this.measure?.microphone(this._micStream);

    this._dc =`,
   `    this._watchMic();

    this._dc =`],
  [`      this._micDownSince = (track.muted || track.readyState === "ended") ? this._micDownSince : null;
      this._watchMic();
      this.measure?.microphone(stream);
`,
   `      this._micDownSince = (track.muted || track.readyState === "ended") ? this._micDownSince : null;
      this._watchMic();
`],
  [`  // Whether nothing of this call is left on this side: no live microphone track and a closed connection. A lesson starts
  // its next call only then.
  released() {
    const live = (this._micStream?.getTracks() || []).some((track) => track.readyState === "live");
    return !live && (!this._pc || this._pc.connectionState === "closed" || this._pc.signalingState === "closed");
  }

  end(reason) {
    this.stopCapture();
`,
   `  end(reason) {
    this.stopCapture();
`],
  // 30 Dec 2026, the voice defects (specs/voice-defects-2026-12-30.md), taken out first: it asks isCurrent()
  // after every wait of a start.
  [`    // credentials: {client_secret} from the bootstrap response; the secret is already bound to the model asked for.
    // isCurrent, from the controller: false once the call has ended. Asked after every wait below, so a start that was
    // ended releases the microphone and opens nothing.
    const current = () => !credentials.isCurrent || credentials.isCurrent();
`,
   `    // credentials: {client_secret, model} from the bootstrap response.
`],
  [`    }
    if (!current()) {
`,
   `    }
    if (credentials.isCurrent && !credentials.isCurrent()) {
`],
  [`    await this._pc.setLocalDescription(offer);
    if (!current()) return;
`,
   `    await this._pc.setLocalDescription(offer);
`],
  [`        const answer = await credentials.exchangeSdp(offer.sdp);
        this._emit("session_identity", {session_id: answer.session_id});
        if (!current()) {
`,
   `        if (credentials.isCurrent && !credentials.isCurrent()) return;
        const answer = await credentials.exchangeSdp(offer.sdp);
        this._emit("session_identity", {session_id: answer.session_id});
        if (credentials.isCurrent && !credentials.isCurrent()) {
`],
  [`    }
    if (!current()) return;
`,
   `    }
`],
  [`    if (!current()) return;
`,
   ``],
    // 4 Dec 2026 walk tests: a lost connection is reported as closed, so the call ends visibly.
    [`// The owner's walk tests, 4 Dec 2026: a network change (home Wi-Fi to cellular) broke the call with nothing said, and the
// page went on as if it were live ("You seem completely gone"). A connection that fails, or stays disconnected this long,
// is reported as closed, so the controller ends the call visibly and what was said is kept.
const CONNECTION_GRACE_MS = 6000;

`,
     ``],
    [`    this._pc.addEventListener?.("connectionstatechange", () => this._watchConnection());
`,
     ``],
    [`  // A lost connection (failed, or disconnected past the grace) ends the transport and says so once. After end() the
  // connection reads "closed" and no state change is reported, so nothing here runs twice.
  _watchConnection() {
    const pc = this._pc;
    clearTimeout(this._lostTimer);
    this._lostTimer = null;
    if (!pc || this._lost) return;
    if (pc.connectionState === "failed") this._connectionLost();
    else if (pc.connectionState === "disconnected") {
      this._lostTimer = setTimeout(() => { if (this._pc === pc && pc.connectionState === "disconnected") this._connectionLost(); },
        CONNECTION_GRACE_MS);
    }
  }

  _connectionLost() {
    if (this._lost) return;
    this._lost = true;
    this.stopCapture();
    this._dc?.close();
    this._pc?.close();
    this._emit("closed", { reason: "connection_lost" });
  }

`,
     ``],
    // #799 (the owner's screen-sleep test, 5 Dec 2026): the line, microphone and audio watches, and their diagnostics.
    [`// #799, the owner's screen-sleep test (5 Dec 2026): the call stayed "connected" for 11 minutes while nothing was heard either
// way, and the page went on as if it were live. Three watches run while the call is open, sampled every HEALTH_EVERY_MS:
// - the line: nothing in on the connection for STALL_MS (no bytes, and no answer to the connection's own consent checks),
//   or no audio packets out. Silence is not a stall: a quiet owner's microphone still sends audio, and the far end still
//   sends its reports and answers its checks, so any length of nobody talking goes on (the controller's quiet check, not
//   this, decides when a long quiet ends a call);
// - the microphone: muted or ended by the phone (a locked screen, a phone call, Siri). It is asked for again when the page
//   is shown; still not back after MIC_LOST_MS (a minute, the owner's rule) the line is reported lost;
// - the call's audio: paused by the phone, played again when the page is shown.
// A lost line is reported like connection_lost, so the walk reconnects and the direct page ends visibly. Each change is
// also a "diagnostic" event (state, never content), which a host page may send to its server's log.
const HEALTH_EVERY_MS = 2000;
const STALL_MS = 15000;
const MIC_LOST_MS = 60000;
const MIC_RETRY_MS = 10000;

`,
     ``],
    [`    this._pc.addEventListener?.("connectionstatechange", () => this._health());
    this._pc.addEventListener?.("iceconnectionstatechange", () => this._diag("ice", { state: this._pc?.iceConnectionState }));
`,
     ``],
    [`      this._watchAudio();
`,
     ``],
    [`  // #799: the three watches (see HEALTH_EVERY_MS). They start when the connection first reads "connected" and stop by
  // themselves once the transport is closed or reported lost; nothing here closes anything except through _connectionLost.
  _diag(kind, detail = {}) {
    if (this._lost || this._pc?.connectionState === "closed") return;
    try { this._emit("diagnostic", { kind, ...detail, at: Date.now() }); } catch (_) { /* a host's sink never breaks the call */ }
  }

  _health() {
    const pc = this._pc;
    if (!pc) return;
    this._diag("connection", { state: pc.connectionState });
    if (pc.connectionState !== "connected" || this._healthTimer || typeof pc.getStats !== "function") return;
    const now = Date.now();
    this._line = { inBytes: -1, outPackets: -1, inAt: now, outAt: now, sampledAt: now, stalled: null };
    this._onVisible = () => {
      this._diag("visibility", { state: document.visibilityState });
      if (document.visibilityState === "visible") { this._recoverMic(); this._resumeAudio(); }
    };
    document.addEventListener?.("visibilitychange", this._onVisible);
    this._healthTimer = setInterval(() => this._sample(pc), HEALTH_EVERY_MS);
  }

  _stopHealth() {
    clearInterval(this._healthTimer);
    this._healthTimer = null;
    if (this._onVisible) document.removeEventListener?.("visibilitychange", this._onVisible);
    this._onVisible = null;
  }

  async _sample(pc) {
    if (this._pc !== pc || this._lost || pc.connectionState === "closed") { this._stopHealth(); return; }
    let inBytes = 0, outPackets = 0, transport = false;
    try {
      const report = await pc.getStats();
      report.forEach((r) => {
        if (r.type === "transport") { transport = true; inBytes += Number(r.bytesReceived) || 0; }
        if (r.type === "outbound-rtp" && (r.kind || r.mediaType) === "audio") outPackets += Number(r.packetsSent) || 0;
      });
      // The pair in use: its bytes where the browser gives no transport entry, and always its consent checks (the far
      // end answers every few seconds while the line is up, talking or not), so a quiet line never reads as dead.
      report.forEach((r) => {
        if (r.type !== "candidate-pair" || !(r.nominated || r.selected) || r.state !== "succeeded") return;
        if (!transport) inBytes += Number(r.bytesReceived) || 0;
        inBytes += (Number(r.responsesReceived) || 0) + (Number(r.requestsReceived) || 0);
      });
    } catch (_) { return; }
    if (this._pc !== pc || this._lost) return;
    const now = Date.now(), line = this._line;
    // A gap well past the sampling interval means the page was suspended (a locked phone): the counters are read afresh,
    // and the stall clock starts again from now rather than from before the gap.
    if (now - line.sampledAt > 3 * HEALTH_EVERY_MS) { line.inAt = now; line.outAt = now; }
    line.sampledAt = now;
    if (inBytes !== line.inBytes) { line.inBytes = inBytes; line.inAt = now; }
    if (outPackets !== line.outPackets) { line.outPackets = outPackets; line.outAt = now; }
    // While the phone holds the microphone, no audio goes out and that is the microphone's watch (a minute), not a stall.
    if (this._micDownSince) line.outAt = now;
    const stalled = now - line.inAt >= STALL_MS ? "in" : now - line.outAt >= STALL_MS ? "out" : null;
    if (stalled !== line.stalled) { line.stalled = stalled; if (stalled) this._diag("stall", { direction: stalled }); }
    if (stalled) { this._lose(\`stall_\${stalled}\`); return; }
    const mic = this._micDownSince;
    if (mic && now - mic >= MIC_LOST_MS) { this._lose("microphone"); return; }
    if (typeof document !== "undefined" && document.visibilityState === "visible") {
      if (mic) this._recoverMic();
      if (this._remoteAudioEl?.paused && this._audioPausedByPhone) this._resumeAudio();
    }
  }

  _lose(why) {
    this._diag("lost", { why });
    this._stopHealth();
    this._connectionLost();
  }

  _watchMic() {
    for (const track of this._micStream?.getAudioTracks() || []) {
      if (track._watched799) continue;
      track._watched799 = true;
      const changed = (what) => {
        if (track !== this._micStream?.getAudioTracks()[0]) return;   // a replaced track's last word is not news
        this._diag("mic", { state: what });
        const down = track.muted || track.readyState === "ended";
        if (down && !this._micDownSince) this._micDownSince = Date.now();
        if (!down) this._micDownSince = null;
        if (down && typeof document !== "undefined" && document.visibilityState === "visible") this._recoverMic();
      };
      track.addEventListener?.("mute", () => changed("muted"));
      track.addEventListener?.("unmute", () => changed("unmuted"));
      track.addEventListener?.("ended", () => changed("ended"));
    }
  }

  // The phone took the microphone (WebKit mutes or ends a capture it interrupts, and may not give it back): ask for it
  // again and put the new track on the same sender, at most once every MIC_RETRY_MS. Mute (the page's) carries over.
  async _recoverMic() {
    const old = this._micStream?.getAudioTracks()[0];
    if (!old || !(old.muted || old.readyState === "ended") || this._lost || !this._pc) return;
    const now = Date.now();
    if (this._micTriedAt && now - this._micTriedAt < MIC_RETRY_MS) return;
    this._micTriedAt = now;
    const sender = this._pc.getSenders?.().find((s) => s.track === old || s.track?.kind === "audio");
    let stream = null;
    try {
      if (!sender || typeof sender.replaceTrack !== "function") throw new Error("no sender");
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const track = stream.getAudioTracks()[0];
      if (this._lost || !this._pc) { for (const t of stream.getTracks()) t.stop(); return; }
      track.enabled = !this._muted;
      await sender.replaceTrack(track);
      this._micStream = stream;
      try { old.stop(); } catch (_) { /* already ended */ }
      this._micDownSince = (track.muted || track.readyState === "ended") ? this._micDownSince : null;
      this._watchMic();
      this._diag("mic", { state: "recovered" });
    } catch (err) {
      if (stream) for (const t of stream.getTracks()) t.stop();
      this._diag("mic", { state: "recover_failed", error: String(err?.name || err).slice(0, 60) });
    }
  }

  _watchAudio() {
    const el = this._remoteAudioEl;
    if (!el || el._watched799) return;
    el._watched799 = true;
    el.addEventListener?.("pause", () => {
      if (this._lost || this._pc?.connectionState === "closed") return;
      this._audioPausedByPhone = true;
      this._diag("audio", { state: "paused" });
    });
    el.addEventListener?.("playing", () => {
      if (!this._audioPausedByPhone) return;
      this._audioPausedByPhone = false;
      this._diag("audio", { state: "playing" });
    });
  }

  _resumeAudio() {
    const el = this._remoteAudioEl;
    if (!el || !el.paused || !this._audioPausedByPhone || this._lost) return;
    try {
      Promise.resolve(el.play?.()).catch((err) => this._diag("audio", { state: "resume_failed", error: String(err?.name || err).slice(0, 60) }));
    } catch (err) { this._diag("audio", { state: "resume_failed", error: String(err?.name || err).slice(0, 60) }); }
  }

`,
     ``],
    [`    }
    this._watchMic();
`,
     `    }
`],
  [`      case "conversation.item.input_audio_transcription.completed":
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false, completed: true,
          provider_event_id: event.event_id,
          ...(Array.isArray(event.logprobs) ? { logprobs: event.logprobs } : {}),
        });
`,
   `      case "conversation.item.input_audio_transcription.completed":
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false, completed: true,
          provider_event_id: event.event_id,
        });
`],
    [`  // A line for the model to see, with no response asked for. Only the direct page's typed-during-a-call note uses it.
  addContextItem(text) {
    this._dc?.send(JSON.stringify({
      type: "conversation.item.create",
      item: { type: "message", role: "system", content: [{ type: "input_text", text }] },
    }));
  }

`,
     ``],
  [`        // The v3 fix round (review M2): the response's first audio, for a host that counts a question from it. Nothing
        // listens unless a host passes onAudioStarted to the controller; German and Portuguese do not.
        this._emit("audio_started", { response_id: event.response_id || null });
`,
   ``],
  [`    this._audible = new Set();       // responses whose audio the provider says is playing (output_audio_buffer.started)
    this._ended = new Set();         // responses whose response.done was seen (LV1: OpenAI may send a second one)
    this._played = new Set();        // responses whose playback end was reported: each once (LV1)
`,
   ``],
  [`  sendContinuationInstruction(text, tag, role) {
`,
   `  sendContinuationInstruction(text) {
`],
  [`    // role "system": the direct page's own lines (the controller's _instruct where the page creates every response; the
    // v3 live check, fault 1). Any other value, or none, is "user", the bytes as before (German and Portuguese).
`,
   ``],
  [`      item: { type: "message", role: role === "system" ? "system" : "user", content: [{ type: "input_text", text }] },
    }));
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

`,
   `      item: { type: "message", role: "user", content: [{ type: "input_text", text }] },
    }));
    this._dc?.send(JSON.stringify({ type: "response.create" }));
  }

`],
  [`  // Spec 165 §5.1 as amended (C2 by construction): the page's own response for a committed item of his, tagged. Only a host
  // that creates every response calls it (the session's turn detection has create_response false); German never does.
  createResponse(tag) {
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

  // Spec 165 §5.1 (C2 by construction; review B S3): a function output that asks for no response, for a call that may not
  // act. Only a host that creates every response calls it; German never does.
  sendFunctionOutput(callId, output) {
    this._dc?.send(JSON.stringify(_functionOutput(callId, output)));
  }

  sendFunctionResult(callId, output, tag) {
`,
   `  sendFunctionResult(callId, output) {
`],
  [`      },
    }));
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

`,
   `      },
    }));
    this._dc?.send(JSON.stringify({ type: "response.create" }));
  }

`],
  [`        // Spec 165 §5.1 (review W M1): the item this speech will be committed as, when the provider names it.
        this._emit("speech_started", { item_id: event.item_id || null });
`,
   `        this._emit("speech_started", {});
`],
  [`      // Spec 165 §5.3: response_started on response.created; playback_drained {response_id, outcome} when the provider says
      // that response's audio buffer stopped (outcome drained: played out) or was cleared (cleared: barge-in), or at
      // response.done when it had no audio (no_audio, or cancelled when the provider cancelled it) (v0.3, G3).
      // That output_audio_buffer.stopped means audible playback has drained in the browser is not verified against the
      // provider. Nothing listens unless a host passes onPlaybackDrained; German and Portuguese do not.
      case "response.created":
        this._emit("response_started", { response_id: event.response?.id || null, tag: event.response?.metadata?.minimoi_tag || null });
        break;
      // Spec 165 §5.1: the owner input item a response answers is the one committed before it starts.
      case "input_audio_buffer.committed":
        this._emit("input_item", { item_id: event.item_id || null });
        break;
      case "output_audio_buffer.started":
        this._audible.add(event.response_id || null);
        break;
      case "output_audio_buffer.stopped":
      case "output_audio_buffer.cleared":
        for (const id of event.response_id ? [event.response_id] : [...this._audible]) {
          this._audible.delete(id);
          if (this._played.has(id)) continue;
          this._played.add(id);
          this._emit("playback_drained", { response_id: id, outcome: event.type === "output_audio_buffer.cleared" ? "cleared" : "drained" });
        }
        break;
`,
   ``],
  [`        // Spec 165 §5.1 (C2 by construction): the response's end and how it ended, before its function calls are passed on.
        this._emit("response_done", { response_id: event.response?.id || null, status: event.response?.status || null });
`,
   ``],
  [`              response_id: event.response?.id || null,
`,
   ``],
  [`        }
        // LV1 (live probes): a second response.done for a reply already done, cancelled (turn_detected), comes when he speaks
        // while its audio still plays: its playback was cut there (barged_in), unless its end was already reported.
        {
          const id = event.response?.id || null;
          if (!this._played.has(id) && this._ended.has(id) && event.response?.status === "cancelled") {
            this._played.add(id);
            this._emit("playback_drained", { response_id: id, outcome: "barged_in" });
          } else if (!this._played.has(id) && !this._ended.has(id) && !this._audible.has(id) && !_hasAudio(event.response)) {
            this._played.add(id);
            this._emit("playback_drained", { response_id: id, outcome: event.response?.status === "cancelled" ? "cancelled" : "no_audio" });
          }
          this._ended.add(id);
`,
   ``],
  [`
// A host that tracks its responses (Spec 165 §5.1, §5.3; review FR N3, V R2-M1) tags each one it asks for in the response's
// metadata, and response.created reports the tag back. Untagged, the bytes are as before.
function _responseCreate(tag) {
  return tag ? { type: "response.create", response: { metadata: { minimoi_tag: tag } } } : { type: "response.create" };
}

// A function call's output item (the bytes sendFunctionResult has always sent first).
function _functionOutput(callId, output) {
  return { type: "conversation.item.create",
    item: { type: "function_call_output", call_id: callId, output: typeof output === "string" ? output : JSON.stringify(output) } };
}

// Whether a finished response carried audio (its output has an audio content part): its drain is then the provider's
// output_audio_buffer.stopped, not its end.
function _hasAudio(response) {
  return (response?.output || []).some((item) => (item?.content || []).some((part) => ["audio", "output_audio"].includes(part?.type)));
}
`,
   ``],
  ]],
};
for (const [name, [hash, edits]] of Object.entries(ADAPTERS)) {
  let text = fs.readFileSync(new URL(name, PATH), 'utf8');
  for (const [now, then] of edits) { assert.equal(text.split(now).length, 2, `${name}: ${now.slice(0, 60)}`); text = text.replace(now, then); }
  assert.equal(crypto.createHash('sha256').update(text).digest('hex'), hash, name);
  n++;
}

// The methods on a synthetic transport: the German start sends what it sent; speak() reaches the transport only when called.
class Adapter {
  constructor() { this.listeners = {}; this.sent = []; }
  on(name, fn) { (this.listeners[name] ||= []).push(fn); }
  emit(name, e) { for (const fn of this.listeners[name] || []) fn(e); }
  prepareSession() {} async connect() {} start() { this.emit('connected', {}); } end() {} stopCapture() {}
  sendContinuationInstruction(text) { this.sent.push(text); (this.argc ||= []).push(arguments.length); }
}
const adapters = [];
globalThis.OpenAITestAdapter = class extends Adapter { constructor() { super(); adapters.push(this); } };
globalThis.XAITestAdapter = class extends Adapter { constructor() { super(); adapters.push(this); } };
const shim = 'const OpenAIWebRTCAdapter=globalThis.OpenAITestAdapter,XAIWebSocketAdapter=globalThis.XAITestAdapter;\n';
const { RealtimeVoiceController: Controller } = await import('data:text/javascript;base64,' +
  Buffer.from(shim + source.replace(/^import .*;$/gm, '')).toString('base64'));
const saved = { fetch: globalThis.fetch, setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval };
try {
  globalThis.setInterval = () => 1; globalThis.clearInterval = () => {};
  const sent = [];
  globalThis.fetch = async (url, options) => { sent.push([url, options]);
    return { ok: true, json: async () => ({ provider: 'openai', model: 'm', warning_minutes: 20, max_minutes: 30 }) }; };
  // German: no new option, no new call. The bootstrap request and the opening instruction are as before.
  const german = new Controller({ bootstrapUrl: '/api/realtime-voice/bootstrap' });
  assert.equal(german.sessionId(), null);
  assert.equal(german.state(), 'idle');                                                // read-only: nothing is sent
  assert.equal(german.speak('nothing yet'), false);                                     // no session: nothing is sent
  await german.startSession({ provider: 'openai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' });
  assert.deepEqual(sent[0][1].headers, { 'Content-Type': 'application/json' });
  assert.equal(sent[0][1].body, JSON.stringify({ provider: 'openai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' }));
  const transport = adapters.at(-1);
  assert.equal(transport.sent.length, 1);                                                // the opening instruction, as before
  assert.match(transport.sent[0], /^Begin in character with one short, natural greeting/);
  assert.deepEqual(transport.argc, [1]);                                                 // with one argument, as before
  assert.match(german.sessionId(), /^sess-/);                                            // German's own local id, as before
  n++;
  // A direct host (pageResponses, as the direct page passes it): sessionId() is the server's id; speak() reaches the transport
  // when no page request is in flight, and waits its turn otherwise (C2 by construction: one page request at a time).
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ provider: 'xai', model: 'm', warning_minutes: 20, max_minutes: 30,
    voice_session_id: '0b5c9e2e-7f1a-4b8e-9d3c-2a1f0e9d8c7b' }) });
  const host = new Controller({ bootstrapUrl: '/b', openingInstruction: null, pageResponses: true, onUnbound: () => {} });
  await host.startSession({ provider: 'xai', persona: 'master_craftsman', scene: '', conversation_id: 'c-1' });
  assert.equal(host.sessionId(), '0b5c9e2e-7f1a-4b8e-9d3c-2a1f0e9d8c7b');
  assert.deepEqual(adapters.at(-1).sent, []);                                            // no opening instruction for a host
  assert.equal(host.speak('Still checking.'), true);
  assert.deepEqual(adapters.at(-1).sent, ['Still checking.']);
  n++;
  // speakTracked(): it waits behind the line in flight, then the response it starts is known as the one page request in
  // flight; a page that passes no onPlaybackDrained hears no drain.
  const tracked = host.speakTracked('Say only this.');
  assert.deepEqual(adapters.at(-1).sent, ['Still checking.']);
  adapters.at(-1).emit('response_started', { response_id: 'resp_8' });
  adapters.at(-1).emit('response_done', { response_id: 'resp_8', status: 'completed' });
  assert.deepEqual(adapters.at(-1).sent, ['Still checking.', 'Say only this.']);
  adapters.at(-1).emit('response_started', { response_id: 'resp_9' });
  assert.equal(await tracked, 'resp_9');
  adapters.at(-1).emit('response_done', { response_id: 'resp_9', status: 'completed' });
  adapters.at(-1).emit('playback_drained', { response_id: 'resp_9' });                    // no callback: nothing happens
  adapters.at(-1).sendContinuationInstruction = () => { throw new Error('closed'); };
  assert.equal(host.speak('again'), false);                                              // a transport that refuses: false, no throw
  // xAI is not eligible (no page_responses): a commit asks for nothing.
  adapters.at(-1).emit('input_item', { item_id: 'i1' });
  assert.deepEqual(adapters.at(-1).created || [], []);
  n++;
  // The bootstrap says page_responses (OpenAI on the direct path): a commit asks, in the same tick, for one tagged response.
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ provider: 'openai', model: 'm', warning_minutes: 20, max_minutes: 30,
    voice_session_id: '0b5c9e2e-7f1a-4b8e-9d3c-2a1f0e9d8c7c', page_responses: true }) });
  const paged = new Controller({ bootstrapUrl: '/b', openingInstruction: null, pageResponses: true, onUnbound: () => {} });
  await paged.startSession({ provider: 'openai', persona: 'master_craftsman', scene: '', conversation_id: 'c-1' });
  adapters.at(-1).createResponse = function (tag) { (this.created ||= []).push(tag); };
  adapters.at(-1).emit('input_item', { item_id: 'i1' });
  assert.deepEqual(adapters.at(-1).created, ['minimoi-1']);
  // German (no pageResponses), even with a bootstrap that said page_responses: a commit asks for nothing.
  const germanPaged = new Controller({ bootstrapUrl: '/api/realtime-voice/bootstrap' });
  await germanPaged.startSession({ provider: 'openai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' });
  adapters.at(-1).createResponse = function (tag) { (this.created ||= []).push(tag); };
  adapters.at(-1).emit('input_item', { item_id: 'i1' });
  assert.equal(adapters.at(-1).created, undefined);
  n++;
  const germanXai = new Controller({ bootstrapUrl: '/api/realtime-voice/bootstrap' });
  await germanXai.startSession({ provider: 'xai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' });
  adapters.at(-1).emit('playback_drained', { response_id: 'r1' });
  assert.equal(germanXai.state(), 'active');
  n++;
  // German's transcript path runs through the new listeners: its callbacks see what they saw before, and nothing throws on
  // a browser without Array.prototype.at (Safari before 15.4; review FR S2).
  const at = Array.prototype.at;
  delete Array.prototype.at;
  try {
    const seen = [], heard = [];
    const lesson = new Controller({ bootstrapUrl: '/api/realtime-voice/bootstrap', onTranscriptUpdate: (t) => seen.push(t),
      onUserTurn: (text) => heard.push(text) });
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ provider: 'xai', model: 'm', warning_minutes: 20, max_minutes: 30 }) });
    await lesson.startSession({ provider: 'xai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' });
    const wire = adapters[adapters.length - 1];
    wire.emit('speech_started', {}); wire.emit('speech_stopped', {});
    wire.emit('input_transcript', { item_id: 'i1', text: 'Ein Brot', is_delta: false, completed: false, provider_event_id: 'e1' });
    wire.emit('input_transcript', { item_id: 'i1', text: 'Ein Brot, bitte', is_delta: false, completed: true, provider_event_id: 'e2' });
    wire.emit('response_started', { response_id: 'r1' });
    assert.deepEqual(heard, ['Ein Brot, bitte']);
    assert.deepEqual(seen[seen.length - 1], [{ speaker: 'user', text: 'Ein Brot, bitte', completed: true }]);
  } finally { Array.prototype.at = at; }
  n++;
  // A function result from a German session (no pageResponses) reaches the adapter with the same two arguments as before.
  {
    const german2 = new Controller({ bootstrapUrl: '/api/realtime-voice/bootstrap', onFunctionCall: async () => ({ ok: true }) });
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ provider: 'openai', model: 'm', warning_minutes: 20, max_minutes: 30 }) });
    await german2.startSession({ provider: 'openai', persona: 'frau_berger', scene: 'bakery', learner_name: 'Robert' });
    const wire2 = adapters[adapters.length - 1], args = [];
    wire2.sendFunctionResult = (...a) => { args.push(a); };
    wire2.emit('function_call', { call_id: 'c1', name: 'x', arguments: '{}', response_id: 'r1' });
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(args, [['c1', { ok: true }]]);
    assert.deepEqual(wire2.argc, [1]);                                                   // the opening instruction, one argument
  }
  n++;
  // The managed path never takes a page instruction.
  const managed = new Controller({ bootstrapUrl: '/b', managedBootstrap: { sessionUrl: '/m' } });
  managed._adapter = new Adapter();
  assert.equal(managed.speak('x'), false);
  assert.deepEqual(managed._adapter.sent, []);
  n++;
  // The real OpenAI adapter: German's instruction sends the bytes it sent before; only a host's tracked one carries a tag
  // in the response's metadata, and response.created reports it (review FR N3).
  const { OpenAIWebRTCAdapter: RealOpenAI } = await import(new URL('adapters/openai-webrtc-adapter.js', PATH));
  const wire = new RealOpenAI(), frames = [];
  wire._dc = { send: (frame) => frames.push(frame) };
  wire.sendContinuationInstruction('Begin.');
  assert.deepEqual(frames, ['{"type":"conversation.item.create","item":{"type":"message","role":"user","content":[{"type":"input_text","text":"Begin."}]}}',
    '{"type":"response.create"}']);
  wire.sendContinuationInstruction('Say only this.', 'minimoi-1');
  assert.equal(frames[3], '{"type":"response.create","response":{"metadata":{"minimoi_tag":"minimoi-1"}}}');
  wire.sendFunctionResult('call_1', { ok: true });                                         // a function result: as before
  assert.deepEqual(frames.slice(4), ['{"type":"conversation.item.create","item":{"type":"function_call_output","call_id":"call_1","output":"{\\"ok\\":true}"}}',
    '{"type":"response.create"}']);
  wire.sendFunctionResult('call_2', 'done', 'minimoi-2');                                   // tagged only for a tracking host
  assert.equal(frames[7], '{"type":"response.create","response":{"metadata":{"minimoi_tag":"minimoi-2"}}}');
  const started = [];
  wire.on('response_started', (e) => started.push(e));
  wire._handleServerEvent({ type: 'response.created', response: { id: 'r1' } });
  wire._handleServerEvent({ type: 'response.created', response: { id: 'r2', metadata: { minimoi_tag: 'minimoi-1' } } });
  assert.deepEqual(started, [{ response_id: 'r1', tag: null }, { response_id: 'r2', tag: 'minimoi-1' }]);
  n++;
} finally { Object.assign(globalThis, saved); }
// No syntax or API newer than these files used before (review FR S2): German, Portuguese and CoS load them on every browser
// they ran on. Comments aside; Object.hasOwn no more often than at 93bf00c6.
const NEWER = /\.at\(|\.findLast(?:Index)?\(|structuredClone\(|Object\.groupBy\(|\.toSorted\(|\.toReversed\(|\.toSpliced\(/;
for (const [name, hasOwn] of [['realtime-voice-controller.js', 2], ['adapters/xai-websocket-adapter.js', 0], ['adapters/openai-webrtc-adapter.js', 0]]) {
  const code = fs.readFileSync(new URL(name, PATH), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.equal(NEWER.exec(code)?.[0] ?? null, null, name);
  assert.ok((code.match(/Object\.hasOwn\(/g) || []).length <= hasOwn, name);
}
n++;
console.log(`${n} shared-controller no-change scenarios passed (German source pinned, additive methods); no provider or microphone.`);
