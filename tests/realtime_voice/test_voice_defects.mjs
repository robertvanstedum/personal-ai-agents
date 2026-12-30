// The voice defects of 30 Dec 2026 (specs/voice-defects-2026-12-30.md), on the real controller, both real adapters, the real
// direct-session module and the real shared menu. The browser is a stand-in (socket, peer connection, microphone, audio,
// fetch): no provider, network or microphone. German, Portuguese and MC's walk run the controller without pageResponses;
// MC's and Chief of Staff's direct calls run it with pageResponses.
import assert from 'node:assert/strict';

const S = '../../core/realtime_voice/static/';
const { RealtimeVoiceController } = await import(`${S}realtime-voice-controller.js`);
const Direct = await import(`${S}direct-voice-session.js`);
const { initPartnerMenu } = await import('../../core/founders_ui/static/partner-menu.js');
const flush = async (n = 8) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };
const gate = () => { let open; const p = new Promise((r) => { open = r; }); return { p, open }; };

// ── the stand-in browser ──
let world;
class Socket {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 0; this.on = {}; this.sent = []; world.sockets.push(this); }
  addEventListener(kind, fn) { (this.on[kind] ||= []).push(fn); }
  fire(kind, e = {}) { for (const fn of this.on[kind] || []) fn(e); }
  send(frame) { this.sent.push(JSON.parse(frame)); }
  open() { if (this.readyState !== 3) this.readyState = 1; this.fire('open'); }
  message(event) { this.fire('message', { data: JSON.stringify(event) }); }
  // As a browser does: closing a socket that is still connecting reports an error, then the close.
  close() {
    if (this.readyState === 3) return;
    const connecting = this.readyState === 0;
    this.readyState = 3;
    queueMicrotask(() => { if (connecting) this.fire('error'); this.fire('close'); });
  }
}
class Peer {
  constructor() { this.closed = false; this.connectionState = 'new'; world.peers.push(this); }
  addTrack() {}
  createDataChannel() { this.dc = { on: {}, addEventListener(k, f) { this.on[k] = f; }, close() {}, send() {} }; return this.dc; }
  async createOffer() { await world.offer?.p; return { sdp: 'offer' }; }
  async setLocalDescription() {}
  async setRemoteDescription() { if (this.closed) throw new Error('closed'); this.remote = true; }
  close() { this.closed = true; this.connectionState = 'closed'; }
}
class Audio {
  constructor() { this.state = 'suspended'; this.currentTime = 1; this.destination = {}; world.contexts.push(this); }
  async resume() { await world.resume?.p; if (this.state !== 'closed') this.state = 'running'; }
  close() { this.state = 'closed'; }
  createMediaStreamSource() { return { connect() {} }; }
  createScriptProcessor() { return { connect() {}, disconnect() {} }; }
  createBuffer(_c, length, rate) { return { duration: length / rate, copyToChannel() {} }; }
  createBufferSource() { const s = { connect() {}, addEventListener() {}, start() { world.played += 1; }, stop() { world.stopped += 1; } }; return s; }
}
globalThis.WebSocket = Socket; globalThis.RTCPeerConnection = Peer; globalThis.AudioContext = Audio;
const page = () => Object.assign(new EventTarget(), { visibilityState: 'visible', createElement: () => ({ addEventListener() {}, pause() {} }) });
globalThis.document = page();
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: { async getUserMedia() {
  await world.mic?.p;
  const track = { live: true, stop() { this.live = false; }, addEventListener() {} };
  world.tracks.push(track);
  return { getTracks: () => [track], getAudioTracks: () => [track] };
} } } });
globalThis.fetch = async (url) => {
  if (String(url).startsWith('https://api.openai.com/')) { world.offers += 1; await world.answer?.p; return { ok: true, text: async () => 'answer' }; }
  await world.mint?.p;
  if (world.mintFails) throw new Error('offline');
  return { ok: true, json: async () => ({ provider: world.provider, requested_model: 'grok-voice-latest', served_model: 'unknown', ephemeral_token: 't',
    client_secret: 's', voice_session_id: 'vs-1', warning_minutes: 20, max_minutes: 30, session_config: {} }) };
};
const fresh = (provider, gates = {}) => { world = { provider, sockets: [], peers: [], contexts: [], tracks: [], played: 0, stopped: 0, offers: 0, ...gates }; return world; };

