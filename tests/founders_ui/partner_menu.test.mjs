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
    '[data-partner-model]': model, '[data-partner-model-detail]': el(), '[data-partner-last]': el(), '[data-partner-note]': el(), '[data-partner-voice-lock]': el(),
    '[data-partner-names-row]': el(), '[data-partner-names-detail]': el(), '[data-partner-call]': el(),
    '[data-partner-voice-name]': el({ replaceChildren(...nodes) { this.children = nodes; } }),
    '[data-partner-delivery]': el({ replaceChildren(...nodes) { this.children = nodes; } }),
    '[data-partner-default-row]': el(), '[data-partner-default-set]': el(), '[data-partner-default-clear]': el(), '[data-partner-default-detail]': el() };
  const root = { ownerDocument: doc, querySelector: (s) => (extra.without && s.includes(extra.without) ? null : parts[s] || null) };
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

// The voice name and the delivery for calls (specs/partner-voices-2026-12-30.md).
const sound = (partner, name, delivery, revision, more = {}) => view(partner, 'openai', { voice_choice: { provider: 'openai', revision,
  names: [{ id: null, text: 'Card default: Marin', available: true, reason: null, selected: !name, detail: '' },
    { id: 'sage', text: 'Sage', available: true, reason: null, selected: name === 'sage', detail: 'Male or female is not recorded for this voice.' },
    { id: 'ballad', text: 'Ballad · masculine', available: false, reason: "Chief of Staff's own voice", selected: false, detail: '' }],
  deliveries: [{ id: null, text: 'As the voice card says', selected: !delivery }, { id: 'slower', text: 'Slower', selected: delivery === 'slower' }],
  note: '' }, last_call: { text: '', at: null }, ...more });

for (const partner of ['mc', 'cos']) { // each is saved alone, with the revision seen, and the voice code finds that revision
  const r = rig([ok(sound(partner, null, null, 0)), ok(sound(partner, 'sage', null, 1)), ok(sound(partner, 'sage', 'slower', 2)),
    ok(sound(partner, null, 'slower', 3, { last_call: { text: 'Last call: OpenAI, m, voice Sage · API', at: '2026-12-30T12:00:00Z' } }))]);
  const name = r.parts['[data-partner-voice-name]'], delivery = r.parts['[data-partner-delivery]'];
  await r.menu.load();
  assert.equal(r.parts['[data-partner-names-row]'].hidden, false);
  assert.deepEqual(name.children.map((o) => [o.value, o.disabled]), [['', false], ['sage', false], ['ballad', true]]);
  assert.equal(name.children[2].textContent, "Ballad · masculine · not available: Chief of Staff's own voice");
  assert.equal(r.select.dataset.voiceRevision, '0');
  assert.equal(r.parts['[data-partner-call]'].hidden, true);
  name.value = 'sage';
  await name.fire('change');
  assert.deepEqual(r.calls[1].body, { voice_name: 'sage', provider: 'openai', voice_revision: 0, conversation: 'c-1', idempotency_key: 'pm-key-0001' });
  assert.equal(r.parts['[data-partner-note]'].textContent, 'Applies from your next call.');
  assert.equal(r.parts['[data-partner-names-detail]'].textContent, 'Male or female is not recorded for this voice.');
  delivery.value = 'slower';
  await delivery.fire('change');
  assert.deepEqual(r.calls[2].body, { delivery: 'slower', voice_revision: 1, conversation: 'c-1', idempotency_key: 'pm-key-0001' });
  assert.equal(r.select.dataset.voiceRevision, '2');
  name.value = '';
  await name.fire('change');
  assert.equal(r.calls[3].body.voice_name, null);
  assert.match(r.parts['[data-partner-call]'].textContent, /^Last call: OpenAI, m, voice Sage · API, /);
  assert.equal(r.select.value, 'openai');
}

