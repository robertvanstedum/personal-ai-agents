// The shared ⋯ menu's Voice, Voice name, Delivery, Model, Last-answer line (#661), for Master Craftsman and Chief of Staff
// alike: one code path, so the twins cannot drift. The server owns the choice (partner-settings): the owner's Voice per partner, the same on
// every device and in every new conversation; and the Model of the conversation shown (specs/model-selector-2026-12-30.md),
// whose first option is the default; and the default Model for all of this partner's conversations without their own.
// How this partner's calls sound, the named voice of the provider shown and the delivery, are his too
// (specs/partner-voices-2026-12-30.md). All are saved apart: none changes another. The page sends only an option's id and
// the revision it saw.
// A Voice applies from the next message and the next call; a Model from this conversation's
// next message. A named voice and a delivery apply from the next call only. An active call never
// changes provider, name or delivery (setBusy holds them meanwhile). data-voice-revision on the Voice select is the revision
// of name and delivery this page shows; the page's voice code sends it at a call's start, so a stale page is refused.
//
// request(method, url, body?) -> {ok, status, body}: the page's own fetch with its own write headers (MC's api.js, CoS's
// cosWriteHeaders). modelLock() -> a sentence while this page's model is fixed (MC's Private), else ''; call paintModel()
// when that changes. onVoice(provider): called with the selected voice after every read and every change.

const UNREADABLE = 'Voice and model settings could not be read.';
const NOT_CHANGED = 'The voice could not be changed. Nothing changed.';
const APPLIES = 'Applies from your next message and your next call.';
const MODEL_NOT_CHANGED = 'The model could not be changed. Nothing changed.';
const MODEL_APPLIES = 'Applies to this conversation from your next message.';
const NAME_NOT_CHANGED = 'The voice name and delivery could not be changed. Nothing changed.';
const NAME_APPLIES = 'Applies from your next call.';
const DEFAULT_NOT_CHANGED = 'The default could not be changed. Nothing changed.';
const DEFAULT_APPLIES = 'Applies to every chat without its own model, from your next message.';
const DEFAULT_CLEARED = 'Back to the standard default, from your next message.';

