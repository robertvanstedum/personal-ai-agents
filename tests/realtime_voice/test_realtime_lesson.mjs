// One lesson on several realtime models, and what is measured (specs/realtime-model-switching-2026-12-30.md): the real
// lesson, controller, adapters and measurement on a stand-in browser and clock. Every mint checks by itself that no other
// connection or microphone is open (js_helpers/realtime_browser.mjs). No provider, network or microphone.
import assert from 'node:assert/strict';
import { advance, AudioContextClass, flush, line, live, open, reset, sound, world } from '../js_helpers/realtime_browser.mjs';

const S = '../../core/realtime_voice/static/';
const { RealtimeVoiceController } = await import(`${S}realtime-voice-controller.js`);
const { RealtimeLesson } = await import(`${S}realtime-lesson.js`);
const { TurnTimings, sounding, conditions, median } = await import(`${S}realtime-measure.js`);

const A = { provider: 'openai', model: 'fake-rt-a', label: 'A' }, A2 = { provider: 'openai', model: 'fake-rt-b', label: 'A2' };
const X = { provider: 'xai', model: 'fake-voice-x', label: 'X' };
let n = 0;
const near = (value, want, by, why) => assert.ok(Math.abs(value - want) <= by, `${why}: ${value}, not about ${want}`);

function begin(options = {}) {
  reset();
  const seen = { phases: [], finished: [], fatals: [], errors: [], measured: [], warnings: [], stops: [], inputs: [] };
  const lesson = new RealtimeLesson({ Controller: RealtimeVoiceController, bootstrapUrl: './api/realtime-voice/bootstrap',
    measurementsUrl: './api/realtime-voice/measurements', persona: 'frau_berger', scene: 'bakery_order', measure: 'all',
    onPhase: (p) => seen.phases.push(p), onFinish: (r) => seen.finished.push(r), onFatalError: (e) => seen.fatals.push(e),
    onProviderError: (e) => seen.errors.push(e), onMeasured: (c) => seen.measured.push(c), onWarning: (s) => seen.warnings.push(s),
    onStop: (s) => seen.stops.push(s), onInputState: (p) => seen.inputs.push(p), ...options });
  return { lesson, seen, last: () => seen.phases[seen.phases.length - 1] };
}
async function connected(lesson, choice, start = () => lesson.start(choice)) {
  const started = start();
  await advance(200);
  line().connect();
  await advance(300);
  await started;
  await line().tutor('Guten Tag, was darf es sein?');         // the greeting
  await advance(1000);
}

