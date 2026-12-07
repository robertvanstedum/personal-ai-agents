// #799, the owner's design (5 Dec 2026): "if I don't speak for a long time it asks me if I'm there. waits some more, then
// stops". The shared controller's opt-in quiet check: after askAfterMs with nobody speaking (nothing in flight, the host not
// busy) the voice asks once whether he is still there; a word of his starts again; no word within endAfterMs after that
// ends the call with the reason "quiet". The walk stops (no reconnect), says so, and keeps what was said. No provider,
// microphone or network: a fake clock, a fake adapter and a fake controller for the walk.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

let clock = 5_000_000;
const realNow = Date.now;
Date.now = () => clock;
const timers = [];
const realSetInterval = globalThis.setInterval, realClearInterval = globalThis.clearInterval;
globalThis.setInterval = (fn, ms) => { timers.push({ fn, ms, live: true }); return timers.length; };
globalThis.clearInterval = (id) => { if (typeof id === 'number' && timers[id - 1]) timers[id - 1].live = false; };
globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {}, querySelector: () => null };
Object.defineProperty(globalThis, 'navigator', { value: { onLine: true }, configurable: true, writable: true });
globalThis.window = { addEventListener() {}, removeEventListener() {} };

const { RealtimeVoiceController } = await import('../../core/realtime_voice/static/realtime-voice-controller.js');

// A controller on a synthetic transport, active, with its quiet check (the settings a host passes).
function call(quietCheck, extra = {}) {
  const listeners = {};
  const quiet = [], notes = [];
  const c = new RealtimeVoiceController({ quietCheck, onQuiet: (stage) => quiet.push(stage), onDiagnostic: (d) => notes.push(d), ...extra });
  const spoken = [], ended = [];
  c._adapter = { on: (name, fn) => { (listeners[name] ||= []).push(fn); } };
  c._wireAdapterEvents();
  c.speak = (line) => { spoken.push(line); return true; };
  c.endSession = (reason) => { ended.push(reason); c._setState('ended'); };
  c._setState('active');
  const emit = (name, e = {}) => { for (const fn of listeners[name] || []) fn(e); };
  return { c, quiet, spoken, ended, emit, notes };
}
// Seconds pass; the quiet check's interval runs once a second.
function pass(seconds) {
  for (let s = 0; s < seconds; s += 1) {
    clock += 1000;
    for (const t of timers) if (t.live && t.ms === 1000) t.fn();
  }
}
let n = 0;

// No option: no quiet check (German and Portuguese).
{
  const before = timers.filter((t) => t.ms === 1000).length;
  const x = call(null);
  pass(600);
  assert.equal(timers.filter((t) => t.ms === 1000).length, before, 'no quiet interval');
  assert.deepEqual(x.spoken, []); assert.deepEqual(x.ended, []);
  n++;
}

// The owner's rule: 20-30 s of quiet goes on; at 60 s the voice asks once; 30 s more with no word ends it as "quiet".
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  pass(30);
  assert.deepEqual(x.spoken, [], 'half a minute of quiet: nothing');
  pass(30);
  assert.equal(x.spoken.length, 1, 'a minute: the voice asks');
  assert.match(x.spoken[0], /still there/);
  assert.deepEqual(x.quiet, ['asked']);
  pass(29);
  assert.deepEqual(x.ended, [], 'not yet');
  pass(1);
  assert.deepEqual(x.ended, ['quiet']);
  assert.deepEqual(x.quiet, ['asked', 'ending']);
  pass(120);
  assert.equal(x.spoken.length, 1, 'asked once'); assert.deepEqual(x.ended, ['quiet'], 'ended once');
  n++;
}

// A word of his after the question takes it back: the clock starts again and it may ask again later.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  pass(60);
  x.emit('assistant_started'); pass(3); x.emit('assistant_stopped');   // the question is said
  pass(20);
  x.emit('speech_started'); x.emit('input_transcript', { text: "yes, I'm here" }); pass(1); x.emit('speech_stopped');
  pass(50);
  assert.deepEqual(x.ended, [], 'he answered: the call goes on');
  assert.equal(x.spoken.length, 1);
  pass(8);
  assert.equal(x.spoken.length, 1);
  pass(1);
  assert.equal(x.spoken.length, 2, 'another long quiet, counted from his words: asked again');
  n++;
}