function call(provider, options = {}) {
  const seen = { states: [], finals: [], fatals: [], errors: [], phases: [], infos: [] };
  const c = new RealtimeVoiceController({ bootstrapUrl: './b', openingInstruction: null, onUnbound() {}, onStateChange: (s) => seen.states.push(s),
    onFinalize: (r) => seen.finals.push(r), onFatalError: (e) => seen.fatals.push(e), onProviderError: (e) => seen.errors.push(e),
    onInputState: (p) => seen.phases.push(p), onSessionInfo: (i) => seen.infos.push(i), ...options });
  return { c, seen, started: c.startSession({ provider, persona: 'p', scene: 's' }) };
}
// Everything a transport could still report, late.
async function late() {
  for (const s of world.sockets) { s.open(); s.message({ type: 'session.updated' }); }
  for (const p of world.peers) p.dc?.on.open?.();
  await flush();
}
let n = 0;
const both = [['the language pages and the walk', {}], ['the direct call', { pageResponses: true }]];

// ── 2. End at any point of connecting ──
for (const provider of ['openai', 'xai']) for (const [who, options] of both) {
  const steps = provider === 'openai' ? ['mint', 'mic', 'offer', 'answer'] : ['mint', 'mic', 'resume', 'socket'];
  for (const step of [...steps, 'mint fails']) {
    const held = gate(), name = `${provider}, ${who}, End during ${step}`;
    fresh(provider, step === 'mint fails' ? { mint: held, mintFails: true } : step === 'socket' ? {} : { [step]: held });
    const { c, seen, started } = call(provider, options);
    await flush();
    assert.equal(seen.finals.length, 0, name);
    assert.equal(c.endSession('user_ended'), undefined, name);                         // synchronous
    assert.equal(seen.finals.length, 1, name);
    held.open();
    await started; await flush();
    if (provider === 'openai' && step !== 'answer') assert.equal(world.offers, 0, `${name}: a session was asked for after End`);
    const atEnd = world.sockets.filter((s) => s.readyState !== 3).length + world.peers.filter((p) => !p.closed).length;
    assert.equal(atEnd, 0, `${name}: a transport stays open`);
    await late();
    assert.ok(world.tracks.every((t) => !t.live), `${name}: the microphone stays open`);
    assert.ok(world.contexts.every((a) => a.state === 'closed'), `${name}: an audio context stays open`);
    assert.deepEqual(seen.states.slice(-2), ['ending', 'ended'], name);
    assert.ok(!seen.states.includes('active'), `${name}: a late "connected"`);
    assert.equal(seen.finals.length, 1, `${name}: finalized once`);
    assert.deepEqual(seen.fatals, [], `${name}: a late error`);
    // A host with a server session is told it, so it can end it there.
    if (step === 'mint') assert.deepEqual(seen.infos.map((i) => i.voice_session_id), ['vs-1'], name);
    n++;
  }
}
// The provider refuses the start while the permission prompt is still open: a microphone granted later is released too.
{
  const held = gate();
  fresh('xai', { mic: held });
  const { seen } = call('xai');
  await flush();
  world.sockets[0].fire('error');
  assert.deepEqual(seen.states.slice(-2), ['ending', 'ended']);
  held.open(); await flush();
  assert.ok(world.tracks.length === 1 && !world.tracks[0].live);
  assert.equal(seen.finals.length, 1);
  n++;
}

async function live(provider, options) {
  fresh(provider);
  const got = call(provider, options);
  await got.started; await flush();
  if (provider === 'xai') { world.sockets[0].open(); world.sockets[0].message({ type: 'session.updated' }); } else world.peers[0].dc.on.open();
  await flush();
  assert.equal(got.c.state(), 'active');
  got.event = (e) => (provider === 'xai' ? world.sockets[0].message(e) : world.peers[0].dc.on.message({ data: JSON.stringify(e) }));
  return got;
}

// ── 1. The socket URL takes the requested model; the result records the served one ──
{
  const { c, seen } = await live('xai');
  assert.equal(world.sockets[0].url, 'wss://api.x.ai/v1/realtime?model=grok-voice-latest');
  c.endSession('user_ended');
  assert.equal(seen.finals[0].model, 'unknown');
  assert.equal(seen.infos[0].model, 'unknown');
  n++;
}