// ── A → B → A, with two variants of one provider and a switch of provider: one lesson, no two calls at once ──
{
  const { lesson, seen, last } = begin();
  await connected(lesson, A);
  assert.equal(last().phase, 'live'); assert.equal(last().active, A);
  assert.deepEqual(world.minted[0], { provider: 'openai', persona: 'frau_berger', scene: 'bakery_order', model: 'fake-rt-a' });
  await line().learner('Ein Brot, bitte.');
  assert.equal(lesson.requestSwitch(A2), true);
  await advance(3000);
  assert.equal(world.minted.length, 1, 'a reply is still owed: no switch yet');
  assert.equal(last().phase, 'waiting'); assert.equal(last().active, A); assert.equal(last().next, A2);
  const reply = line().tutor('Gern. Noch etwas?', { drained: false });
  await advance(1200);
  assert.equal(world.minted.length, 1, 'the tutor is speaking: no switch');
  line().drain(await reply);
  await advance(300);
  assert.equal(world.minted.length, 1, 'nobody has been quiet long enough');
  const old = world.peers[0];
  await advance(300);
  assert.deepEqual(world.order, ['mint fake-rt-a', 'open', 'closed', 'mint fake-rt-b', 'open'], 'the old call closed before the new one was asked for');
  assert.equal(last().phase, 'switching'); assert.equal(last().active, null, 'not shown as active before it is connected');
  assert.equal(world.locks[world.locks.length - 1].held, true);
  old.message({ type: 'error', error: { code: 'late', message: 'late' } }); old.dc.on.open();      // the old call's late reports
  assert.equal(last().phase, 'switching'); assert.deepEqual(seen.errors, []);
  line().connect();
  await advance(100);
  assert.equal(last().phase, 'live'); assert.equal(last().active, A2);
  assert.equal(world.locks[world.locks.length - 1].held, true, 'the screen stays on for the new call');
  assert.deepEqual(world.minted[1].prior_turns, [{ speaker: 'assistant', text: 'Guten Tag, was darf es sein?' },
    { speaker: 'user', text: 'Ein Brot, bitte.' }, { speaker: 'assistant', text: 'Gern. Noch etwas?' }]);
  assert.match(line().sent()[0].item.content[0].text, /Do not greet/);
  assert.match(world.peers[0].dc.sent[0].item.content[0].text, /^Begin in character with one short, natural greeting/);
  assert.equal(seen.finished.length, 0, 'a switch is not the end of the lesson');
  await line().tutor('Noch etwas?');
  await advance(1000);
  // the same provider's other model again would be A; go to the other provider, then back to A
  lesson.requestSwitch(X);
  await advance(1000);
  world.sockets[0].connect();
  await advance(500);
  assert.equal(last().active, X);
  assert.match(world.sockets[0].url, /model=fake-voice-x$/);
  await line().tutor('Ja?'); await advance(500);
  await line().learner('Danke, das ist alles.');
  await line().tutor('Auf Wiedersehen!');
  world.next.slowClose = true;                                // closing the socket takes a while
  lesson.requestSwitch(A);
  await advance(2000);
  assert.equal(world.minted.length, 3, 'the socket is not closed: the next call waits');
  world.sockets[0].closed(); world.next.slowClose = false;
  await advance(300);
  line().connect(); await advance(200);
  assert.equal(last().active, A);
  lesson.end('user_ended');
  assert.equal(seen.finished.length, 1);
  const r = seen.finished[0];
  assert.deepEqual(r.turns.map((t) => t.text), ['Guten Tag, was darf es sein?', 'Ein Brot, bitte.', 'Gern. Noch etwas?', 'Noch etwas?', 'Ja?',
    'Danke, das ist alles.', 'Auf Wiedersehen!']);
  assert.deepEqual(r.segments.map((s) => [s.provider, s.requested_model, s.served_model, s.voice, s.end_reason, s.turns]), [
    ['openai', 'fake-rt-a', 'unknown', 'v1', 'model_switch', 1], ['openai', 'fake-rt-b', 'unknown', 'v1', 'model_switch', 0],
    ['xai', 'fake-voice-x', 'unknown', 'v1', 'model_switch', 1], ['openai', 'fake-rt-a', 'unknown', 'v1', 'user_ended', 0]]);
  assert.equal(r.partial, false); assert.equal(r.provider, 'openai');
  assert.equal(world.posted.length, 4); assert.equal(open(), 0); assert.equal(live(), 0);
  assert.ok(world.contexts.every((c) => c.state === 'closed'), 'an audio context stays open');
  assert.ok(!JSON.stringify(world.posted).includes('Brot'), 'no words are measured');
  n++;
}

// ── a switch while the learner is speaking waits; choosing the active model again cancels it ──
{
  const { lesson, last } = begin();
  await connected(lesson, X);
  line().say({ type: 'input_audio_buffer.speech_started' });
  lesson.requestSwitch(A);
  await advance(5000);
  assert.equal(world.minted.length, 1); assert.equal(last().phase, 'waiting');
  lesson.requestSwitch(X);
  assert.equal(last().phase, 'live');
  line().say({ type: 'input_audio_buffer.speech_stopped' });
  await advance(20000);
  assert.equal(world.minted.length, 1, 'cancelled');
  lesson.end('user_ended');
  n++;
}