// The voice's own speech starts the clock again but never answers the question.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  pass(60);
  x.emit('assistant_started'); pass(5); x.emit('assistant_stopped');
  pass(29);
  assert.deepEqual(x.ended, []);
  pass(1);
  assert.deepEqual(x.ended, ['quiet'], '30 s after the question finished playing');
  n++;
}

// A lookup still running (the host says busy), or a page request in flight, is not quiet.
{
  let busy = true;
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 }, { quietBusy: () => busy });
  pass(100);
  assert.deepEqual(x.spoken, [], 'a lookup of 100 s: no question');
  busy = false;
  pass(59);
  assert.deepEqual(x.spoken, []);
  pass(1);
  assert.equal(x.spoken.length, 1, 'the quiet counts from when the lookup ended');
  const y = call({ askAfterMs: 60000, endAfterMs: 30000 });
  y.c._inflight = { kind: 'turn' };
  pass(120);
  assert.deepEqual(y.spoken, [], 'a response in flight is not quiet');
  y.c._inflight = null;
  const z = call({ askAfterMs: 60000, endAfterMs: 30000 }, { quietBusy: () => { throw new Error('host'); } });
  pass(60);
  assert.equal(z.spoken.length, 1, 'a host whose busy() throws is not busy; nothing breaks');
  n++;
}

// Bounds: a host cannot make it ask every second or never end; a missing value takes the default.
{
  const x = call({ askAfterMs: 1000, endAfterMs: 1 });
  pass(19);
  assert.deepEqual(x.spoken, [], 'never before 20 s');
  pass(1);
  assert.equal(x.spoken.length, 1);
  pass(10);
  assert.deepEqual(x.ended, ['quiet'], 'the end at least 10 s after');
  const y = call({});
  pass(119); assert.deepEqual(y.spoken, []); pass(1); assert.equal(y.spoken.length, 1, 'defaults: 2 minutes (the owner, 5 Dec)');
  pass(119); assert.deepEqual(y.ended, []); pass(1); assert.deepEqual(y.ended, ['quiet'], 'then 2 more minutes');
  n++;
}

// Ending the call (End, a lost line) stops the quiet check.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  x.c._setState('ended');
  pass(200);
  assert.deepEqual(x.spoken, []); assert.deepEqual(x.ended, []);
  n++;
}

// The owner's test (5 Dec 2026): background noise kept a call open. A start of speech that never becomes words is not him:
// it neither starts the clock again nor takes back the question, and it is counted for the log.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  for (let i = 0; i < 4; i += 1) {
    pass(14); x.emit('speech_started'); pass(1); x.emit('speech_stopped'); x.emit('input_transcript', { text: ' ' });
  }
  assert.deepEqual(x.spoken, [], 'a blip under way at 60 s: the question waits for it to end');
  pass(1);
  assert.equal(x.spoken.length, 1, 'noise every 15 s: still asked, right after the 60 s mark');
  pass(10); x.emit('speech_started'); pass(1); x.emit('speech_stopped');
  pass(19);
  assert.deepEqual(x.ended, ['quiet'], 'noise does not answer the question: the call ends 30 s after it');
  assert.ok(x.notes.some((d) => d.kind === 'client' && d.state === 'quiet_noise' && /^starts:\d+$/.test(d.why)), 'the log hears of the noise');
  n++;
}

// His turn (a start of speech with no end, a hum the provider keeps hearing) only waits; past two minutes it holds
// nothing, and the call still asks and ends. Each hold is logged with its reason.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 });
  x.emit('speech_started');
  pass(120);
  assert.deepEqual(x.spoken, [], 'never over him while his turn lasts');
  pass(1);
  assert.equal(x.spoken.length, 1, 'a turn that never ends holds for two minutes at most (from the first check)');
  pass(30);
  assert.deepEqual(x.ended, ['quiet']);
  const why = x.notes.filter((d) => d.state === 'quiet_held').map((d) => d.why);
  assert.ok(why.includes('his_turn') && why.includes('his_turn:overdue'), JSON.stringify(why));
  n++;
}