// ── 3. A provider error ends the call, says why, and never claims a reconnect ──
for (const provider of ['openai', 'xai']) for (const [who, options] of both) {
  const name = `${provider}, ${who}`;
  const { c, seen, event } = await live(provider, options);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'i1', transcript: 'Guten Tag', event_id: 'e1' });
  if (provider === 'openai') {                                       // one utterance not transcribed: the call goes on, and says so
    event({ type: 'conversation.item.input_audio_transcription.failed', item_id: 'i2', error: { message: 'noise' } });
    assert.equal(c.state(), 'active', name);
    assert.equal(seen.phases[seen.phases.length - 1], 'not_transcribed', name);
  }
  event({ type: 'error', error: { code: 'response_cancel_not_active', message: 'nothing to cancel' } });      // a healthy notice
  assert.equal(c.state(), 'active', name);
  event({ type: 'error', error: { code: 'server_error', message: 'The server had an error' } });
  assert.equal(c.state(), 'ended', name);
  await late();
  assert.deepEqual(seen.states, ['requesting_mic', 'connecting', 'active', 'ending', 'ended'], name);
  assert.equal(seen.errors.length, 1, name); assert.equal(seen.errors[0].detail, 'The server had an error', name);
  assert.ok(world.tracks.every((t) => !t.live), name);
  assert.equal(world.sockets.filter((s) => s.readyState !== 3).length + world.peers.filter((p) => !p.closed).length, 0, name);
  assert.equal(seen.finals.length, 1, name);
  assert.deepEqual(seen.finals[0].turns.map((t) => t.text), ['Guten Tag'], `${name}: what was said is kept`);
  assert.equal(seen.finals[0].partial_reason, 'recoverable_error_no_retry', name);
  n++;
}

// ── 4. xAI: nothing of a reply he spoke over is played later; the next reply is ──
{
  const CHUNK = Buffer.alloc(960).toString('base64');
  const audio = (id) => ({ type: 'response.output_audio.delta', ...(id ? { response_id: id } : {}), delta: CHUNK });
  const created = (id) => ({ type: 'response.created', response: id ? { id } : {} });
  for (const [first, second] of [['r1', 'r2'], [null, null]]) {      // with response ids, and with none
    const { event } = await live('xai');
    event(created(first)); event(audio(first));
    assert.equal(world.played, 1);
    event({ type: 'input_audio_buffer.speech_started' });
    assert.equal(world.stopped, 1);
    event(audio(first)); event(audio(first));
    assert.equal(world.played, 1, 'late chunks of the interrupted reply were played');
    event({ type: 'response.done', response: { ...(first ? { id: first } : {}), status: 'cancelled' } });
    event(created(second)); event(audio(second));
    assert.equal(world.played, 2, 'the next reply is heard');
    assert.ok(!world.sockets[0].sent.some((f) => f.type.includes('cancel')), 'no cancel event is claimed for xAI');
    n++;
  }
  // Spoken over before its first sound: it stays silent. Spoken after a reply was complete: only what is queued stops.
  const { event } = await live('xai');
  event(created('r1')); event({ type: 'input_audio_buffer.speech_started' }); event(audio('r1'));
  assert.equal(world.played, 0);
  event({ type: 'response.done', response: { id: 'r1', status: 'completed' } });
  event({ type: 'input_audio_buffer.speech_started' }); event(created('r2')); event(audio('r2'));
  assert.equal(world.played, 1);
  n++;
}

