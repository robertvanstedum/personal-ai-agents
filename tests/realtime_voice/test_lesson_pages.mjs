// One language page's own script, as the server rendered it (test_realtime_lesson.py runs this for German and Portuguese),
// on a stand-in browser: choose a model, switch in the lesson, one card; a comparison run, no card; a failed switch.
// Usage: node test_lesson_pages.mjs <script file> <the page's event name> <the page's storage key>
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import { advance, line, reset, world } from '../js_helpers/realtime_browser.mjs';

const [file, eventName, storageKey] = process.argv.slice(2);
const page = JSON.parse(fs.readFileSync(file, 'utf8'));            // {script, options: [[value, provider, model, label]]}

class Element {
  constructor(tag) { this.tag = tag; this.style = {}; this.dataset = {}; this.on = {}; this.kids = []; this.textContent = ''; }
  addEventListener(kind, fn) { (this.on[kind] ||= []).push(fn); }
  async fire(kind) { for (const fn of this.on[kind] || []) await fn({ target: this }); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = kids; }
  remove() { this.gone = true; }
  pause() {}
  text() { return [this.textContent, ...this.kids.map((k) => (typeof k === 'string' ? k : k.text()))].join(' '); }
}
class Select extends Element {
  constructor(options = []) { super('select'); this.options = options; this.selectedIndex = 0; }
  append(option) { this.options.push(option); }
  get value() { return this.options[this.selectedIndex]?.value ?? ''; }
  set value(v) { const i = this.options.findIndex((o) => o.value === String(v)); if (i >= 0) this.selectedIndex = i; }
}
const ids = {}, el = (id) => (ids[id] ||= new Element(id));
ids['realtime-voice-provider'] = new Select(page.options.map(([value, provider, model, label]) =>
  Object.assign(new Element('option'), { value, dataset: { provider, model }, textContent: label })));
const chosen = { '.persona-list-item.active': { dataset: { slug: 'maria', name: 'Maria' } }, '.scene-btn.active': { dataset: { key: 'cafe_order' } } };
Object.assign(document, { getElementById: el, querySelector: (s) => chosen[s] || null,
  createElement: (tag) => (tag === 'select' ? new Select() : new Element(tag)) });
const stored = new Map([[storageKey, 'openai:gone-model']]);         // a remembered model this host no longer offers
globalThis.localStorage = { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v) };
const cards = [];
let asked = 0;
globalThis.window = new EventTarget();
window.gespracheBeginNewSession = window.conversasBeginNewSession = () => { asked += 1; return true; };
window.addEventListener(eventName, (e) => cards.push(e.detail));
globalThis.CustomEvent ||= class extends Event { constructor(name, { detail }) { super(name); this.detail = detail; } };

const script = `${file}.mjs`;
fs.writeFileSync(script, page.script.replaceAll('"./static/realtime-voice/',
  `"${pathToFileURL(new URL('../../core/realtime_voice/static/', import.meta.url).pathname).href}`));
await import(pathToFileURL(script).href);

const select = el('realtime-voice-provider'), start = el('realtime-voice-start-btn'), end = el('realtime-voice-end-btn');
const change = el('realtime-voice-change-btn'), note = el('realtime-voice-model-note'), compare = el('realtime-voice-compare');
const status = el('realtime-voice-status'), results = el('realtime-voice-results');
const shown = (e) => e.style.display !== 'none';
const pick = async (i) => { select.selectedIndex = i; await select.fire('change'); };
const [A, B, X] = [0, 1, 2], label = (i) => page.options[i][3];
async function connect() { await advance(200); line().connect(); await advance(500); }
async function begin() { const going = start.fire('click'); await connect(); await going; await line().tutor('Hallo!'); await advance(600); }

assert.equal(select.value, page.options[A][0], 'the server\'s default, not a model that is gone');
assert.equal(compare.checked, false, 'a comparison is asked for, never remembered');

