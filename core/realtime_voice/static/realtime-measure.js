/**
 * realtime-measure.js: what a learner waits for on a realtime call, measured the same way on both transports.
 * Serves specs/realtime-model-switching-2026-12-30.md, for German and Portuguese. MC and CoS create none of it, so their
 * adapters find no `measure` and do exactly what they did.
 *
 * The provider's own messages cannot be compared: OpenAI's audio_started says its server began sending, xAI's that the
 * first packet arrived. So both ends of the wait are read here from sound levels, on one clock (performance.now):
 * the learner's last voiced sample at the microphone, and the first non-silent sample of the tutor at the output. The
 * provider's speech_stopped only confirms that there was a turn. It is a playback estimate: the time from the output to
 * the ear (outputLatency, Bluetooth) is not in it.
 *
 * Passive: it only listens. The analysers hang beside the sound's way and nothing is routed through them, no audio and no
 * words are kept, and any fault here switches measuring off and never touches the call.
 */
const POLL_MS = 20;
const WINDOW = 2048;                 // samples read at each poll: 43 ms at 48 kHz, 85 ms at 24 kHz, longer than one poll
const BLOCK = 128;                   // samples per level: about 3 to 5 ms, the resolution of both ends of a wait
const MIC_LEVEL = 0.025;             // the level the dictation page's detector already uses for speech
const TUTOR_LEVEL = 0.005;           // above the output's own silence and comfort noise
const SOUNDING_MS = 150;             // sound this recent is still going on
const NEW_SPEECH_MS = 300;           // quiet this long, and the next voiced sample begins new speech
const QUIET_BEFORE_STOP_MS = 600;    // the provider waits 1200 ms of silence; a level heard later than this before its stop is noise
const SILENT_AFTER_BARGE_MS = 250;
export const STALL_MS = 1500;        // a silence this long inside one reply
export const NO_RESPONSE_MS = 10000; // no tutor sound for this long
const POLL_GAP_MS = 200;             // the page was held up or hidden: a wait across it is not a measurement
const MAX_LIST = 200;

/** Counts and waits of one call, from level times and call events. No timers and no audio in it: tests drive it directly. */
export class TurnTimings {
  constructor({ levels }) {
    this._levels = levels;
    this.firstAudio = null;
    this.waits = [];
    this.stops = [];
    this.turns = { valid: 0, superseded: 0, no_response: 0, noisy: 0, no_level: 0, overlap: 0, gap: 0, unmeasured: 0, unfinished: 0 };
    this.flow = { stalls: 0, cut_offs: 0, barge_ins: 0, provider_errors: 0, not_transcribed: 0 };
    this._voiced = null;             // the learner's last voiced sample
    this._voicedFrom = null;         // where that stretch of speech began
    this._sounded = null;            // the tutor's last sounding sample
    this._turn = null;               // {end, at, bad}: a turn the provider confirmed, waiting for the tutor
    this._barge = null;              // {from}: the learner spoke over the tutor, whose sound has not stopped yet
    this._startedAt = null;
    this._interrupted = false;       // the learner spoke since the reply under way began
    this._newReply = false;
  }

  learner(first, last) {
    if (this._voiced === null || first - this._voiced > NEW_SPEECH_MS) this._voicedFrom = first;
    this._voiced = last;
  }

  tutor(first, last) {
    if (this.firstAudio === null) this.firstAudio = first;
    if (this._sounded !== null && first - this._sounded >= STALL_MS && !this._newReply && !this._interrupted) this.flow.stalls += 1;
    this._newReply = false;
    this._sounded = last;
    const turn = this._turn;
    if (!turn || last <= turn.at) return;
    this._close(turn.bad || (first <= turn.at ? "overlap" : "valid"), first - turn.end);
  }

  _close(outcome, wait) {
    this._turn = null;
    this.turns[outcome] += 1;
    if (outcome === "valid" && this.waits.length < MAX_LIST) this.waits.push(Math.max(0, wait));
  }

  // A turn that ends with no tutor sound: long enough a wait is no response, a shorter one the learner or the end cut off.
  _unanswered(t, otherwise) {
    if (this._turn) this._close(t - this._turn.at >= NO_RESPONSE_MS ? "no_response" : otherwise, 0);
  }

