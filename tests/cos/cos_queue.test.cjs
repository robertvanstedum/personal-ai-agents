// CoS waiting messages (Robert, 11 Nov 2026: CoS should behave like MC while it works).
// While CoS works, a sent message joins a line kept on the server; the page sends the line in order once CoS is free,
// through the ordinary send path, and a failed send stops the line rather than skipping ahead.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const template = fs.readFileSync('domains/cos/templates/cos_ui.html', 'utf8');
const source = template.slice(template.indexOf('function deliverPendingFallback('), template.indexOf('// ── Files from CoS'));

function el() {
  return { children: [], hidden: false, textContent: '', className: '', title: '', disabled: false,
    append(...k) { this.children.push(...k); }, replaceChildren(...k) { this.children = k; }, remove() {},
    setAttribute() {}, querySelector() { return el(); } };
}

function harness({ failSend = false } = {}) {
  const server = { queue: [], sends: [] };
  const queueBox = el();
  let n = 0;
  const ctx = {
    console, pendingSeenAt: 0, pendingReply: () => false, uploading: 0, attached: [], renderTray() {}, btnAttach: { disabled: false },
    sendInput: { value: '', disabled: false, readOnly: false, focus() {} },
    appendMsg() {}, appendThinking: () => el(), loadCosFiles() {},
    cosWriteHeaders: () => ({}), CustomEvent: class {},
    crypto: { randomUUID: () => `00000000-0000-4000-8000-${String(++n).padStart(12, '0')}` },
    document: { getElementById: () => queueBox, createElement: () => el(), addEventListener() {}, dispatchEvent() {} },
    runTurn: async (payload) => {
      server.sends.push(payload.text);
      server.queue = server.queue.filter(q => q.request_id !== payload.request_id);   // ui_send drops it from the line
      return failSend ? { resp: { ok: false, status: 502 }, data: {} }
        : { resp: { ok: true, status: 200 }, data: { reply: 'ok: ' + payload.text, history: { saved: true } } };
    },
    fetch: async (url, init = {}) => {
      const body = init.body ? JSON.parse(init.body) : null;
      if (url.startsWith('/ui/queue?')) return { ok: true, json: async () => ({ items: server.queue }) };
      if (url === '/ui/queue') {
        if (server.queue.length >= 5) return { ok: false, json: async () => ({ error: 'queue_full' }) };
        server.queue.push({ ...body });
        return { ok: true, json: async () => ({ outcome: 'queued', items: server.queue }) };
      }
      if (url === '/ui/queue/cancel') { server.queue = server.queue.filter(q => q.request_id !== body.request_id); return { ok: true, json: async () => ({ removed: true }) }; }
      throw new Error('unexpected ' + url);
    },
  };
  ctx.window = { MiniMoiNotices: { show() {}, clear() {} }, cosVoiceTyped() {},
    cosHistory: { ready: true, conversationId: 'cosc-aaaaaaaaaaaa', pendingTurn: false, device: 'd',
      requestId: () => '11111111-1111-4111-8111-111111111111', adopt: (id) => id,
      persistDraft() {}, confirm() {}, uncertain() {} } };
  vm.createContext(ctx);
  vm.runInContext(source + '\nthis.api={sendMessage,drainQueue,deliverPendingFallback};', ctx);
  return { ctx, server, queueBox };
}
const item = (id, text) => ({ request_id: `${id}-0000-4000-8000-000000000000`, conversation_id: 'cosc-aaaaaaaaaaaa', text, attachments: [] });

