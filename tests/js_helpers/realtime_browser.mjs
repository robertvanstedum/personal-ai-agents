// A stand-in browser for realtime calls: socket, peer connection, microphone, audio contexts with analysers, fetch and the
// clock. Sound is what a test puts in `sound.learner` and `sound.tutor`: stretches [from, to] in milliseconds on that clock.
// No provider, network or microphone.
import assert from 'node:assert/strict';

export const world = { t: 1000, sockets: [], peers: [], contexts: [], tracks: [], minted: [], posted: [], reviews: [], order: [], next: {} };
export const sound = { learner: [], tutor: [] };
export const flush = async (n = 12) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

export function reset() {
  Object.assign(world, { sockets: [], peers: [], contexts: [], tracks: [], minted: [], posted: [], reviews: [], order: [], next: {} });
  sound.learner = []; sound.tutor = [];
}

// ── the clock: performance.now, Date.now and every timer run on world.t, moved only by advance() ──
const timers = new Map(), realDate = Date.now();
let id = 0;
const add = (fn, ms, every) => { timers.set(++id, { fn, at: world.t + Math.max(0, ms || 0), every: every ? Math.max(1, ms) : 0 }); return id; };
export const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms) => add(fn, ms, false);
globalThis.setInterval = (fn, ms) => add(fn, ms, true);
globalThis.clearTimeout = globalThis.clearInterval = (n) => { timers.delete(n); };
Object.defineProperty(globalThis, 'performance', { configurable: true, value: { now: () => world.t } });
Date.now = () => realDate + world.t;
export async function advance(ms) {
  const end = world.t + ms;
  for (;;) {
    await flush(4);
    let next = null;
    for (const [n, timer] of timers) if (timer.at <= end && (next === null || timer.at < timers.get(next).at)) next = n;
    if (next === null) break;
    const timer = timers.get(next);
    world.t = Math.max(world.t, timer.at);
    if (timer.every) timer.at += timer.every; else timers.delete(next);
    timer.fn();
  }
  world.t = end;
  await flush(4);
}

export const open = () => world.sockets.filter((s) => s.readyState !== 3).length
  + world.peers.filter((p) => p.connectionState !== 'closed').length;
export const live = () => world.tracks.filter((t) => t.readyState === 'live').length;