  event(name, detail, t) {
    if (name === "speech_started") {
      this._unanswered(t, "superseded");
      if (this._sounded !== null && t - this._sounded < 2 * SOUNDING_MS) {
        this.flow.barge_ins += 1;
        this._barge = this._voiced !== null && t - this._voiced < 1000 ? { from: this._voicedFrom } : null;
      }
      this._interrupted = true;
      this._startedAt = t;
    } else if (name === "speech_stopped") {
      let bad = null;
      if (!this._levels) bad = "unmeasured";
      else if (this._voiced === null || (this._startedAt !== null && this._voiced < this._startedAt - 2000)) bad = "no_level";
      else if (t - this._voiced < QUIET_BEFORE_STOP_MS) bad = "noisy";
      else if (this._sounded !== null && t - this._sounded < SOUNDING_MS) bad = "overlap";
      this._turn = { end: this._voiced, at: t, bad };
    } else if (name === "response_started") {
      this._interrupted = false;
      this._newReply = true;
      if (this._turn && !this._levels) this._close("unmeasured", 0);
    } else if (name === "response_done") {
      const status = detail && detail.status;
      if (["incomplete", "failed"].includes(status) || (status === "cancelled" && !this._interrupted)) this.flow.cut_offs += 1;
    } else if (name === "not_transcribed") this.flow.not_transcribed += 1;
    else if (name === "provider_error") this.flow.provider_errors += 1;
  }

  gap() { if (this._turn && !this._turn.bad) this._turn.bad = "gap"; }

  tick(t) {
    if (this._barge && this._sounded !== null && t - this._sounded >= SILENT_AFTER_BARGE_MS) {
      if (this.stops.length < MAX_LIST) this.stops.push(Math.max(0, this._sounded - this._barge.from));
      this._barge = null;
    }
  }

  finish(t) { this._unanswered(t, "unfinished"); this._barge = null; }
}

/** The first and last sounding moment in one window whose last sample is at `now`: [first, last], or null for silence. */
export function sounding(samples, rate, now, level) {
  let first = -1, last = -1;
  for (let i = 0; i < samples.length; i += BLOCK) {
    const end = Math.min(samples.length, i + BLOCK);
    let energy = 0;
    for (let j = i; j < end; j++) energy += samples[j] * samples[j];
    if (Math.sqrt(energy / (end - i)) < level) continue;
    if (first < 0) first = i;
    last = end - 1;
  }
  if (first < 0) return null;
  const at = (i) => now - ((samples.length - 1 - i) / rate) * 1000;
  return [at(first), at(last)];
}

/** The browser and the kind of device, one word each: a condition of a measurement, never enough to tell two learners apart. */
export function conditions(userAgent) {
  const ua = String(userAgent || "");
  const device = /iPhone|iPod/.test(ua) ? "iphone" : /iPad/.test(ua) ? "ipad" : /Android/.test(ua) ? "android"
    : /Macintosh/.test(ua) ? "mac" : /Windows/.test(ua) ? "windows" : /Linux/.test(ua) ? "linux" : "other";
  const browser = /Edg/.test(ua) ? "edge" : /Firefox|FxiOS/.test(ua) ? "firefox" : /Chrome|CriOS|Chromium/.test(ua) ? "chrome"
    : /Safari/.test(ua) ? "safari" : "other";
  return { device, browser };
}

/**
 * One call's measurement. The controller hands it to the adapter, which calls microphone(), speaker() and playing(); the
 * controller passes the call's events to event(). `levels` false: no AudioContext and no analyser is ever made, and only
 * times and counts from events are kept. None of these methods throws.
 */
export class CallMeasure {
  constructor({ levels = false, now = () => performance.now(), startedAt = null } = {}) {
    this._now = now;
    this._levels = levels === true;
    this._start = startedAt === null ? now() : startedAt;
    this._marks = {};
    this._timings = new TurnTimings({ levels: this._levels });
    this._probes = {};
    this._own = null;
    this._timer = null;
    this._polled = null;
    this._latency = null;
    this._closed = false;
  }

  /** Whether levels are being read: false once the browser refused what they need. */
  get levels() { return this._levels; }

  _safely(work) {
    if (this._closed) return;
    try { work(); } catch (_) { this._off(); }
  }