export function newKey() {
  const bytes = new Uint8Array(12);
  (globalThis.crypto || { getRandomValues: (a) => a.map(() => Math.floor(Math.random() * 256)) }).getRandomValues(bytes);
  return 'pm' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

export function initPartnerMenu({ root, settingsUrl, request, conversationId = () => null, onVoice = () => {},
  modelLock = () => '', key = newKey }) {
  if (!root) return null;
  const row = root.querySelector('[data-partner-voice-row]');
  const select = root.querySelector('[data-partner-voice]');
  const modelRow = root.querySelector('[data-partner-model-row]');
  const model = root.querySelector('[data-partner-model]');
  const detail = root.querySelector('[data-partner-model-detail]');
  // Optional: this file and Chief of Staff's page ship in different containers, so a page may still lack these for a while.
  const none = { addEventListener() {} };
  const defaultRow = root.querySelector('[data-partner-default-row]') || { ...none };
  const defaultSet = root.querySelector('[data-partner-default-set]') || { ...none };
  const defaultClear = root.querySelector('[data-partner-default-clear]') || { ...none };
  const defaultDetail = root.querySelector('[data-partner-default-detail]') || { ...none };
  const namesRow = root.querySelector('[data-partner-names-row]') || { ...none };
  const voiceName = root.querySelector('[data-partner-voice-name]') || { ...none };
  const delivery = root.querySelector('[data-partner-delivery]') || { ...none };
  const namesDetail = root.querySelector('[data-partner-names-detail]') || { ...none };
  const lastCall = root.querySelector('[data-partner-call]') || { ...none };
  const last = root.querySelector('[data-partner-last]');
  const note = root.querySelector('[data-partner-note]');
  const lock = root.querySelector('[data-partner-voice-lock]');   // the reason a live call holds the Voice (staging, 26 Nov)
  if (!row || !select || !modelRow || !model || !detail || !last || !note) return null;
  let revision = 0, selected = null, generation = 0, busy = false, shown = null, saving = false;
  const say = (el, text) => { el.textContent = text || ''; el.hidden = !text; };
  const names = new Map(Array.from(select.options, (o) => [o.value, o.textContent]));
  // The page's voice code locks the select for a live call (data-call-live); the menu says why, whoever set it.
  const paintLock = () => {
    if (lock) lock.hidden = select.dataset.callLive !== 'true';
    voiceName.disabled = delivery.disabled = select.disabled || voiceHeld();
  };
  if (typeof MutationObserver === 'function') {
    try { new MutationObserver(paintLock).observe(select, { attributes: true, attributeFilter: ['disabled', 'data-call-live'] }); } catch (e) { /* stand-in element */ }
  }

  function modelOption(value, text, disabled = false) {
    const option = (root.ownerDocument || document).createElement('option');
    option.value = value; option.textContent = text; option.disabled = disabled;
    return option;
  }

  // One button makes the model shown here the default, one goes back. What either would mean, billing included, is on screen
  // before a click. ``now`` null: nothing can be chosen here (Private, a read-only chat), so nothing is offered.
  function paintDefault(now) {
    const own = now && shown.partner_default;
    const canSet = Boolean(own && now.id && now.available && !(own.in_use && own.id === now.id));
    const canClear = Boolean(own && own.id);
    defaultRow.hidden = !canSet && !canClear;
    defaultSet.hidden = !canSet;
    defaultClear.hidden = !canClear;
    defaultSet.disabled = defaultClear.disabled = saving;
    if (own) defaultSet.textContent = `Use for all ${own.partner_label} chats`;
    say(defaultDetail, own ? [own.note, canSet && now.as_default, canClear && own.standard].filter(Boolean).join(' ') : '');
  }

  // The selected option is always the server's answer for the next message, never what was last clicked.
  function paintModel() {
    if (!shown) return;
    const lockedWhy = modelLock();
    const rows = shown.model_options || [];
    modelRow.hidden = !shown.model && !rows.length;
    if (lockedWhy || !rows.length) {
      const text = lockedWhy ? 'Fixed' : (shown.model ? shown.model.text : '');
      model.replaceChildren(modelOption('', text));
      model.value = '';
      model.title = text;
      model.disabled = true;
      say(detail, lockedWhy);
      paintDefault(null);
      return;
    }
    model.replaceChildren(...rows.map((o) => modelOption(o.id || '', o.available ? o.text : `${o.text} · not available: ${o.reason}`, !o.available)));
    const now = rows.find((o) => o.selected) || rows[0];
    model.value = now.id || '';
    model.title = shown.model ? shown.model.text : now.text;
    model.disabled = saving;
    say(detail, now.detail);
    paintDefault(now);
  }

  // The names of the provider this partner's calls run on, with the reason beside one that cannot be chosen.
  function paintNames() {
    const choice = shown && shown.voice_choice;
    namesRow.hidden = !choice;
    if (!choice || !voiceName.replaceChildren || !delivery.replaceChildren) return;
    const fill = (el, rows) => {
      el.replaceChildren(...rows.map((o) => modelOption(o.id || '', o.reason ? `${o.text} · not available: ${o.reason}` : o.text, o.available === false)));
      const now = rows.find((o) => o.selected) || rows[0];
      el.value = now.id || '';
      el.title = now.text;
      return now;
    };
    const named = fill(voiceName, choice.names);
    fill(delivery, choice.deliveries);
    say(namesDetail, [choice.note, named.detail].filter(Boolean).join(' '));
  }

  function voiceHeld() { return busy || saving || !selected || select.dataset.callLive === 'true'; }   // a live call's provider never changes

  function show(view) {
    shown = view;
    revision = view.revision;
    selected = view.voice && view.voice.selected;
    const offered = (view.voice && view.voice.options) || [];
    for (const option of Array.from(select.options)) {
      const o = offered.find((x) => x.provider === option.value);
      const name = (o && o.label) || names.get(option.value);
      option.disabled = !o || !o.available;
      option.textContent = option.disabled ? `${name} · not available here` : name;
      option.title = (o && o.reason) || '';
    }
    if (selected) select.value = selected;
    if (view.voice_choice) select.dataset.voiceRevision = String(view.voice_choice.revision);
    else delete select.dataset.voiceRevision;
    row.hidden = false;
    select.disabled = voiceHeld();
    paintNames();
    paintLock();
    paintModel();
    say(last, view.last_answer || view.last_served);
    const call = view.last_call, at = call && call.at ? new Date(call.at) : null;
    say(lastCall, call && call.text ? call.text + (at && !Number.isNaN(at.getTime()) ? `, ${at.toLocaleString()}` : '') : '');
    onVoice(selected);
  }

  function url() {
    const cid = conversationId();
    return settingsUrl + (cid ? `?conversation=${encodeURIComponent(cid)}` : '');
  }

  async function load() {
    const mine = ++generation;
    let r = null;
    try { r = await request('GET', url()); } catch (e) { r = null; }
    if (mine !== generation) return;                    // a later read or change answers for this moment
    if (r && r.ok && r.body) { show(r.body); } else say(note, UNREADABLE);
  }

  select.addEventListener('change', async () => {
    const wanted = select.value, mine = ++generation;
    select.disabled = voiceName.disabled = delivery.disabled = model.disabled = defaultSet.disabled = defaultClear.disabled = true;            // one change at a time, so no answer describes half of two
    say(note, '');
    let r = null;
    try {
      r = await request('POST', settingsUrl, { voice: wanted, revision, conversation: conversationId() || null, idempotency_key: key() });
    } catch (e) { r = null; }
    if (mine !== generation) return;
    if (r && r.ok && r.body) { show(r.body); say(note, APPLIES); return; }
    if (selected) select.value = selected;
    select.disabled = voiceHeld();
    paintLock();
    paintModel();
    say(note, (r && r.body && r.body.message) || NOT_CHANGED);
    if (r && r.body && r.body.error === 'settings_changed') await load();
  });

  // One save path for the conversation's model, the default, the named voice and the delivery; ``choice`` names which, with the revision the page saw.
  async function saveModel(choice, applied, failed) {
    const mine = ++generation;
    saving = true;
    model.disabled = select.disabled = voiceName.disabled = delivery.disabled = defaultSet.disabled = defaultClear.disabled = true;
    say(note, '');
    let r = null;
    try {
      r = await request('POST', settingsUrl, { ...choice, conversation: conversationId() || null, idempotency_key: key() });
    } catch (e) { r = null; }
    saving = false;
    select.disabled = voiceHeld();
    paintLock();
    if (mine !== generation) { paintModel(); await load(); return; }      // another read began before this was saved: read again
    if (r && r.ok && r.body) { show(r.body); say(note, applied); return; }
    paintModel(); paintNames();                                           // back to what the server last gave
    say(note, (r && r.body && r.body.message) || failed);
    if (r && r.status === 409) await load();                              // changed elsewhere, or withdrawn: show it as it is now
  }

  // A voice start refused because this page's Voice is stale (direct-voice-session.js) asks for the saved choice again.
  (root.ownerDocument || document).addEventListener?.('partner:settings-stale', () => load());

  model.addEventListener('change', () => saveModel({ model: model.value || null, model_revision: shown.model_revision },
    MODEL_APPLIES, MODEL_NOT_CHANGED));
  const saveName = (choice) => saveModel({ ...choice, voice_revision: shown.voice_choice.revision }, NAME_APPLIES, NAME_NOT_CHANGED);
  voiceName.addEventListener('change', () => saveName({ voice_name: voiceName.value || null, provider: shown.voice_choice.provider }));
  delivery.addEventListener('change', () => saveName({ delivery: delivery.value || null }));
  defaultSet.addEventListener('click', () => saveModel({ default_model: model.value,
    default_model_revision: shown.partner_default.revision }, DEFAULT_APPLIES, DEFAULT_NOT_CHANGED));
  defaultClear.addEventListener('click', () => saveModel({ default_model: null,
    default_model_revision: shown.partner_default.revision }, DEFAULT_CLEARED, DEFAULT_NOT_CHANGED));

  return {
    load,
    paintModel,
    voice: () => selected,
    setBusy(on) { busy = Boolean(on); select.disabled = voiceHeld(); paintLock(); },
    paintLock,
  };
}
