// #799, the owner's screen-sleep test (5 Dec 2026): the call stayed "connected" for 11 minutes while nothing was heard either
// way, and the page went on as if it were live. His rule: "if I don't talk for 20-30 seconds not. a minute sure drop it".
// The OpenAI adapter now watches the line (bytes in, audio packets out), the microphone (muted or ended by the phone) and
// the call's audio (paused by the phone), reports a dead line like connection_lost, and reports each change as a
// diagnostic. No provider, microphone or network: a fake clock, document, peer connection, tracks and audio element.
import assert from 'node:assert/strict';

let clock = 1_000_000;
Date.now = () => clock;
const intervals = [];
globalThis.setInterval = (fn, ms) => { intervals.push({ fn, ms, live: true }); return intervals.length; };
globalThis.clearInterval = (id) => { if (intervals[id - 1]) intervals[id - 1].live = false; };

const docListeners = {};
const doc = {
  visibilityState: 'visible',
  addEventListener(type, fn) { (docListeners[type] ||= new Set()).add(fn); },
  removeEventListener(type, fn) { docListeners[type]?.delete(fn); },
  createElement: () => ({ addEventListener() {}, pause() {} }),
};
Object.defineProperty(globalThis, 'document', { value: doc, configurable: true, writable: true });
const show = (state) => { doc.visibilityState = state; for (const fn of docListeners.visibilitychange || []) fn(); };

class FakeTrack {
  constructor() { this.kind = 'audio'; this.muted = false; this.readyState = 'live'; this.enabled = true; this._h = {}; this.stopped = false; }
  addEventListener(type, fn) { (this._h[type] ||= []).push(fn); }
  fire(type) {
    if (type === 'mute') this.muted = true;
    if (type === 'unmute') this.muted = false;
    if (type === 'ended') this.readyState = 'ended';
    for (const fn of this._h[type] || []) fn();
  }
  stop() { this.stopped = true; this.readyState = 'ended'; }
}
const streamOf = (track) => ({ getAudioTracks: () => [track], getTracks: () => [track] });
let gum = { calls: 0, next: null, refuse: false };
Object.defineProperty(globalThis, 'navigator', {
  value: { mediaDevices: { async getUserMedia() { gum.calls += 1; if (gum.refuse) throw Object.assign(new Error('x'), { name: 'NotAllowedError' }); return streamOf(gum.next = new FakeTrack()); } } },
  configurable: true, writable: true,
});

class FakePC {
  constructor() { this.connectionState = 'connected'; this.iceConnectionState = 'connected'; this.inBytes = 0; this.outPackets = 0; this.consent = 0; this.closed = false; this.withStats = true; }
  async getStats() {
    if (!this.withStats) throw new Error('no stats');
    return new Map([
      ['t', { type: 'transport', bytesReceived: this.inBytes }],
      ['o', { type: 'outbound-rtp', kind: 'audio', packetsSent: this.outPackets }],
      ['p', { type: 'candidate-pair', nominated: true, state: 'succeeded', bytesReceived: 0, responsesReceived: this.consent }],
    ]);
  }
  close() { this.closed = true; this.connectionState = 'closed'; }
}
class FakeAudio {
  constructor() { this.paused = false; this._h = {}; this.plays = 0; }
  addEventListener(type, fn) { (this._h[type] ||= []).push(fn); }
  fire(type) { if (type === 'pause') this.paused = true; if (type === 'playing') this.paused = false; for (const fn of this._h[type] || []) fn(); }
  pause() { this.paused = true; }
  play() { this.plays += 1; this.paused = false; return Promise.resolve(); }
}

const { OpenAIWebRTCAdapter } = await import('../../core/realtime_voice/static/adapters/openai-webrtc-adapter.js');

// A call that is open and connected, with its watches started.
function call() {
  const a = new OpenAIWebRTCAdapter();
  const pc = new FakePC();
  const mic = new FakeTrack();
  const sender = { track: mic, replaced: [], async replaceTrack(t) { this.replaced.push(t); this.track = t; } };
  pc.getSenders = () => [sender];
  a._pc = pc; a._micStream = streamOf(mic); a._remoteAudioEl = new FakeAudio();
  const seen = { closed: [], diag: [] };
  a.on('closed', (e) => seen.closed.push(e.reason));
  a.on('diagnostic', (d) => seen.diag.push(d));
  a._watchMic(); a._watchAudio(); a._health();
  return { a, pc, mic, sender, seen };
}
// Time passes on the call: every 2 s the watch samples; `talk` says whether bytes and packets keep moving.
async function pass(c, seconds, { inFlows = true, outFlows = true } = {}) {
  for (let s = 0; s < seconds; s += 2) {
    clock += 2000;
    if (inFlows) c.pc.inBytes += 120;
    if (outFlows) c.pc.outPackets += 50;
    await c.a._sample(c.pc);
  }
}
const kinds = (c, kind) => c.seen.diag.filter((d) => d.kind === kind).map((d) => d.state || d.direction || d.why);
let n = 0;