// ── A → B → A in one lesson: one card with every turn ──
await begin();
assert.equal(world.minted[0].model, page.options[A][2]);
assert.ok(!shown(start) && shown(end) && !shown(change)); assert.ok(note.textContent.includes(label(A)));
await line().learner('Eins'); await line().tutor('Zwei'); await advance(600);
for (const next of [B, A]) {
  await pick(next);
  assert.ok(shown(change) && change.textContent, 'the switch is offered');
  assert.equal(world.minted.length, next === B ? 1 : 2, 'choosing alone switches nothing');
  assert.ok(!note.textContent.includes(label(next)), 'not shown as active');
  await change.fire('click');
  await connect();
  assert.ok(note.textContent.includes(label(next)) && !shown(change));
  assert.ok(!shown(start) && shown(end));
  await line().learner('Drei'); await line().tutor('Vier'); await advance(600);
}
assert.equal(asked, 1, 'a switch never asks to discard the lesson');
assert.equal(cards.length, 0, 'no card before the end');
await end.fire('click');
assert.equal(cards.length, 1);
assert.equal(cards[0].turns, 3); assert.equal(cards[0].transcript.split('\n\n').length, 7);
assert.match(cards[0].transcript, /^Maria: Hallo!\n\nIsabella: Eins\n\nMaria: Zwei/);
assert.equal(cards[0].model, 'openai', 'the review model, never a realtime id'); assert.equal(cards[0].source, 'realtime_voice');
assert.deepEqual(cards[0].segments.map((s) => [s.requested_model, s.turns]), [[page.options[A][2], 1], [page.options[B][2], 1], [page.options[A][2], 1]]);
assert.ok(shown(start) && !shown(end));
assert.equal(stored.get(storageKey), page.options[A][0], 'the choice is remembered in this browser');
assert.equal(world.reviews.length, 0, 'ending reviews nothing');

// ── the switch fails: said, the last working model offered, and the lesson goes on ──
reset();
await begin();
await line().learner('Eins'); await line().tutor('Zwei'); await advance(600);
await pick(X);
world.next.refuse = { status: 429, error: 'rate limited' };
await change.fire('click'); await advance(800);
assert.ok(note.textContent.includes(label(X))); assert.equal(select.value, page.options[A][0]);
assert.ok(shown(change) && change.textContent.includes(label(A)) && shown(end) && !shown(start));
await change.fire('click'); await connect();
assert.ok(note.textContent.includes(label(A)));
await end.fire('click');
assert.equal(cards.length, 2); assert.equal(cards[1].segments.length, 2);

// ── a comparison: measured, no card, nothing discarded, no transcript, nothing sent for review ──
reset();
asked = 0;
compare.checked = true; await compare.fire('change');
assert.ok(note.textContent, 'what a comparison is, before it starts');
await begin();
assert.equal(compare.disabled, true);
await line().learner('Eins'); await line().tutor('Zwei'); await advance(600);
await pick(X); await change.fire('click'); await connect();
await line().tutor('Hallo!'); await advance(600);
await line().learner('Eins'); await line().tutor('Zwei');
await end.fire('click');
assert.equal(cards.length, 2, 'a comparison makes no card'); assert.equal(asked, 0); assert.equal(world.reviews.length, 0);
assert.ok(status.textContent && !/Eins|Zwei/.test(status.textContent + el('realtime-transcript-text').textContent));
if (page.measure !== 'off') {
  assert.deepEqual(world.posted.map((p) => [p.kind, p.method]), [['comparison', 'level'], ['comparison', 'level']]);
  const said = results.text();
  assert.ok(said.includes(label(A)) && said.includes(label(X)) && /1,5 s/.test(said), said);
  const row = results.kids[results.kids.length - 1], picks = row.kids.filter((k) => k.kids).flatMap((k) => k.kids).filter((k) => k.tag === 'select');
  picks[0].value = '4';
  await row.kids.find((k) => k.tag === 'button').fire('click');
  assert.equal(world.posted[2].type, 'rating'); assert.equal(world.posted[2].naturalness, 4); assert.equal(world.posted[2].delay, null);
}
console.log('lesson page passed; no provider, network or microphone.');
process.exit(0);