// ── the new model does not start: the lesson and its turns are kept, the last working model is offered, and goes on ──
for (const how of ['refused', 'microphone', 'no answer']) {
  const { lesson, seen, last } = begin();
  await connected(lesson, A);
  await line().learner('Ein Brot.'); await line().tutor('Gern.');
  if (how === 'refused') world.next.refuse = { status: 429, error: 'rate limited' };
  const real = navigator.mediaDevices.getUserMedia;
  if (how === 'microphone') navigator.mediaDevices.getUserMedia = async () => { throw new Error('NotAllowedError'); };
  lesson.requestSwitch(X);
  await advance(how === 'no answer' ? 45000 : 1000);
  if (how === 'microphone') { world.sockets[0].connect(); await advance(500); }
  navigator.mediaDevices.getUserMedia = real;
  assert.equal(last().phase, 'stopped', how);
  assert.equal(last().usable, A, how); assert.equal(last().failure.choice, X, how);
  if (how === 'refused') assert.equal(last().failure.status, 429);
  assert.equal(seen.finished.length, 0, how); assert.equal(live(), 0, how);
  assert.deepEqual(seen.fatals, [], `${how}: said once, by the page's own line`);
  await advance(200);
  lesson.resume(A);
  await advance(300);
  line().connect(); await advance(200);
  assert.equal(last().active, A, how);
  lesson.end('user_ended');
  assert.deepEqual(seen.finished[0].turns.map((t) => t.text).slice(1), ['Ein Brot.', 'Gern.'], how);
  assert.deepEqual(seen.finished[0].segments.map((s) => s.requested_model), ['fake-rt-a', 'fake-rt-a'], how);
  assert.deepEqual(world.posted.filter((p) => p.type === 'segment').map((p) => p.connected), [true, false, true], `${how}: the failed start is counted`);
  n++;
}
// The old call never closes: no second call, and the learner is told. End still gives the one result.
{
  const { lesson, seen, last } = begin();
  await connected(lesson, X);
  await line().learner('Hallo.'); await line().tutor('Hallo!');
  world.next.slowClose = true;
  lesson.requestSwitch(A);
  await advance(12000);
  assert.equal(world.minted.length, 1);
  assert.equal(last().phase, 'stopped'); assert.equal(last().failure.reason, 'not_released');
  lesson.end('user_ended');
  assert.equal(seen.finished.length, 1); assert.equal(seen.finished[0].turns.length, 3);
  n++;
}
// End between two calls, and End while the next one connects.
for (const at of ['between', 'connecting']) {
  const { lesson, seen } = begin();
  await connected(lesson, X);
  await line().learner('Hallo.'); await line().tutor('Hallo!');
  if (at === 'between') world.next.slowClose = true;
  lesson.requestSwitch(A);
  await advance(1000);
  assert.equal(world.minted.length, at === 'between' ? 1 : 2);
  lesson.end('user_ended');
  for (const s of world.sockets) s.closed();
  await advance(10000);
  assert.equal(world.minted.length, at === 'between' ? 1 : 2, at);
  assert.equal(seen.finished.length, 1, at); assert.equal(seen.finished[0].turns.length, 3, at);
  assert.equal(seen.finished[0].partial, false, at);
  assert.equal(open(), 0, at); assert.equal(live(), 0, at);
  n++;
}
// The first start refused: as before, the error is the page's and nothing is finished.
{
  const { lesson, seen, last } = begin();
  world.next.refuse = { status: 400, error: 'this realtime model is not available' };
  await lesson.start(X);
  assert.equal(last().phase, 'idle'); assert.equal(seen.finished.length, 0); assert.equal(seen.fatals.length, 1);
  n++;
}

// ── the 20 and 30 minutes are the lesson's: a switch neither resets them nor warns twice ──
{
  const { lesson, seen } = begin();
  await connected(lesson, A);
  await advance(21 * 60000);
  assert.equal(seen.warnings.length, 1);
  lesson.requestSwitch(A2); await advance(1000); line().connect();
  await advance(8 * 60000);
  assert.equal(seen.finished.length, 0); assert.equal(seen.warnings.length, 1);
  await advance(70000);
  assert.equal(seen.stops.length, 1); near(seen.stops[0], 1800, 6, 'the limit');
  assert.equal(seen.finished[0].partial_reason, 'duration_limit');
  near(seen.finished[0].duration_seconds, 1800, 6, 'the lesson');
  n++;
}