  // Levels cannot be read here: what was counted so far stays, and waits stop being measured.
  _off() {
    this._levels = false;
    this._timings._levels = false;
    this._release();
  }

  _release() {
    clearInterval(this._timer);
    this._timer = null;
    for (const probe of Object.values(this._probes)) { try { probe.source?.disconnect(); } catch (_) { /* already gone */ } }
    this._probes = {};
    const own = this._own;
    this._own = null;
    try { Promise.resolve(own?.close?.()).catch(() => {}); } catch (_) { /* already closed */ }
  }

  mark(name) { if (this._marks[name] === undefined) this._marks[name] = this._now() - this._start; }

  /** The learner's microphone stream. `context`: the adapter's own running AudioContext, if it has one. */
  microphone(stream, context = null) {
    this._safely(() => {
      this.mark("microphone_ms");
      if (this._levels) this._listen("learner", stream, context || this._context(), MIC_LEVEL);
    });
  }

  /** The tutor's stream as it arrives from the connection (WebRTC). */
  speaker(stream) {
    this._safely(() => { if (this._levels) this._listen("tutor", stream, this._context(), TUTOR_LEVEL); });
  }

  /** One piece of the tutor's sound that the adapter schedules itself (WebSocket): heard here beside its way out. */
  playing(source, context) {
    this._safely(() => {
      if (!this._levels) return;
      if (this._probes.tutor?.context !== context) this._probe("tutor", context, TUTOR_LEVEL);
      source.connect(this._probes.tutor.analyser);
    });
  }

  _context() {
    if (!this._own) {
      this._own = new AudioContext();
      Promise.resolve(this._own.resume?.()).catch(() => {});
    }
    return this._own;
  }

  _listen(who, stream, context, level) {
    this._probes[who]?.source?.disconnect();
    const probe = this._probe(who, context, level);
    probe.source = context.createMediaStreamSource(stream);
    probe.source.connect(probe.analyser);
  }

  // The analyser is connected to nothing after it: it reads the sound and cannot be heard or change it.
  _probe(who, context, level) {
    const analyser = context.createAnalyser();
    analyser.fftSize = WINDOW;
    const probe = { who, context, analyser, level, samples: new Float32Array(WINDOW), source: null };
    this._probes[who] = probe;
    this._timer ||= setInterval(() => this._safely(() => this._poll()), POLL_MS);
    return probe;
  }

  _poll() {
    const now = this._now();
    if (this._polled !== null && now - this._polled > POLL_GAP_MS) this._timings.gap();
    this._polled = now;
    for (const who of ["learner", "tutor"]) {
      const probe = this._probes[who];
      if (!probe) continue;
      probe.analyser.getFloatTimeDomainData(probe.samples);
      const heard = sounding(probe.samples, probe.context.sampleRate || 48000, now, probe.level);
      if (heard) this._timings[who](heard[0], heard[1]);
      if (who === "tutor") {
        const latency = Number(probe.context.outputLatency);
        if (Number.isFinite(latency) && latency > 0) this._latency = latency * 1000;
      }
    }
    this._timings.tick(now);
  }

  event(name, detail) { this._safely(() => this._timings.event(name, detail, this._now())); }

  /** Stop and give the numbers, once. Nothing is read afterwards. */
  finish() {
    if (!this._closed) {
      this._timings.finish(this._now());
      this._closed = true;
      this._release();
    }
    const t = this._timings, round = (ms) => (Number.isFinite(ms) ? Math.round(ms * 10) / 10 : null);
    const mark = (name) => round(this._marks[name]);
    return {
      method: this._levels ? "level" : "events",
      startup: { microphone_ms: mark("microphone_ms"), credential_ms: mark("credential_ms"), connected_ms: mark("connected_ms"),
        first_audio_ms: t.firstAudio === null ? null : round(t.firstAudio - this._start) },
      waits_ms: t.waits.map(round), turns: { ...t.turns }, flow: { ...t.flow }, barge_in_stop_ms: t.stops.map(round),
      output_latency_ms: round(this._latency),
    };
  }
}

/** The middle value, or null for none. */
export function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b), half = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[half] : (sorted[half - 1] + sorted[half]) / 2;
}
