// The owner's walk tests, 4 Dec 2026 (_working/walk-voice-feedback-2026-12-04-evening.md, D1 and D2):
// D1. Every voice call holds a screen wake lock from connecting until it ends, asks for it again when the page is shown
//     again (the browser drops it on hide), and releases it at the end. Before: only the MC walk held one.
// D2. OpenAI's adapter reports a lost connection (failed, or disconnected past the grace) as closed, once, so the
//     controller ends the call visibly and what was said is kept. Before: the audio stopped and the page stayed "live".
// No provider, microphone or network: a fake document, wake lock and peer connection.
import assert from 'node:assert/strict';

// A page and a phone.
const listeners = {};
const doc = {
  visibilityState: 'visible',
  addEventListener(type, fn) { (listeners[type] ||= new Set()).add(fn); },
  removeEventListener(type, fn) { listeners[type]?.delete(fn); },
  createElement: () => ({ addEventListener() {}, pause() {} }),
};
const locks = { requested: 0, released: 0, live: null };
const wakeLock = {
  async request(kind) {
    assert.equal(kind, 'screen');
    locks.requested += 1;
    const handlers = {};
    const sentinel = {
      released: false,
      addEventListener(type, fn) { handlers[type] = fn; },
      async release() { if (!sentinel.released) { sentinel.released = true; locks.released += 1; handlers.release?.(); } },
      dropByBrowser() { sentinel.released = true; handlers.release?.(); },
    };
    locks.live = sentinel;
    return sentinel;
  },
};
Object.defineProperty(globalThis, 'document', { value: doc, configurable: true, writable: true });
Object.defineProperty(globalThis, 'navigator', { value: { wakeLock }, configurable: true, writable: true });
const tick = () => new Promise((r) => setTimeout(r, 0));
const show = (state) => { doc.visibilityState = state; for (const fn of listeners.visibilitychange || []) fn(); };

const { RealtimeVoiceController } = await import('../../core/realtime_voice/static/realtime-voice-controller.js');
const { OpenAIWebRTCAdapter } = await import('../../core/realtime_voice/static/adapters/openai-webrtc-adapter.js');

// D1: held while live, asked for again after the page was hidden and shown, released at the end.
{
  const c = new RealtimeVoiceController({});
  c._setState('connecting');
  await tick();
  assert.equal(locks.requested, 1, 'a call that starts connecting asks for the screen to stay on');
  c._setState('active');
  await tick();
  assert.equal(locks.requested, 1, 'one lock for the call, not one per state');
  locks.live.dropByBrowser();             // the screen went off or the app was switched away: the browser drops it
  show('hidden');
  await tick();
  assert.equal(locks.requested, 1, 'nothing is asked for while the page is hidden');
  show('visible');
  await tick();
  assert.equal(locks.requested, 2, 'shown again during the call: the lock is asked for again');
  c._setState('ended');
  await tick();
  assert.equal(locks.released, 1, 'the end of the call releases the lock');
  assert.equal((listeners.visibilitychange || new Set()).size, 0, 'and stops listening for the page being shown');
  show('hidden'); show('visible');
  await tick();
  assert.equal(locks.requested, 2, 'after the call nothing is asked for');
}

// D1: no Screen Wake Lock API (older browsers): the call goes on, nothing throws.
{
  Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true });
  const c = new RealtimeVoiceController({});
  c._setState('active');
  await tick();
  c._setState('ended');
  Object.defineProperty(globalThis, 'navigator', { value: { wakeLock }, configurable: true, writable: true });
}

// D2: a fake peer connection whose state the test moves.
class FakePC {
  constructor() { this.connectionState = 'new'; this._h = {}; this.closed = false; }
  addEventListener(type, fn) { this._h[type] = fn; }
  move(state) { this.connectionState = state; this._h.connectionstatechange?.(); }
  close() { this.closed = true; this.connectionState = 'closed'; }
}
function adapterWith(pc) {
  const a = new OpenAIWebRTCAdapter();
  a._pc = pc;
  pc.addEventListener('connectionstatechange', () => a._watchConnection());
  const closed = [];
  a.on('closed', (evt) => closed.push(evt.reason));
  return { a, closed };
}

// D2: failed ends it at once, said once.
{
  const pc = new FakePC();
  const { closed } = adapterWith(pc);
  pc.move('connected');
  pc.move('failed');
  assert.deepEqual(closed, ['connection_lost'], 'a failed connection is reported as closed');
  assert.equal(pc.closed, true, 'and the transport is closed');
  pc.move('failed');
  assert.deepEqual(closed, ['connection_lost'], 'once');
}

// D2: a short disconnect that recovers is not an ending; one that lasts past the grace is.
{
  const realTimeout = globalThis.setTimeout;
  const timers = [];
  globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  try {
    const pc = new FakePC();
    const { closed } = adapterWith(pc);
    pc.move('disconnected');
    pc.move('connected');                  // back within the grace (Wi-Fi to cellular, ICE recovered)
    timers.at(-1)?.fn();
    assert.deepEqual(closed, [], 'a disconnect that recovers within the grace keeps the call');
    pc.move('disconnected');
    assert.ok(timers.at(-1).ms >= 3000, 'the grace is a few seconds, not instant');
    timers.at(-1).fn();                    // still disconnected when the grace passes
    assert.deepEqual(closed, ['connection_lost'], 'a disconnect that lasts is reported as closed');
  } finally {
    globalThis.setTimeout = realTimeout;
  }
}

// D2: end() closes the connection without a second report (the controller's own end).
{
  const pc = new FakePC();
  const { a, closed } = adapterWith(pc);
  a.end('user_ended');
  pc.move('closed');
  assert.deepEqual(closed, ['user_ended'], 'an ordinary end is reported once, with its own reason');
}

// D2 through the controller: the adapter's closed ends the call (the page then says it ended and keeps the turns).
{
  const pc = new FakePC();
  const { a } = adapterWith(pc);
  const ended = [];
  const c = new RealtimeVoiceController({});
  c._adapter = a; c._state = 'active'; c._wireAdapterEvents();
  c.endSession = (reason) => { ended.push(reason); };
  pc.move('failed');
  assert.deepEqual(ended, ['disconnect'], 'the controller ends the call when the connection is lost');
}

console.log('walk session keep-alive: screen wake lock on every call (D1) and lost connections reported (D2) passed; no provider or microphone.');