// ── 5. A stale Voice choice: the words, and the shared menu reads the saved choice again ──
for (const partner of ['Master Craftsman', 'Chief of Staff']) {
  globalThis.document = page();
  const node = (extra = {}) => ({ dataset: {}, options: [], hidden: true, addEventListener() {}, replaceChildren() {}, ...extra });
  const select = node({ value: 'openai', options: [{ value: 'openai', textContent: 'OpenAI' }, { value: 'xai', textContent: 'Grok' }] });
  const root = { ownerDocument: document,
    querySelector: (s) => (s === '[data-partner-voice]' ? select : node()) };
  let reads = 0;
  initPartnerMenu({ root, settingsUrl: '/x', request: async () => { reads += 1; return { ok: true, status: 200, body: { revision: 2,
    voice: { selected: 'xai', options: [{ provider: 'openai', available: true }, { provider: 'xai', available: true }] }, model_options: [] } }; } });
  const asked = [], refuse = { status: 409, detail: 'voice_changed' };
  class Controller {
    constructor(o) { this.o = o; }
    state() { return 'idle'; } sessionId() { return null; } endSession() {}
    async startSession(args) { asked.push(args.provider); this.o.onFatalError({ reason: 'bootstrap_rejected', ...refuse }); }
  }
  const start = async () => {
    const said = [];
    await Direct.directVoice({ page: { conversation: { id: 'c-1' } }, direct: { person: { name: partner }, default_provider: 'openai', bootstrap_url: '/b' },
      ui: { say: (t) => said.push(t), phase() {}, live() {}, elapsed() {}, notice() {}, propose() {}, ended() {} }, headers: () => ({}), fetch: globalThis.fetch,
      loadController: async () => ({ RealtimeVoiceController: Controller }) }).start(select.value);
    await flush();
    return said;
  };
  assert.deepEqual(await start(), ['Your voice setting changed in another tab. The menu has been refreshed; start again.'], partner);
  assert.equal(reads, 1, partner);
  assert.equal(select.value, 'xai', partner);
  refuse.detail = 'not_listening';                                    // another 409 says its own words and re-reads nothing
  assert.deepEqual(await start(), ['Voice is not available in this mode.'], partner);
  assert.equal(reads, 1, partner);
  assert.deepEqual(asked, ['openai', 'xai'], `${partner}: the next start uses the saved provider`);

  // The voice name and delivery this page shows go with the start, and the page says which voice the server minted.
  const starts = [], notices = [];
  class Named extends Controller {
    async startSession(args) { starts.push(args); this.o.onSessionInfo({ provider: args.provider, voice_session_id: 'vs-1', voice_notices: [] });
      this.o.onCredential({ requested_model: 'm', served_model: 'm', voice: 'sage' }); }
  }
  const session = () => Direct.directVoice({ page: { conversation: { id: 'c-1' } }, direct: { person: { name: partner }, default_provider: 'openai', bootstrap_url: '/b' },
    ui: { say() {}, phase() {}, live() {}, elapsed() {}, notice: (t) => notices.push(t), propose() {}, ended() {} }, headers: () => ({}), fetch: globalThis.fetch,
    loadController: async () => ({ RealtimeVoiceController: Named }) });
  await session().start('openai', '4');
  await session().start('openai');
  assert.equal(starts[0].voice_revision, 4, partner);
  assert.equal('voice_revision' in starts[1], false, `${partner}: a page that shows none sends none`);
  assert.equal(notices.at(-1), 'Speaking as Sage.', partner);
  n++;
}
// The direct call's ended line says a provider error ended it, and that what was said is kept.
{
  const ended = [];
  class Controller {
    constructor(o) { this.o = o; }
    state() { return 'active'; } sessionId() { return 'vs-1'; }
    async startSession() { this.o.onSessionInfo({ provider: 'openai', voice_session_id: 'vs-1' }); this.o.onStateChange('active');
      this.o.onProviderError({ reason: 'server_error', detail: 'x' }); this.o.onFinalize({ turns: [] }); }
  }
  const D = Direct.directVoice({ page: { conversation: { id: 'c-1' } }, direct: { person: { name: 'P' }, bootstrap_url: '/b', end_url: '/end', transcript_url: '/t' },
    ui: { say() {}, phase() {}, live() {}, elapsed() {}, notice() {}, propose() {}, ended: (t) => ended.push(t) }, headers: () => ({}),
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }), loadController: async () => ({ RealtimeVoiceController: Controller }) });
  await D.start('openai'); await flush(20);
  assert.equal(ended.length, 1);
  assert.match(ended[0], /^The voice provider reported a problem\. Voice ended\. What was said is in the conversation\.$/);
  n++;
}
console.log(`${n} voice-defect scenarios passed; no provider, network or microphone.`);
process.exit(0);