class Socket {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 0; this.on = {}; this.sent = []; world.sockets.push(this); world.order.push('open'); }
  addEventListener(kind, fn) { (this.on[kind] ||= []).push(fn); }
  fire(kind, e = {}) { for (const fn of this.on[kind] || []) fn(e); }
  send(frame) { this.sent.push(JSON.parse(frame)); }
  message(event) { this.fire('message', { data: JSON.stringify(event) }); }
  connect() { this.readyState = 1; this.fire('open'); this.message({ type: 'session.updated' }); }
  // Closing takes a round trip, as in a browser; a test can hold it with world.next.slowClose.
  close() {
    if (this.readyState >= 2) return;
    this.readyState = 2;
    if (!world.next.slowClose) setTimeout(() => this.closed(), 50);
  }
  closed() { if (this.readyState === 3) return; this.readyState = 3; world.order.push('closed'); this.fire('close'); }
}
class Peer {
  constructor() { this.connectionState = 'new'; world.peers.push(this); world.order.push('open'); }
  addTrack() {}
  createDataChannel() { const dc = { on: {}, sent: [], addEventListener(k, f) { this.on[k] = f; }, close() {}, send(f) { this.sent.push(JSON.parse(f)); } }; this.dc = dc; return dc; }
  async createOffer() { return { sdp: 'offer' }; }
  async setLocalDescription() {}
  async setRemoteDescription() {}
  connect() { this.connectionState = 'connected'; this.ontrack?.({ streams: [{ tutor: true }] }); this.dc.on.open(); }
  message(event) { this.dc.on.message({ data: JSON.stringify(event) }); }
  close() { if (this.connectionState !== 'closed') { this.connectionState = 'closed'; world.order.push('closed'); } }
}
class Node { connect(to) { this.to = [...(this.to || []), to]; to?.from?.push(this); } disconnect() { this.gone = true; } }
class Analyser extends Node {
  constructor(context) { super(); this.context = context; this.from = []; }
  getFloatTimeDomainData(out) {
    const who = this.from.some((n) => n.stream?.tutor || n.played) ? 'tutor' : 'learner', rate = this.context.sampleRate;
    for (let i = 0; i < out.length; i++) {
      const at = world.t - ((out.length - 1 - i) / rate) * 1000;
      out[i] = sound[who].some(([from, to]) => at >= from && at <= to) ? (i % 2 ? 0.2 : -0.2) : 0;
    }
  }
}
class Context {
  constructor(options = {}) { this.sampleRate = options.sampleRate || 48000; this.state = 'suspended'; this.currentTime = 1; this.destination = new Node(); this.probe = !options.sampleRate; world.contexts.push(this); }
  async resume() { if (this.state !== 'closed') this.state = 'running'; }
  async close() { this.state = 'closed'; }
  createMediaStreamSource(stream) { const n = new Node(); n.stream = stream; return n; }
  createScriptProcessor() { return new Node(); }
  createAnalyser() { return new Analyser(this); }
  createBuffer(_c, length, rate) { return { duration: length / rate, copyToChannel() {} }; }
  createBufferSource() { const n = new Node(); Object.assign(n, { played: true, on: {}, addEventListener(k, f) { this.on[k] = f; }, start() {}, stop() {} }); (this.sources ||= []).push(n); return n; }
}
globalThis.WebSocket = Socket; globalThis.RTCPeerConnection = Peer; globalThis.AudioContext = Context;
export const AudioContextClass = Context;
globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible', createElement: () => ({ addEventListener() {}, pause() {} }) });
const lock = () => ({ held: true, async release() { this.held = false; }, addEventListener() {} });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
  userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605 Version/19.0 Mobile Safari/604',
  wakeLock: { async request() { const l = lock(); (world.locks ||= []).push(l); return l; } },
  mediaDevices: { async getUserMedia() {
    const track = { readyState: 'live', kind: 'audio', stop() { this.readyState = 'ended'; }, addEventListener() {} };
    world.tracks.push(track);
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } } } });
globalThis.fetch = async (url, options = {}) => {
  const to = String(url);
  if (to.startsWith('https://api.openai.com/')) return { ok: true, status: 200, text: async () => 'answer' };
  const body = JSON.parse(options.body || '{}');
  if (to.endsWith('/measurements')) { world.posted.push(body); return { ok: true, status: 200, json: async () => ({ ok: true }) }; }
  if (!to.endsWith('/bootstrap')) { world.reviews.push([to, body]); return { ok: true, status: 200, json: async () => ({ ok: true }) }; }
  // A mint while anything of an earlier call is open would be two calls at once.
  assert.equal(open(), 0, 'a call was started while another connection is open');
  assert.equal(live(), 0, 'a call was started while a microphone is live');
  world.minted.push(body); world.order.push(`mint ${body.model}`);
  const refuse = world.next.refuse;
  if (refuse) { world.next.refuse = null; return { ok: false, status: refuse.status, json: async () => ({ ok: false, error: refuse.error }) }; }
  return { ok: true, status: 200, json: async () => ({ ok: true, provider: body.provider, requested_model: body.model, served_model: 'unknown', voice: 'v1',
    client_secret: 's', ephemeral_token: 't', session_config: {}, warning_minutes: 20, max_minutes: 30 }) };
};

/** The newest connection, whichever provider it is. */
export function line() {
  const provider = world.minted[world.minted.length - 1].provider;
  const list = provider === 'openai' ? world.peers : world.sockets, conn = list[list.length - 1];
  let n = 0;
  return { provider, conn, connect: () => conn.connect(), say: (event) => conn.message(event),
    sent: () => (provider === 'openai' ? conn.dc.sent : conn.sent),
    // The learner speaks for 1 s, the provider hears 1.2 s of silence, the transcript arrives.
    async learner(text, { stopDelay = 1200 } = {}) {
      const from = world.t;
      this.say({ type: 'input_audio_buffer.speech_started' });
      sound.learner.push([from, from + 1000]);
      await advance(1000 + stopDelay);
      this.say({ type: 'input_audio_buffer.speech_stopped' });
      this.say({ type: 'conversation.item.input_audio_transcription.completed', item_id: `u${world.t}`, transcript: text, event_id: `e${world.t}` });
      return from + 1000;
    },
    // The tutor's reply: the first packet now, sound after `delay`, for `long`.
    async tutor(text, { delay = 300, long = 1000, drained = true, status = 'completed' } = {}) {
      const rid = `r${world.t}-${++n}`;
      this.say({ type: 'response.created', response: { id: rid } });
      if (provider === 'openai') this.say({ type: 'output_audio_buffer.started', response_id: rid });
      else this.say({ type: 'response.output_audio.delta', response_id: rid, delta: Buffer.alloc(960).toString('base64') });
      this.say({ type: 'response.output_audio_transcript.done', item_id: `a${rid}`, transcript: text, event_id: `t${rid}` });
      if (long) sound.tutor.push([world.t + delay, world.t + delay + long]);
      await advance(delay + long);
      this.say({ type: 'response.done', response: { id: rid, status, output: [{ content: [{ type: 'output_audio' }] }] } });
      if (drained) this.drain(rid);
      return rid;
    },
    drain(rid) {
      if (provider === 'openai') this.say({ type: 'output_audio_buffer.stopped', response_id: rid });
      else for (const s of world.contexts.flatMap((c) => c.sources || [])) s.on.ended?.();
    } };
}