(async () => {
  // A read completing after navigation cannot release the previous chat's queue.
  for (const outcome of ['switch', 'offline', 'mismatched', 'selecting', 'pending']) {
    const h = harness();
    const history = h.ctx.window.cosHistory;
    h.ctx.window.cosTurnRunning = true;
    h.ctx.sendInput.value = 'Only in A';
    await h.ctx.api.sendMessage();
    h.ctx.window.cosTurnRunning = false;
    h.ctx.fetch = async () => {
      if (outcome === 'switch') history.conversationId = 'cosc-bbbbbbbbbbbb';
      if (outcome === 'selecting') history.ready = false;
      if (outcome === 'pending') history.pendingTurn = true;
      if (outcome === 'offline') throw new Error('offline');
      const items = h.server.queue.map(q => outcome === 'mismatched' ? {...q, conversation_id: 'other'} : q);
      return {ok: true, json: async () => ({items})};
    };
    await h.ctx.api.drainQueue();
    assert.deepEqual(h.server.sends, [], outcome);
    assert.equal(h.server.queue.length, 1);
  }

  // An unavailable queue is neither empty nor a safe source of retry controls.
  const offline = harness();
  const originalFetch = offline.ctx.fetch;
  offline.server.queue.push(item('33333333', 'older'));
  offline.ctx.fetch = async () => ({ok:false});
  await offline.ctx.api.drainQueue();
  assert.equal(offline.queueBox.children[0].textContent, 'Queue unavailable · Retry');
  offline.ctx.fetch = originalFetch;
  offline.ctx.sendInput.value = 'newer';
  await offline.ctx.api.sendMessage();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(offline.server.sends, ['older','newer']);

  // A failed POST on A must never restore text or attachments into B.
  const cross = harness();
  let rejectPost, restored;
  cross.ctx.window.cosHistory.restoreQueueDraft = (...args) => { restored = args; return true; };
  cross.ctx.fetch = () => new Promise((_, reject) => { rejectPost = reject; });
  cross.ctx.window.cosTurnRunning = true;
  cross.ctx.sendInput.value = 'A only';
  cross.ctx.attached = [{file_id:'a',name:'A'}];
  const posted = cross.ctx.api.sendMessage();
  cross.ctx.window.cosHistory.conversationId = 'other';
  rejectPost(new Error('offline'));
  await posted;
  assert.equal(cross.ctx.sendInput.value, '');
  assert.equal(cross.ctx.attached.length, 0);
  assert.equal(restored[0], 'cosc-aaaaaaaaaaaa');
  assert.equal(restored[1], 'A only');
  assert.equal(restored[2][0].file_id, 'a');

  // A save during an older in-flight refresh must wake the drain again.
  const race = harness();
  race.ctx.window.cosTurnRunning = true;
  race.ctx.sendInput.value = 'first';
  await race.ctx.api.sendMessage();
  race.ctx.window.cosTurnRunning = false;
  const fetchQueue = race.ctx.fetch;
  let release;
  race.ctx.fetch = () => new Promise(resolve => { release = resolve; });
  const beforePost = race.ctx.api.drainQueue();
  race.ctx.fetch = fetchQueue;
  race.ctx.sendInput.value = 'second';
  await race.ctx.api.sendMessage();
  release({ok:true,json:async()=>({items:[]})});
  await beforePost;
  assert.deepEqual(race.server.sends, ['first','second']);

  const fallback = harness();
  const original = fallback.ctx.fetch;
  fallback.ctx.fetch = async () => ({ok:false});
  await fallback.ctx.api.drainQueue();
  fallback.ctx.fetch = original;
  fallback.ctx.window.cosHistory.requestId = () => { throw Error('must not reserve another ID'); };
  await fallback.ctx.api.deliverPendingFallback('fallback');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(fallback.server.sends, ['fallback']);

  // No receipt on read-back. Keep the draft and do not automatically retry.
  {
    const h = harness();
    h.ctx.window.cosTurnRunning = true;
    h.ctx.sendInput.value = 'unsure';
    let calls = 0;
    h.ctx.fetch = async () => { calls++; return {ok:true, json:async()=>({items:[]})}; };
    await h.ctx.api.sendMessage();
    assert.equal(calls, 2);
    assert.equal(h.ctx.sendInput.value, 'unsure');
  }

  // An invalid success response must never render another chat or replay the POST.
  for (const items of [null, {}, [], [null], [{...item('11111111', 'wrong chat'), conversation_id:'other'}]]) {
    const h = harness();
    const fetch = h.ctx.fetch;
    let posts = 0;
    h.ctx.fetch = async (url, init) => {
      if (url !== '/ui/queue') return fetch(url, init);
      posts++;
      await fetch(url, init);
      return {ok:true, json:async()=>({items})};
    };
    h.ctx.window.cosTurnRunning = true;
    h.ctx.sendInput.value = 'right chat';
    await h.ctx.api.sendMessage();
    assert.equal(posts, 1);
    assert.equal(h.server.sends.length, 0);
    assert.equal(h.queueBox.children[1].children[0].textContent, 'right chat');
  }

  // A message sent while CoS works joins the line, and the box is free again at once.
  const h = harness();
  h.ctx.window.cosTurnRunning = true;
  for (const t of ['second', 'third']) { h.ctx.sendInput.value = t; await h.ctx.api.sendMessage(); }
  assert.deepEqual(h.server.queue.map(q => q.text), ['second', 'third']);
  assert.equal(h.ctx.sendInput.value, '');
  assert.equal(h.server.sends.length, 0);
  assert.equal(h.queueBox.hidden, false);

  // Once CoS is free, the line is sent in order and empties.
  h.ctx.window.cosTurnRunning = false;
  await h.ctx.api.drainQueue();
  assert.deepEqual(h.server.sends, ['second', 'third']);
  assert.deepEqual(h.server.queue, []);
  assert.equal(h.queueBox.hidden, true);

  // While others wait, a new message joins behind them instead of jumping the line.
  const j = harness();
  j.server.queue.push(item('22222222', 'waiting'));
  await j.ctx.api.drainQueue();
  j.server.queue.push(item('55555555', 'older'));
  j.ctx.window.cosTurnRunning = false;
  await j.ctx.api.drainQueue();
  assert.deepEqual(j.server.sends, ['waiting', 'older']);

  // A turn still running from before a reload holds the line too.
  const r = harness();
  r.ctx.window.cosHistory.pendingTurn = true;
  r.ctx.sendInput.value = 'after reload';
  await r.ctx.api.sendMessage();
  assert.deepEqual(r.server.queue.map(q => q.text), ['after reload']);
  await r.ctx.api.drainQueue();
  assert.equal(r.server.sends.length, 0);

  // A failed send stops the line: the next message is not sent past it, and its words come back to the box.
  const f = harness({ failSend: true });
  f.server.queue.push(item('33333333', 'one'), item('44444444', 'two'));
  await f.ctx.api.drainQueue();
  assert.deepEqual(f.server.sends, ['one']);
  assert.equal(f.ctx.sendInput.value, 'one');

  // Five waiting is the limit; the sixth stays in the box.
  const full = harness();
  full.ctx.window.cosTurnRunning = true;
  for (const t of ['1', '2', '3', '4', '5', '6']) { full.ctx.sendInput.value = t; await full.ctx.api.sendMessage(); }
  assert.equal(full.server.queue.length, 5);
  assert.equal(full.ctx.sendInput.value, '6');
  const priority = harness();
  priority.ctx.window.cosTurnRunning = true;
  priority.ctx.window.cosActiveTyped = {cid:'cosc-aaaaaaaaaaaa', id:'t-'+'1'.repeat(32)};
  priority.server.queue.push(item('22222222','first'),item('33333333','second'));
  priority.ctx.pendingReply = () => { throw new Error('approval parser must not run'); };
  await priority.ctx.window.cosPrioritySend(priority.server.queue[1]);
  assert.deepEqual(priority.server.sends,['second']);
  assert.equal(priority.server.queue[0].text,'first');
  priority.ctx.sendInput.value='A correction';
  await priority.ctx.window.cosPrioritySend();
  assert.deepEqual(priority.server.sends,['second','A correction']);
  console.log('CoS queue: joins the line while busy, sends in order, holds for a running turn, stops on failure');
})().catch(e => { console.error(e); process.exitCode = 1; });
