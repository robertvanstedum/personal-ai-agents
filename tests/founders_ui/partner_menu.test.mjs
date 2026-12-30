// The shared ⋯ menu (#661): one partner-menu.js for MC and CoS, run here on stand-in elements (no DOM, network or mic).
// Same controls and words for both twins; the default Model follows Voice, a chosen one is saved for one conversation; an unavailable voice is shown off with its reason; the page
// sends only the option, the revision and the conversation; a stale page reloads; a live call holds the choice.
import assert from 'node:assert/strict';
import { initPartnerMenu } from '../../core/founders_ui/static/partner-menu.js';

function el(extra = {}) {
  const listeners = {};
  return { hidden: true, textContent: '', disabled: false, title: '', dataset: {}, ...extra,
    addEventListener(kind, fn) { (listeners[kind] ??= []).push(fn); },
    fire(kind) { return Promise.all((listeners[kind] || []).map((fn) => fn({}))); } };
}

const doc = { createElement: () => el({ hidden: false }) };

function rig(answers, extra = {}) {
  const options = [el({ value: 'openai', textContent: 'OpenAI' }), el({ value: 'xai', textContent: 'Grok' })];
  const select = el({ options, value: 'openai' });
  const model = el({ children: [], replaceChildren(...nodes) { this.children = nodes; } });
  const parts = { '[data-partner-voice-row]': el(), '[data-partner-voice]': select, '[data-partner-model-row]': el(),
    '[data-partner-model]': model, '[data-partner-model-detail]': el(), '[data-partner-last]': el(), '[data-partner-note]': el(), '[data-partner-voice-lock]': el() };
  const root = { ownerDocument: doc, querySelector: (s) => parts[s] || null };
  const calls = [], voices = [];
  const request = async (method, url, body) => { calls.push({ method, url, body }); return typeof answers[0] === 'function' ? answers.shift()() : answers.shift(); };
  const menu = initPartnerMenu({ root, settingsUrl: '/x/partner-settings', request, conversationId: () => 'c-1',
    onVoice: (v) => voices.push(v), key: () => 'pm-key-0001', ...extra });
  return { menu, select, parts, calls, voices, options, model };
}

const view = (partner, voice, extra = {}) => ({
  partner, revision: voice === 'xai' ? 1 : 0, routes: true,
  voice: { selected: voice, options: [{ provider: 'openai', label: 'OpenAI', available: true, reason: null },
                                      { provider: 'xai', label: 'Grok', available: true, reason: null }] },
  model: voice === 'xai' ? { text: 'Grok 4.7 · API' } : { text: 'GPT-6 Astra · Plan' },
  last_answer: '', ...extra });

const ok = (body) => ({ ok: true, status: 200, body });

const seen = {};
for (const partner of ['mc', 'cos']) {
  const r = rig([ok(view(partner, 'openai')), ok(view(partner, 'xai'))]);
  await r.menu.load();
  assert.equal(r.calls[0].url, '/x/partner-settings?conversation=c-1');
  assert.equal(r.parts['[data-partner-voice-row]'].hidden, false);
  assert.equal(r.model.children[0].textContent, 'GPT-6 Astra · Plan');
  assert.equal(r.parts['[data-partner-last]'].hidden, true);
  r.select.value = 'xai';
  await r.select.fire('change');
  assert.deepEqual(r.calls[1], { method: 'POST', url: '/x/partner-settings',
    body: { voice: 'xai', revision: 0, conversation: 'c-1', idempotency_key: 'pm-key-0001' } });   // nothing else is sent
  assert.equal(r.model.children[0].textContent, 'Grok 4.7 · API');                  // Model follows Voice
  assert.equal(r.parts['[data-partner-note]'].textContent, 'Applies from your next message and your next call.');
  assert.deepEqual(r.voices, ['openai', 'xai']);
  seen[partner] = [r.options.map((o) => o.textContent), r.model.children[0].textContent];
}
assert.deepEqual(seen.mc, seen.cos);                                                            // the twins say the same

{ // an unavailable voice is off, with its reason; the Last-answer line shows in plain words
  const r = rig([ok(view('cos', 'openai', { last_answer: 'Last answer: Claude Opus 5.5 (API) (fallback)',
    voice: { selected: 'openai', options: [{ provider: 'openai', label: 'OpenAI', available: true },
      { provider: 'xai', label: 'Grok', available: false, reason: 'Grok model not set up for CoS here' }] } }))]);
  await r.menu.load();
  assert.equal(r.options[1].disabled, true);
  assert.equal(r.options[1].textContent, 'Grok · not available here');
  assert.equal(r.options[1].title, 'Grok model not set up for CoS here');
  assert.equal(r.parts['[data-partner-last]'].textContent, 'Last answer: Claude Opus 5.5 (API) (fallback)');
  assert.equal(r.parts['[data-partner-last]'].hidden, false);
  assert.ok(!/plan-|api-|gateway/.test(r.options.map((o) => o.textContent).join(' ')));      // no route ids
}

{ // a stale page: the server's words, the old choice back, then a fresh read
  const r = rig([ok(view('mc', 'openai')),
    { ok: false, status: 409, body: { error: 'settings_changed', message: 'The voice changed on another device. Reload to see it.' } },
    ok(view('mc', 'xai'))]);
  await r.menu.load();
  r.select.value = 'xai';
  await r.select.fire('change');
  assert.equal(r.calls[2].method, 'GET');
  assert.equal(r.select.value, 'xai');                                                         // the other device's choice
}

{ // a live call keeps its provider: a reload never re-enables the choice
  const r = rig([ok(view('cos', 'openai')), ok(view('cos', 'openai'))]);
  await r.menu.load();
  r.select.dataset.callLive = 'true';
  r.select.disabled = true;
  await r.menu.load();
  assert.equal(r.select.disabled, true);
}