// The connection's state and its sampling interval start once it reads "connected".
{
  const c = call();
  assert.deepEqual(kinds(c, 'connection'), ['connected']);
  assert.equal(intervals.at(-1).ms, 2000);
  assert.ok(c.seen.diag[0].at > 0, 'each diagnostic carries its time');
  n++;
}

// Silence is not a stall: a quiet owner's microphone still sends and the far end still reports. A long call goes on.
{
  const c = call();
  await pass(c, 30);
  await pass(c, 90);
  assert.deepEqual(c.seen.closed, [], '2 minutes of nobody talking: the call is still open');
  assert.deepEqual(kinds(c, 'stall'), []);
  n++;
}

// Nothing in on the line for 15 s: reported lost, once, as connection_lost (so the walk reconnects).
{
  const c = call();
  await pass(c, 10);
  await pass(c, 12, { inFlows: false });
  assert.deepEqual(c.seen.closed, [], 'twelve seconds without bytes in: not yet');
  await pass(c, 4, { inFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost']);
  assert.deepEqual(kinds(c, 'stall'), ['in']);
  assert.deepEqual(kinds(c, 'lost'), ['stall_in']);
  assert.ok(c.pc.closed && c.mic.stopped, 'the transport is closed and the microphone let go');
  await pass(c, 20, { inFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost'], 'said once');
  assert.ok(!intervals.at(-1).live, 'the watch stopped');
  n++;
}

// The far end still answers the connection's consent checks: the line is up, however quiet, even with no other bytes in.
{
  const c = call();
  await pass(c, 4);
  for (let s = 0; s < 60; s += 2) { clock += 2000; c.pc.outPackets += 50; if (s % 4 === 0) c.pc.consent += 1; await c.a._sample(c.pc); }
  assert.deepEqual(c.seen.closed, [], 'a minute with only consent answers in: still open');
  n++;
}

// No audio packets out for 15 s while the microphone is live: the sending side broke.
{
  const c = call();
  await pass(c, 4);
  await pass(c, 14, { outFlows: false });
  assert.deepEqual(c.seen.closed, [], 'fourteen seconds: not yet');
  await pass(c, 2, { outFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost']);
  assert.deepEqual(kinds(c, 'lost'), ['stall_out']);
  n++;
}

// The phone takes the microphone while the screen is locked (hidden): no packets out is the microphone's watch, not a
// stall; under a minute the call goes on, at a minute the line is reported lost (the owner's rule).
{
  const c = call();
  show('hidden');
  c.mic.fire('mute');
  assert.deepEqual(kinds(c, 'mic'), ['muted']);
  await pass(c, 30, { outFlows: false });
  assert.deepEqual(c.seen.closed, [], '30 s with the microphone held: the call goes on');
  await pass(c, 28, { outFlows: false });
  assert.deepEqual(c.seen.closed, []);
  await pass(c, 2, { outFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost'], 'a minute: dropped');
  assert.deepEqual(kinds(c, 'lost'), ['microphone']);
  assert.equal(gum.calls, 0, 'nothing is asked for while the page is hidden');
  show('visible');
  n++;
}

// The microphone comes back by itself: its minute is cancelled.
{
  const c = call();
  show('hidden');
  c.mic.fire('mute');
  await pass(c, 40, { outFlows: false });
  c.mic.fire('unmute');
  await pass(c, 40);
  assert.deepEqual(c.seen.closed, []);
  assert.deepEqual(kinds(c, 'mic'), ['muted', 'unmuted']);
  show('visible');
  n++;
}

// Shown again with the microphone still held: it is asked for again and the new track goes on the same sender. The
// page's own mute carries over; the old track is let go; the new one is watched in turn.
{
  gum = { calls: 0, next: null, refuse: false };
  const c = call();
  c.a.mute();
  show('hidden');
  c.mic.fire('ended');
  show('visible');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(gum.calls, 1);
  assert.equal(c.sender.replaced[0], gum.next);
  assert.equal(gum.next.enabled, false, 'muted by the page before: still muted');
  assert.ok(c.mic.stopped);
  assert.deepEqual(kinds(c, 'visibility'), ['hidden', 'visible']);
  assert.ok(kinds(c, 'mic').includes('recovered'));
  await pass(c, 70);
  assert.deepEqual(c.seen.closed, [], 'recovered: no minute runs');
  gum.next.fire('mute');
  assert.equal(kinds(c, 'mic').at(-1), 'muted', 'the new track is watched');
  n++;
}

// A refused request is said, retried at most every 10 s, and the minute still applies.
{
  gum = { calls: 0, next: null, refuse: true };
  const c = call();
  c.mic.fire('mute');                         // visible: asked for at once
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(gum.calls, 1);
  assert.ok(kinds(c, 'mic').includes('recover_failed'));
  assert.equal(c.seen.diag.find((d) => d.state === 'recover_failed').error, 'NotAllowedError');
  await pass(c, 8, { outFlows: false });
  assert.equal(gum.calls, 1, 'not again within 10 s');
  await pass(c, 4, { outFlows: false });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(gum.calls, 2);
  await pass(c, 50, { outFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost']);
  gum.refuse = false;
  n++;
}

// The page was suspended (a long gap between samples): the stall clock starts again rather than counting the gap.
{
  const c = call();
  await pass(c, 4);
  clock += 60_000;                             // a minute with the page asleep; the counters did not move
  await c.a._sample(c.pc);
  assert.deepEqual(c.seen.closed, [], 'the gap itself is not a stall');
  await pass(c, 16, { inFlows: false });
  assert.deepEqual(c.seen.closed, ['connection_lost'], 'but a dead line after it still is');
  n++;
}

// The phone pauses the call's audio: said, and played again when the page is shown.
{
  const c = call();
  show('hidden');
  c.a._remoteAudioEl.fire('pause');
  assert.deepEqual(kinds(c, 'audio'), ['paused']);
  show('visible');
  assert.equal(c.a._remoteAudioEl.plays, 1);
  c.a._remoteAudioEl.fire('playing');
  assert.deepEqual(kinds(c, 'audio'), ['paused', 'playing']);
  await pass(c, 4);
  assert.equal(c.a._remoteAudioEl.plays, 1, 'playing again: nothing more');
  n++;
}

// End: no diagnostics after it, the page's own audio pause is not news, and the watch stops at its next sample.
{
  const c = call();
  const before = c.seen.diag.length;
  const listener = c.a._onVisible;
  assert.ok(docListeners.visibilitychange.has(listener));
  c.a.end('user_ended');
  c.a._remoteAudioEl.fire('pause');
  c.mic.fire('mute');
  await pass(c, 20, { inFlows: false });
  assert.equal(c.seen.diag.length, before);
  assert.deepEqual(c.seen.closed, ['user_ended']);
  assert.ok(!docListeners.visibilitychange.has(listener), 'no visibility listener is left behind');
  n++;
}

// A browser without getStats: the line watch does not start; nothing throws. A failing getStats skips that sample.
{
  const a = new OpenAIWebRTCAdapter();
  const pc = new FakePC();
  delete pc.getStats; pc.getStats = undefined;
  a._pc = pc;
  const before = intervals.length;
  a._health();
  assert.equal(intervals.length, before);
  const c = call();
  c.pc.withStats = false;
  clock += 30_000;
  await c.a._sample(c.pc);
  assert.deepEqual(c.seen.closed, []);
  c.a.end('user_ended');
  n++;
}

// The controller hands each diagnostic to a host's onDiagnostic; a host that throws does not break the call, and a host
// that passes none hears nothing.
{
  const { RealtimeVoiceController } = await import('../../core/realtime_voice/static/realtime-voice-controller.js');
  const heard = [];
  for (const onDiagnostic of [(d) => heard.push(d), () => { throw new Error('host'); }, undefined]) {
    const ctl = new RealtimeVoiceController({ onDiagnostic });
    const listeners = {};
    ctl._adapter = { on: (name, fn) => { (listeners[name] ||= []).push(fn); } };
    ctl._wireAdapterEvents();
    for (const fn of listeners.diagnostic) fn({ kind: 'mic', state: 'muted', at: 1 });
  }
  assert.deepEqual(heard, [{ kind: 'mic', state: 'muted', at: 1 }]);
  n++;
}

console.log(`${n} stall-watch scenarios passed (#799: silence goes on, a dead line or a minute without the microphone ends); no provider or microphone.`);