// ── measured the same way on both transports: from the learner's last sound to the tutor's first, not to the first packet ──
for (const choice of [A, X]) {
  const { lesson } = begin();
  await connected(lesson, choice);
  for (const delay of [300, 900]) {                           // the first packet arrives at once, the sound later
    await line().learner('Ein Satz.');
    await line().tutor('Ja.', { delay });
    await advance(500);
  }
  await line().learner('Und?');                               // superseded: the learner goes on before an answer
  await advance(500);
  await line().learner('Und noch etwas.');
  await line().tutor('', { long: 0 });                         // a silent reply
  await advance(12000);
  await line().learner('Hallo?');                             // closes the silent one: no response
  lesson.end('user_ended');
  const m = world.posted[0], who = choice.label;
  assert.equal(m.method, 'level', who); assert.equal(m.provider, choice.provider); assert.equal(m.requested_model, choice.model);
  assert.equal(m.waits_ms.length, 2, `${who}: the greeting is not a wait`);
  near(m.waits_ms[0], 1500, 12, `${who}: 1200 ms of silence and 300 ms to the sound`);
  near(m.waits_ms[1], 2100, 12, `${who}: later sound, same first packet`);
  assert.deepEqual([m.turns.valid, m.turns.superseded, m.turns.no_response, m.turns.unfinished], [2, 1, 1, 1], who);
  assert.ok(m.startup.connected_ms >= 200 && m.startup.first_audio_ms > m.startup.connected_ms, who);
  assert.ok(m.startup.credential_ms !== null && m.startup.microphone_ms !== null, who);
  assert.deepEqual([m.device, m.browser], ['iphone', 'safari']);
  assert.equal(m.kind, 'lesson'); assert.equal(m.scene, 'bakery_order');
  // what is heard is untouched: every source still goes straight to the output, and no analyser leads anywhere
  for (const c of world.contexts) for (const s of c.sources || []) assert.equal(s.to[0], c.destination, who);
  n++;
}
// Barge-in, on OpenAI: from the learner's first sound to the tutor's last.
{
  const { lesson } = begin();
  await connected(lesson, A);
  await line().learner('Erzählen Sie.');
  const t0 = world.t;
  line().say({ type: 'response.created', response: { id: 'long' } });
  sound.tutor.push([t0 + 200, t0 + 3400]);
  await advance(3000);
  sound.learner.push([t0 + 3000, t0 + 4000]);
  await advance(300);
  line().say({ type: 'input_audio_buffer.speech_started' });
  await advance(1000);
  lesson.end('user_ended');
  const m = world.posted[0];
  assert.equal(m.flow.barge_ins, 1); assert.equal(m.barge_in_stop_ms.length, 1);
  near(m.barge_in_stop_ms[0], 400, 12, 'the tutor stopped 400 ms after the learner began');
  n++;
}
// Without audio analysis (no AudioContext, or a lesson on a host that measures comparisons only): the call is untouched, no
// wait is claimed, and start times and counts are still there.
for (const why of ['no AudioContext', 'throws', 'compare only', 'off']) {
  if (why === 'no AudioContext') delete globalThis.AudioContext;
  if (why === 'throws') globalThis.AudioContext = class { constructor() { throw new Error('refused'); } };
  const { lesson, seen, last } = begin(why === 'compare only' ? { measure: 'compare' } : why === 'off' ? { measure: 'off' } : {});
  await connected(lesson, A);
  assert.equal(last().phase, 'live', why);
  await line().learner('Ein Brot.'); await line().tutor('Gern.');
  lesson.requestSwitch(A2); await advance(1000); line().connect(); await advance(200);
  lesson.end('user_ended');
  assert.equal(seen.finished[0].turns.length, 3, why); assert.deepEqual(seen.fatals, [], why);
  assert.equal(world.contexts.length, 0, `${why}: no audio context was made`);
  if (why === 'off') { assert.equal(world.posted.length, 0); assert.equal(seen.measured.length, 0); } else {
    const m = world.posted[0];
    assert.equal(m.method, 'events', why); assert.deepEqual(m.waits_ms, [], why); assert.equal(m.turns.unmeasured, 1, why);
    assert.equal(m.startup.first_audio_ms, null, why); assert.ok(m.startup.connected_ms > 0, why);
    assert.equal(m.switch_ms, null, why); assert.ok(world.posted[1].switch_ms > 0, why);
  }
  globalThis.AudioContext = AudioContextClass;
  n++;
}