{ // unreadable: a plain line, nothing invented
  const r = rig([{ ok: false, status: 503, body: {} }]);
  await r.menu.load();
  assert.equal(r.parts['[data-partner-note]'].textContent, 'Voice and model settings could not be read.');
  assert.equal(r.parts['[data-partner-voice-row]'].hidden, true);
}

{ // a live call says why the Voice is locked (staging, 26 Nov: greyed out with no reason); it clears when the call ends
  const r = rig([ok(view('mc', 'openai')), ok(view('mc', 'openai')), ok(view('mc', 'openai'))]);
  const lock = r.parts['[data-partner-voice-lock]'];
  await r.menu.load();
  assert.equal(lock.hidden, true);
  r.select.dataset.callLive = 'true';
  await r.menu.load();
  assert.equal(r.select.disabled, true);
  assert.equal(lock.hidden, false);
  delete r.select.dataset.callLive;
  r.menu.paintLock();
  assert.equal(lock.hidden, true);
  r.menu.setBusy(false);
  assert.equal(r.select.disabled, false);
}

const row = (id, text, more = {}) => ({ id, text, available: true, reason: null, selected: false, is_default: false,
  detail: `Billing: ${text}`, ...more });
const models = (partner, chosen, revision, more = {}) => view(partner, 'openai', {
  model: { text: chosen === 'grok' ? 'Grok 4.7 · API' : 'GPT-6 Sol · Plan' }, model_revision: revision,
  model_options: [row(null, 'Default: GPT-6 Sol · Plan', { selected: !chosen, is_default: true }), row('sol', 'GPT-6 Sol · Plan'),
    row('grok', 'Grok 4.7 · API', { selected: chosen === 'grok' }), row('opus', 'Claude Opus 5 · Plan', { available: false, reason: 'Sign-in expired' })],
  ...more });

for (const partner of ['mc', 'cos']) { // a model is chosen for this conversation, then the default again; the voice is not sent
  const r = rig([ok(models(partner, null, 0)), ok(models(partner, 'grok', 1)), ok(models(partner, null, 2))]);
  await r.menu.load();
  assert.deepEqual(r.model.children.map((o) => [o.value, o.disabled]), [['', false], ['sol', false], ['grok', false], ['opus', true]]);
  assert.equal(r.model.children[3].textContent, 'Claude Opus 5 · Plan · not available: Sign-in expired');
  assert.equal(r.model.value, '');
  assert.equal(r.model.disabled, false);
  r.model.value = 'grok';
  await r.model.fire('change');
  assert.deepEqual(r.calls[1].body, { model: 'grok', model_revision: 0, conversation: 'c-1', idempotency_key: 'pm-key-0001' });
  assert.equal(r.model.value, 'grok');
  assert.equal(r.parts['[data-partner-model-detail]'].textContent, 'Billing: Grok 4.7 · API');
  assert.equal(r.parts['[data-partner-note]'].textContent, 'Applies to this conversation from your next message.');
  assert.equal(r.select.value, 'openai');
  assert.equal(r.select.disabled, false);
  r.model.value = '';
  await r.model.fire('change');
  assert.equal(r.calls[2].body.model, null);
  assert.equal(r.calls[2].body.model_revision, 1);
  assert.equal(r.model.value, '');
}

{ // changed on another device: the server's words, then its choice
  const r = rig([ok(models('cos', null, 0)), { ok: false, status: 409, body: { error: 'model_changed', message: 'The model changed.' } },
    ok(models('cos', 'grok', 1))]);
  await r.menu.load();
  r.model.value = 'sol';
  await r.model.fire('change');
  assert.equal(r.calls[2].method, 'GET');
  assert.equal(r.model.value, 'grok');
  assert.equal(r.parts['[data-partner-note]'].textContent, 'The model changed.');
}

{ // a failed save shows the model still in use, and both choices work again
  const r = rig([ok(models('mc', 'grok', 1)), { ok: false, status: 503, body: {} }]);
  await r.menu.load();
  r.model.value = 'sol';
  await r.model.fire('change');
  assert.equal(r.model.value, 'grok');
  assert.equal(r.model.disabled || r.select.disabled, false);
  assert.equal(r.parts['[data-partner-note]'].textContent, 'The model could not be changed. Nothing changed.');
}

{ // a read that began during the save cannot leave the older choice on screen
  let save;
  const r = rig([ok(models('mc', null, 0)), () => new Promise((done) => { save = done; }), ok(models('mc', null, 0)), ok(models('mc', 'grok', 1))]);
  await r.menu.load();
  r.model.value = 'grok';
  const change = r.model.fire('change');
  await r.menu.load();
  assert.equal(r.model.disabled && r.select.disabled, true);                                   // held until the save answers
  save(ok(models('mc', 'grok', 1)));
  await change;
  assert.equal(r.model.value, 'grok');
  assert.equal(r.model.disabled || r.select.disabled, false);
}

{ // Private: fixed, with one line; back on the record the choice returns. What served the last answer stays shown.
  let lock = '';
  const r = rig([ok(models('mc', 'grok', 1, { last_served: 'Last answer: GPT-6 Sol · Plan' }))], { modelLock: () => lock });
  await r.menu.load();
  assert.equal(r.parts['[data-partner-last]'].textContent, 'Last answer: GPT-6 Sol · Plan');
  lock = 'Private conversations use their fixed model.';
  r.menu.paintModel();
  assert.equal(r.model.disabled, true);
  assert.equal(r.parts['[data-partner-model-detail]'].textContent, lock);
  lock = '';
  r.menu.paintModel();
  assert.equal(r.model.disabled, false);
  assert.equal(r.model.value, 'grok');
}

console.log('14 partner-menu checks passed for MC and CoS');
