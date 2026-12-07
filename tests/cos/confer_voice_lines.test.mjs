// A finished call's live lines leave Confer once its block is shown (7 Dec 2026): the chat's redraw carries every
// [data-live-spoken] line to the bottom, so lines left behind came back after each later message. The real
// confer-voice.js on the small fake DOM; no provider, microphone, network or browser.
import test from 'node:test';
import assert from 'node:assert/strict';
import { fakeDocument } from '../js_helpers/fake_dom.mjs';
import { conferVoice } from '../../domains/cos/static/confer-voice.js';

const VIEW = { ok: true, state: 'ended', started_at: '2026-12-07T14:38:00Z', ended_at: '2026-12-07T14:38:21Z', capture: 'complete',
  records: [{ role: 'user', item_id: 't0', text: 'Hey, you there?' }, { role: 'assistant', item_id: 't1', text: "Here. What's next?" }] };

const STARTED = { s1: '2026-12-07T14:38:00Z', s2: '2026-12-07T14:50:00Z' };

async function call({ readable = true } = {}) {
  const base = fakeDocument(), el = () => base.createElement('div');
  const doc = { ...base, addEventListener() {}, dispatchEvent() {} };
  const els = { button: el(), status: el(), line: el(), provider: el(), chat: el(), live: el(), sessions: el() };
  els.chat.querySelectorAll = (q) => (q === '.msg[data-at], [data-voice-started]' ? els.chat.querySelectorAll('[data-voice-started]') : Object.getPrototypeOf(els.chat).querySelectorAll.call(els.chat, q));
  const server = { readable, ended: ['s1'], more: {} }, runs = [];
  const session = { directVoice: (o) => { const sid = `s${runs.length + 1}`; runs.push({ ...o, sid }); return { sessionId: () => sid, start: async () => {}, end: async () => {} }; } };
  const get = async (url) => {
    if (url.startsWith('/sessions?')) return { status: 200, body: { sessions: url.includes('view=ended') ? server.ended.map((sid) => ({ session_id: sid, started_at: STARTED[sid] })) : [] } };
    const sid = url.split('?')[0].split('/').pop();
    return server.readable ? { status: 200, body: { ...VIEW, ...server.more, session_id: sid, started_at: STARTED[sid] } } : { status: 0, body: null };
  };
  const voice = conferVoice({ doc, els, session, get, post: get, conversationId: () => 'c1',
    direct: { summary_url: '/session/{session_id}', providers: [{ provider: 'xai' }], default_provider: 'xai', sessions_url: '/sessions', session_url: '/session/{session_id}' } });
  const talk = async () => { await voice.start(); const run = runs.at(-1); run.ui.heard('Hey, you there?'); run.ui.spoken("Here. What's next?"); return run; };
  return { voice, els, server, talk, lines: () => els.chat.querySelectorAll('[data-live-spoken]').map((n) => n.getAttribute('data-live-spoken')),
    blocks: () => els.chat.querySelectorAll('[data-voice-session]').length };
}

test('the live lines give way to the finished call', async () => {
  const p = await call(), run = await p.talk();
  assert.deepEqual(p.lines(), ['s1', 's1']);
  assert.equal(await run.reveal(), true);
  assert.deepEqual([p.lines(), p.blocks()], [[], 1]);
});

test('if the finished call cannot be read, its lines stay until it can', async () => {
  const p = await call({ readable: false }), run = await p.talk();
  assert.equal(await run.reveal(), false);
  assert.deepEqual([p.lines().length, p.blocks()], [2, 0]);
  p.server.readable = true;
  await p.voice.records.restore();
  assert.deepEqual([p.lines(), p.blocks()], [[], 1]);
});

test('a new call keeps its own lines when the earlier one is shown', async () => {
  const p = await call(), first = await p.talk();
  first.ui.ended('');
  await p.talk();
  assert.deepEqual(p.lines(), ['s1', 's1', 's2', 's2']);
  await first.reveal();
  assert.deepEqual(p.lines(), ['s2', 's2']);
});

test('after a redraw the finished call is put back even when it cannot be read again', async () => {
  const p = await call(), run = await p.talk();
  await run.reveal();
  p.els.chat.textContent = '';                                    // what the chat's redraw does to the block
  p.server.readable = false;
  await p.voice.records.restore();
  assert.deepEqual([p.lines(), p.blocks()], [[], 1]);
});

test('End and a redraw at the same moment show the call once', async () => {
  const p = await call(), run = await p.talk();
  await Promise.all([p.voice.records.restore(), run.reveal()]);
  assert.deepEqual([p.lines(), p.blocks()], [[], 1]);
});

test('a call that could not be read at first goes back above the later one', async () => {
  const p = await call({ readable: false }), first = await p.talk();
  await first.reveal();
  first.ui.ended('');
  p.server.readable = true;
  const second = await p.talk();
  await second.reveal();
  p.server.ended = ['s2', 's1'];                                  // newest first, as the server lists them
  for (let redraw = 0; redraw < 2; redraw++) {
    p.els.chat.textContent = '';
    await p.voice.records.restore();
    assert.deepEqual(p.els.chat.querySelectorAll('[data-voice-session]').map((n) => n.getAttribute('data-voice-session')), ['s1', 's2']);
  }
});

test('a summary asked for later is what a redraw puts back', async () => {
  const p = await call(), run = await p.talk();
  p.server.more = { summary: 'unavailable' };
  await run.reveal();
  p.server.more = { summary: 'proposed', proposal: 'Checked response times.' };
  p.els.chat.querySelector('[data-voice-summary-retry]').click();
  await new Promise((done) => setTimeout(done, 5));
  assert.ok(p.els.chat.querySelector('[data-voice-summary-card]'));
  p.els.chat.textContent = '';
  p.server.readable = false;
  await p.voice.records.restore();
  assert.ok(p.els.chat.querySelector('[data-voice-summary-card]'));
});
