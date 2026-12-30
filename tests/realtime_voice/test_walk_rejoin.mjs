// The owner's walk tests, 4 Dec 2026: a dropped line ended MC's walk with nothing said. Now a call that ends without End
// keeps what was said (End is posted for that session), says it is reconnecting, and starts a new call in the same
// conversation, which says one short line and goes on. After three drops in one call it stops, says so, and tells the
// page (onLost). End pressed by the owner is never treated as a drop. No provider, microphone or network: a fake
// controller served from a temporary folder, and a fake fetch.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'walk-rejoin-'));
fs.mkdirSync(path.join(dir, 'mc/voice/static'), { recursive: true });
fs.writeFileSync(path.join(dir, 'mc/voice/static/realtime-voice-controller.js'), `
let n = 0;
export class RealtimeVoiceController {
  constructor(hooks) { if (globalThis.__refuse) hooks = { ...hooks, onSessionInfo: null, onStateChange: () => hooks.onFatalError(globalThis.__refuse) };
    this.hooks = hooks; this.spoken = []; this.ended = []; globalThis.__controllers.push(this); }
  async startSession(opts) {
    this.opts = opts; n += 1;
    this.hooks.onStateChange?.('connecting');
    this.hooks.onSessionInfo?.({ voice_session_id: 'vs-' + n });
    if (globalThis.__voice) this.hooks.onCredential?.({ voice: globalThis.__voice });
    this.hooks.onStateChange?.('active');
  }
  speak(line) { this.spoken.push(line); }
  endSession(reason) { this.ended.push(reason); this.hooks.onStateChange?.('ended'); }
  drop() { this.hooks.onStateChange?.('ended'); }          // the line dropped: the controller ended on its own
}`);
globalThis.__controllers = [];
const posts = [];
globalThis.fetch = async (url, init) => { posts.push({ url: String(url), body: JSON.parse(init.body) }); return { json: async () => ({}) }; };
globalThis.document = { addEventListener() {}, removeEventListener() {}, querySelector: () => null };
Object.defineProperty(globalThis, 'navigator', { value: { onLine: true }, configurable: true, writable: true });
globalThis.window = { addEventListener() {}, removeEventListener() {} };

const root = new URL('../../', import.meta.url);
const { startMcWalk } = await import(new URL('minimoi_portal/guild_ui/static/js/mc_voice_walk.js', root));
const settle = () => new Promise((r) => setTimeout(r, 20));
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms) => realTimeout(fn, Math.min(ms, 5));     // the 4 s wait for End, shortened for the test

function walk(extra = {}) {
  const said = []; let lost = 0;
  const started = startMcWalk({
    api: pathToFileURL(dir).href, headers: () => ({}), current: () => true,
    say: (t) => said.push(t), setPhase: () => {}, saved: () => {}, conversationId: 'conv-1', paint: () => {},
    onLost: () => { lost += 1; }, ...extra,
  });
  return { started, said, lost: () => lost };
}

// One drop: End posted for the dropped session with its turns, a new call in the same conversation, one line said.
{
  globalThis.__controllers.length = 0; posts.length = 0;
  const w = walk();
  const handle = await w.started;
  const first = globalThis.__controllers[0];
  first.hooks.onUserTurn('Wie buchstabiert man passt?');
  first.drop();
  await settle(); await settle();
  const end = posts.find((p) => p.url.endsWith('/walk/end'));
  assert.ok(end, 'the dropped call is ended on the server, so what was said is kept');
  assert.match(end.body.session, /^vs-\d+$/, 'the dropped session, by its id');
  assert.equal(end.body.conversation, 'conv-1');
  assert.deepEqual(end.body.turns.map((t) => t.text), ['Wie buchstabiert man passt?']);
  assert.ok(w.said.includes('Line dropped. Reconnecting…'), 'the page says it is reconnecting');
  assert.equal(globalThis.__controllers.length, 2, 'a new call is started');
  const second = globalThis.__controllers[1];
  assert.equal(second.opts.conversation_id, 'conv-1', 'in the same conversation, so its briefing has the last call');
  assert.equal(second.spoken.length, 1, 'the new call says one short line');
  assert.match(second.spoken[0], /dropped for a moment/);
  assert.ok(w.said.includes('Back. Listening…'));
  // End pressed by the owner is not a drop.
  handle.stop('user_ended');
  await settle();
  assert.equal(globalThis.__controllers.length, 2, 'End is never followed by a reconnect');
  assert.deepEqual(second.ended, ['user_ended']);
  assert.equal(w.lost(), 0);
}

// The first start sends the voice choice the menu shows and says which voice speaks; a reconnect sends none, so a change made
// meanwhile never ends the walk (specs/partner-voices-2026-12-30.md).
{
  globalThis.__controllers.length = 0; posts.length = 0; globalThis.__voice = 'sage';
  const w = walk({ voiceRevision: '3' });
  const handle = await w.started;
  assert.ok(w.said.includes('Speaking as Sage. Listening…'));
  globalThis.__controllers[0].drop();
  await settle(); await settle();
  assert.deepEqual(globalThis.__controllers.map((c) => c.opts.voice_revision), [3, undefined]);
  handle.stop('user_ended');
  await settle();
  delete globalThis.__voice;
}

// A page with an older choice: nothing starts, the plain words, and the shared menu is told to read again.
{
  globalThis.__controllers.length = 0; posts.length = 0;
  globalThis.__refuse = { reason: 'bootstrap_rejected', status: 409, detail: 'voice_changed' };
  const told = [];
  globalThis.document.dispatchEvent = (e) => told.push(e.type);
  const w = walk({ voiceRevision: '0' });
  await assert.rejects(w.started, /changed in another tab\. The menu has been refreshed; start again/);
  assert.deepEqual([...new Set(told)], ['partner:settings-stale']);
  delete globalThis.__refuse;
}

// Three drops are reconnected; the fourth stops the call, says so, and tells the page.
{
  globalThis.__controllers.length = 0; posts.length = 0;
  const w = walk();
  await w.started;
  for (let i = 0; i < 4; i += 1) {
    globalThis.__controllers.at(-1).drop();
    await settle(); await settle();
  }
  assert.equal(globalThis.__controllers.length, 4, 'three reconnects, then no more');
  assert.equal(w.lost(), 1, 'the page is told the call is over');
  assert.ok(w.said.some((t) => /keeps dropping/.test(t)), 'and the owner hears why');
  assert.equal(posts.filter((p) => p.url.endsWith('/walk/end')).length, 4, 'every dropped call is kept');
}

// End pressed while a reconnect is still starting: the session the server had just opened is ended there, and is not used.
{
  globalThis.__controllers.length = 0; posts.length = 0;
  const w = walk();
  const handle = await w.started;
  handle.stop('user_ended');
  posts.length = 0;
  globalThis.__controllers[0].hooks.onSessionInfo({ voice_session_id: 'vs-late' });
  await settle();
  assert.deepEqual(posts.filter((p) => p.url.endsWith('/walk/end')).map((p) => p.body.session), ['vs-late']);
}

globalThis.setTimeout = realTimeout;
fs.rmSync(dir, { recursive: true, force: true });
console.log('walk rejoin: a dropped call is kept and reconnected in the same conversation, End is never a drop, three drops then stop; no provider or microphone.');