// ── a comparison: the exercise begins afresh on each model, everything is measured, and no words leave the lesson ──
{
  const { lesson, seen } = begin({ measure: 'compare', comparison: true });
  await connected(lesson, A);
  await line().learner('Ein Brot.'); await line().tutor('Gern.');
  lesson.requestSwitch(X); await advance(1000); line().connect(); await advance(500);
  assert.equal(world.minted[1].prior_turns, undefined);
  assert.match(line().sent().find((f) => f.type === 'conversation.item.create').item.content[0].text, /^Begin in character/);
  await line().tutor('Guten Tag!'); await advance(500);
  await line().learner('Ein Brot.'); await line().tutor('Gern.');
  lesson.end('user_ended');
  assert.equal(seen.finished[0].comparison, true); assert.deepEqual(seen.finished[0].turns, []);
  assert.deepEqual(world.posted.map((p) => [p.kind, p.method, p.turns.valid]), [['comparison', 'level', 1], ['comparison', 'level', 1]]);
  const calls = seen.measured[seen.measured.length - 1];
  assert.deepEqual(calls.map((c) => [c.label, c.measured, c.missed]), [['A', 1, 0], ['X', 1, 0]]);
  near(calls[0].wait_ms, 1500, 12, 'shown');
  assert.equal(lesson.rate(calls[1].id, { naturalness: 4, delay: null }), true);
  assert.equal(lesson.rate(calls[1].id, { naturalness: null, delay: null }), false);
  const { segment_id, lesson_id, ...rating } = world.posted[2];
  assert.deepEqual(rating, { type: 'rating', kind: 'comparison', provider: 'xai', requested_model: 'fake-voice-x', naturalness: 4, delay: null });
  assert.equal(segment_id, world.posted[1].segment_id); assert.equal(lesson_id, world.posted[1].lesson_id);
  n++;
}

// ── the counting, on its own ──
{
  const t = () => new TurnTimings({ levels: true });
  const turn = (m, stop = 2200) => { m.event('speech_started', {}, 200); m.learner(0, 1000); m.event('speech_stopped', {}, stop); };
  let m = t(); m.event('speech_started', {}, 200); m.event('speech_stopped', {}, 2200); m.tutor(2500, 2600);
  assert.equal(m.turns.no_level, 1, 'a microphone too quiet to read'); assert.deepEqual(m.waits, []);
  m = t(); turn(m, 1300); m.tutor(2500, 2600);
  assert.equal(m.turns.noisy, 1, 'noise up to the provider\'s stop is not an end of speech');
  m = t(); m.tutor(0, 2190); turn(m); m.tutor(100, 2300);
  assert.equal(m.turns.overlap, 1, 'the tutor was still sounding');
  m = t(); turn(m); m.gap(); m.tutor(2500, 2600);
  assert.equal(m.turns.gap, 1, 'the page was held up');
  m = t(); turn(m); m.finish(3000); assert.equal(m.turns.unfinished, 1);
  m = t(); turn(m); m.finish(13000); assert.equal(m.turns.no_response, 1);
  m = t(); m.event('response_started', {}, 0); m.tutor(100, 200); m.tutor(1900, 2000); assert.equal(m.flow.stalls, 1);
  m.event('response_started', {}, 5000); m.tutor(5200, 5300); assert.equal(m.flow.stalls, 1, 'between two replies is no stall');
  m = t(); m.event('response_started', {}, 0); m.event('response_done', { status: 'incomplete' }, 900); assert.equal(m.flow.cut_offs, 1);
  m.event('speech_started', {}, 1000); m.event('response_done', { status: 'cancelled' }, 1100); assert.equal(m.flow.cut_offs, 1, 'the learner stopped it');
  assert.equal(sounding(new Float32Array(2048), 48000, 100, 0.005), null);
  const buffer = new Float32Array(2048); for (let i = 1024; i < 1152; i++) buffer[i] = 0.1;
  const [first, last] = sounding(buffer, 48000, 1000, 0.005);
  near(first, 1000 - (1023 / 48), 0.1, 'first'); near(last, 1000 - (896 / 48), 0.1, 'last');
  assert.equal(median([]), null); assert.equal(median([3, 1, 2]), 2); assert.equal(median([4, 1, 2, 3]), 2.5);
  assert.deepEqual(conditions('Mozilla/5.0 (Macintosh) Chrome/143 Safari/537'), { device: 'mac', browser: 'chrome' });
  n++;
}
console.log(`${n} realtime-lesson scenarios passed; no provider, network or microphone.`);
process.exit(0);