{ // a refusal or a change elsewhere: the server's words, then the saved choice; a live call holds both; an older page has neither
  const r = rig([ok(sound('mc', null, null, 0)), { ok: false, status: 409, body: { error: 'voice_choice_changed', message: 'Changed elsewhere.' } },
    ok(sound('mc', 'sage', null, 1)), { ok: false, status: 503, body: {} }, ok(sound('mc', 'sage', null, 1))]);
  const name = r.parts['[data-partner-voice-name]'], delivery = r.parts['[data-partner-delivery]'];
  await r.menu.load();
  delivery.value = 'slower';
  await delivery.fire('change');
  assert.equal(r.calls[2].method, 'GET');
  assert.equal(name.value, 'sage');
  assert.equal(delivery.value, '');
  name.value = '';
  await name.fire('change');
  assert.equal(name.value, 'sage');                                    // not saved: back to what the server last gave
  assert.equal(r.parts['[data-partner-note]'].textContent, 'The voice name and delivery could not be changed. Nothing changed.');
  r.select.dataset.callLive = 'true';
  r.menu.paintLock();
  assert.deepEqual([name.disabled, delivery.disabled], [true, true]);
  delete r.select.dataset.callLive;
  r.menu.setBusy(false);
  assert.deepEqual([name.disabled, delivery.disabled], [false, false]);
  const old = rig([ok(sound('cos', null, null, 0))], { without: 'name' });
  await old.menu.load();
  assert.equal(old.select.disabled, false);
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

const withDefault = (partner, chosen, own, more = {}) => {
  const v = models(partner, chosen, 1, more);
  v.model_options.forEach((o) => { o.as_default = `As default: ${o.text}.`; });
  v.partner_default = { id: null, revision: 0, in_use: false, note: '', partner_label: partner === 'mc' ? 'MC' : 'CoS',
    standard: 'Standard default: GPT-6 Sol · Plan.', ...own };
  return v;
};
const shownDefault = (r) => ['row', 'set', 'clear'].map((n) => !r.parts[`[data-partner-default-${n}]`].hidden);

for (const partner of ['mc', 'cos']) { // the shown model becomes this partner's default, then the standard default again
  const own = { id: 'grok', revision: 1, in_use: true };
  const r = rig([ok(withDefault(partner, 'grok')), ok(withDefault(partner, 'grok', own)), ok(withDefault(partner, 'grok', { revision: 2 }))]);
  const set = r.parts['[data-partner-default-set]'], clear = r.parts['[data-partner-default-clear]'];
  const text = r.parts['[data-partner-default-detail]'], note = r.parts['[data-partner-note]'];
  await r.menu.load();
  assert.deepEqual(shownDefault(r), [true, true, false]);
  assert.equal(set.textContent, partner === 'mc' ? 'Use for all MC chats' : 'Use for all CoS chats');
  assert.equal(text.textContent, 'As default: Grok 4.7 · API.');                                // the billing, before the click
  await set.fire('click');
  assert.deepEqual(r.calls[1].body, { default_model: 'grok', default_model_revision: 0, conversation: 'c-1', idempotency_key: 'pm-key-0001' });
  assert.deepEqual(shownDefault(r), [true, false, true]);
  assert.equal(text.textContent, 'Standard default: GPT-6 Sol · Plan.');
  assert.equal(note.textContent, 'Applies to every chat without its own model, from your next message.');
  await clear.fire('click');
  assert.deepEqual(r.calls[2].body, { default_model: null, default_model_revision: 1, conversation: 'c-1', idempotency_key: 'pm-key-0001' });
  assert.equal(note.textContent, 'Back to the standard default, from your next message.');
  assert.equal(set.disabled || clear.disabled || r.model.disabled || r.select.disabled, false);
}

{ // nothing to apply on the Default row or on a withdrawn model; an ignored default says so and can be cleared
  const r = rig([ok(withDefault('mc', null)), ok(withDefault('mc', null, { id: 'opus', revision: 1, note: 'Your default cannot be used.' })),
    ok(withDefault('mc', null, {}, { model_options: [row('opus', 'Claude Opus 5 · Plan', { available: false, selected: true })] }))]);
  await r.menu.load();
  assert.deepEqual(shownDefault(r), [false, false, false]);
  await r.menu.load();
  assert.deepEqual(shownDefault(r), [true, false, true]);
  assert.equal(r.parts['[data-partner-default-detail]'].textContent, 'Your default cannot be used. Standard default: GPT-6 Sol · Plan.');
  await r.menu.load();
  assert.deepEqual(shownDefault(r), [false, false, false]);
}

{ // changed on another device: the server's words, then a fresh read. Private offers no default.
  let lock = '';
  const r = rig([ok(withDefault('mc', 'grok')), { ok: false, status: 409, body: { error: 'default_model_changed', message: 'The default changed.' } },
    ok(withDefault('mc', 'grok', { id: 'sol', revision: 1, in_use: true }))], { modelLock: () => lock });
  await r.menu.load();
  await r.parts['[data-partner-default-set]'].fire('click');
  assert.equal(r.calls[2].method, 'GET');
  assert.equal(r.parts['[data-partner-note]'].textContent, 'The default changed.');
  assert.deepEqual(shownDefault(r), [true, true, true]);
  lock = 'Private conversations use their fixed model.';
  r.menu.paintModel();
  assert.deepEqual(shownDefault(r), [false, false, false]);
  assert.equal(r.parts['[data-partner-default-detail]'].hidden, true);
}

{ // a page from the release before the default buttons still gets its Voice and Model
  const r = rig([ok(withDefault('cos', 'grok'))], { without: 'partner-default' });
  await r.menu.load();
  assert.equal(r.model.value, 'grok');
  assert.equal(r.select.disabled, false);
}

console.log('19 partner-menu checks passed for MC and CoS');