// A busy state that never clears (a reply or lookup marked open for good) cannot keep the call open: after two minutes it
// counts as quiet. The host may name the reason; the log gets it, at most once a minute and twenty times a call.
{
  const x = call({ askAfterMs: 60000, endAfterMs: 30000 }, { quietBusy: () => 'responding' });
  pass(179);
  assert.deepEqual(x.spoken, []);
  pass(1);
  assert.equal(x.spoken.length, 1, 'stuck busy: two minutes, then the usual minute of quiet');
  pass(30);
  assert.deepEqual(x.ended, ['quiet'], 'and the call ends');
  const held = x.notes.filter((d) => d.state === 'quiet_held');
  assert.equal(held[0].why, 'busy:responding');
  assert.ok(held.some((d) => d.why === 'busy:responding:overdue'));
  assert.ok(x.notes.length <= 20, 'at most twenty notes a call');
  const y = call({ askAfterMs: 60000, endAfterMs: 30000 }, { quietBusy: () => true });
  pass(2);
  assert.equal(y.notes.find((d) => d.state === 'quiet_held').why, 'busy:host', 'a host that answers true: busy:host');
  n++;
}

// The walk: the quiet end stops the call (no reconnect), says so, keeps what was said, and tells the page.
{
  Date.now = realNow;
  globalThis.setInterval = realSetInterval; globalThis.clearInterval = realClearInterval;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'walk-quiet-'));
  fs.mkdirSync(path.join(dir, 'mc/voice/static'), { recursive: true });
  fs.writeFileSync(path.join(dir, 'mc/voice/static/realtime-voice-controller.js'), `
export class RealtimeVoiceController {
  constructor(hooks) { this.hooks = hooks; this.ended = []; globalThis.__walk.push(this); }
  async startSession() { this.hooks.onSessionInfo?.({ voice_session_id: 'vs-q' }); this.hooks.onStateChange?.('active'); }
  speak() {}
  endSession(reason) { this.ended.push(reason); this.hooks.onStateChange?.('ended'); }
}`);
  globalThis.__walk = [];
  const posts = [];
  globalThis.fetch = async (url, init) => { posts.push({ url: String(url), body: JSON.parse(init.body) }); return { json: async () => ({}) }; };
  const { startMcWalk } = await import(new URL('../../minimoi_portal/guild_ui/static/js/mc_voice_walk.js', import.meta.url));
  const said = []; let lost = 0;
  await startMcWalk({
    api: pathToFileURL(dir).href, headers: () => ({}), current: () => true, say: (t) => said.push(t), setPhase: () => {},
    saved: () => {}, conversationId: 'conv-q', paint: () => {}, onLost: () => { lost += 1; },
    quiet: { ask_seconds: 60, end_seconds: 30 },
  });
  const c = globalThis.__walk[0];
  assert.deepEqual(c.hooks.quietCheck, { askAfterMs: 60000, endAfterMs: 30000 }, 'the server\'s times, in ms');
  c.hooks.onUserTurn('Was steht morgen an?');
  c.hooks.onQuiet('asked');
  c.hooks.onQuiet('ending');
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(globalThis.__walk.length, 1, 'no reconnect after a quiet end');
  assert.deepEqual(c.ended, ['quiet']);
  assert.ok(said.includes('Voice stopped: no answer for a while. What was said is kept; typing still works.'));
  assert.ok(!said.includes('Line dropped. Reconnecting…'));
  assert.equal(lost, 1, 'the page lets the call go');
  const end = posts.find((p) => p.url.endsWith('/walk/end'));
  assert.deepEqual(end.body.turns.map((t) => t.text), ['Was steht morgen an?'], 'what was said is kept');
  assert.deepEqual(posts.filter((p) => p.url.endsWith('/walk/client')).map((p) => p.body.state), ['live', 'quiet_asked', 'quiet_ending']);
  // A walk with no times from the server has no quiet check.
  globalThis.__walk.length = 0;
  await startMcWalk({ api: pathToFileURL(dir).href, headers: () => ({}), current: () => true, say: () => {}, setPhase: () => {},
    saved: () => {}, conversationId: 'c', paint: () => {}, onLost: () => {} });
  assert.equal(globalThis.__walk[0].hooks.quietCheck, null);
  n++;
}

console.log(`${n} quiet-check scenarios passed (#799: a long quiet asks, then ends; his word takes it back); no provider or microphone.`);
