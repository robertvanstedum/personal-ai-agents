// CoS held lines (in-flight notes build spec, specs/in-flight-notes.md, sections 3 and 5).
// While CoS writes, a sent line is kept on the server and shows in the thread at once as his message. When CoS is free
// the page sends the held lines in order through the ordinary send path: plain lines together as one turn, any other
// line alone. A failed send stops the line rather than skipping ahead. No Send now is offered that would do nothing.
// SPEC_CONFER_INFLIGHT_NOTES v0.8: a held line that fails stays held and the server's pause is shown until he chooses;
// a saved failure returned as HTTP 200 is a failure; Send now on a command holds it first and interrupts nothing.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const template = fs.readFileSync('domains/cos/templates/cos_ui.html', 'utf8');
const source = template.slice(template.indexOf('function deliverPendingFallback('), template.indexOf('// ── Files from CoS'));

function el() {
  return { children: [], parent: null, hidden: false, textContent: '', className: '', title: '', disabled: false, attrs: {},
    appendChild(k) { k.remove?.(); k.parent = this; this.children.push(k); return k; },
    append(...k) { for (const kid of k) this.appendChild(kid); },
    replaceChildren(...k) { for (const kid of this.children) kid.parent = null; this.children = []; this.append(...k); },
    remove() { if (this.parent) { this.parent.children = this.parent.children.filter(x => x !== this); this.parent = null; } },
    setAttribute(name, value) { this.attrs[name] = value; }, querySelector() { return el(); } };
}
// What the thread shows: [role-or-'held', text, state words, button labels] per row.
const held = (chatLog) => chatLog.children.filter(n => n.className.includes('msg-held'));
const heldText = (n) => n.children[1].textContent;
const heldState = (n) => n.children[2].children[0].textContent;
const heldButtons = (n) => n.children[2].children.slice(1).map(b => b.textContent);

function harness({ failSend = false } = {}) {
  const server = { queue: [], sends: [], payloads: [], take: null, refuse: null, pause: null, savedFailure: false,
                   commandFirst: false, resumed: [], notices: [], events: [] };
  const queueBox = el();
  const chatLog = el();
  const priorityButton = el();
  let n = 0;
  const ctx = {
    console, pendingSeenAt: 0, pendingReply: () => false, uploading: 0, attached: [], renderTray() {}, btnAttach: { disabled: false },
    sendInput: { value: '', disabled: false, readOnly: false, focus() {} },
    chatLog, appendMsg(role, text) { const n = el(); n.className = 'msg msg-' + role; n.textContent = text; chatLog.appendChild(n); ctx.window.cosKeepHeldLast?.(); return n; },
    appendThinking: () => el(), loadCosFiles() {},
    cosWriteHeaders: () => ({}), CustomEvent: class {},
    crypto: { randomUUID: () => `00000000-0000-4000-8000-${String(++n).padStart(12, '0')}` },
    document: { getElementById: (id) => id === 'btn-send-now' ? priorityButton : queueBox, createElement: () => el(), addEventListener() {}, dispatchEvent() {} },
    runTurn: async (payload) => {
      server.sends.push(payload.text);
      server.payloads.push(payload);
      if (server.refuse) { const refused = server.refuse; server.refuse = null; server.queue = server.queue.filter(q => q.request_id !== refused.gone);
        return { resp: { ok: false, status: 400 }, data: { reply: 'Not sent', history: { refused: refused.code } } }; }
      // The server takes a prefix of the lines offered (all of them unless the test says fewer), with the turn.
      if (payload.send_now && server.commandFirst) {       // a command: held first, nothing interrupted
        const mine = server.queue.find(q => q.request_id === payload.request_id)
          || { request_id: payload.request_id, conversation_id: payload.conversation_id, text: payload.text, attachments: [], plain: false };
        mine.first = true;
        server.queue = [mine, ...server.queue.filter(q => q !== mine)];
        return { resp: { ok: true, status: 200 }, data: { reply: 'This command will run first when the reply ends.', command_first: true, items: server.queue } };
      }
      if (failSend) return { resp: { ok: false, status: 502 }, data: {} };          // the line stays held on the server
      const offered = (payload.together || []).map(q => q.request_id);
      const taken = offered.slice(0, server.take ?? offered.length);
      const gone = new Set([payload.request_id, ...taken]);
      server.queue = server.queue.filter(q => !gone.has(q.request_id));               // the turn took them from the line
      if (server.savedFailure) {                             // saved, failed, HTTP 200: the server pauses what is behind
        server.pause = { reason: 'unknown', held: false, lines: [payload.request_id], turn_id: 't-1' };
        return { resp: { ok: true, status: 200 }, data: { reply: 'The runtime could not finish.',
          history: { saved: true, status: 'failed', failure_code: 'backend_error', lines: [payload.request_id] } } };
      }
      return { resp: { ok: true, status: 200 }, data: { reply: 'ok: ' + payload.text,
            history: { saved: true, ...(taken.length ? { lines: [payload.request_id, ...taken] } : {}) } } };
    },
    fetch: async (url, init = {}) => {
      const body = init.body ? JSON.parse(init.body) : null;
      if (url.startsWith('/ui/queue?')) return { ok: true, json: async () => ({ items: server.queue, pause: server.pause }) };
      if (url === '/ui/queue/resume') { server.resumed.push(body.action); server.pause = null; return { ok: true, json: async () => ({ result: 'resumed', items: server.queue }) }; }
      if (url === '/ui/queue') {
        if (server.queue.length >= 5) return { ok: false, json: async () => ({ error: 'queue_full' }) };
        server.queue.push({ ...body, plain: !body.text.startsWith('/') });   // the server rules each line plain or not
        return { ok: true, json: async () => ({ outcome: 'queued', items: server.queue }) };
      }
      if (url === '/ui/queue/cancel') { server.queue = server.queue.filter(q => q.request_id !== body.request_id); return { ok: true, json: async () => ({ removed: true }) }; }
      throw new Error('unexpected ' + url);
    },
  };
  ctx.document.dispatchEvent = (e) => { server.events.push(e); };
  ctx.window = { MiniMoiNotices: { show(key, words) { server.notices.push([key, words]); }, clear() {} }, cosVoiceTyped() {},
    cosHistory: { ready: true, conversationId: 'cosc-aaaaaaaaaaaa', pendingTurn: false, device: 'd',
      requestId: () => '11111111-1111-4111-8111-111111111111', adopt: (id) => id,
      persistDraft() {}, confirm() {}, uncertain() {} } };
  vm.createContext(ctx);
  vm.runInContext(source + '\nthis.api={sendMessage,drainQueue,deliverPendingFallback,loadQueue,refreshHeld};', ctx);
  return { ctx, server, queueBox, chatLog, priorityButton };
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
  assert.equal(offline.queueBox.children[0].textContent, 'Held messages unavailable · Retry');
  assert.equal(held(offline.chatLog).length, 0);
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
  assert.deepEqual(race.server.payloads.flatMap(p => [p.text, ...(p.together || []).map(q => q.text)]), ['first','second']);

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
    assert.deepEqual(held(h.chatLog).map(heldText), ['right chat']);
  }

  // Acceptance 1 and 2. Lines sent while CoS writes are kept, and each shows in the thread at once as his message.
  // Nothing is sent and the box is free again. Nothing sits in the box above the composer.
  const h = harness();
  h.ctx.window.cosTurnRunning = true;
  for (const t of ['second', 'third', 'fourth']) { h.ctx.sendInput.value = t; await h.ctx.api.sendMessage(); }
  assert.deepEqual(h.server.queue.map(q => q.text), ['second', 'third', 'fourth']);
  assert.equal(h.ctx.sendInput.value, '');
  assert.equal(h.server.sends.length, 0);
  assert.equal(h.queueBox.hidden, true);
  assert.deepEqual(held(h.chatLog).map(heldText), ['second', 'third', 'fourth']);
  assert.deepEqual(held(h.chatLog).map(heldState), Array(3).fill('Held · CoS answers this when the current reply ends'));
  assert.deepEqual(heldButtons(held(h.chatLog)[0]), ['Send now', 'Take back']);
  // Whatever is said before they are answered goes above them: held lines stay last.
  h.ctx.appendMsg('cos', 'the reply that was running');
  assert.deepEqual(h.chatLog.children.map(n => n.textContent || heldText(n)), ['the reply that was running', 'second', 'third', 'fourth']);

  // Once CoS is free they go together, in order, as one turn, with no action from him, and the line empties.
  h.ctx.window.cosTurnRunning = false;
  await h.ctx.api.drainQueue();
  assert.equal(h.server.payloads.length, 1);
  assert.equal(h.server.payloads[0].text, 'second');
  assert.deepEqual(Array.from(h.server.payloads[0].together, q => q.text), ['third', 'fourth']);
  assert.equal(new Set([h.server.payloads[0].request_id, ...h.server.payloads[0].together.map(q => q.request_id)]).size, 3);
  assert.deepEqual(h.server.queue, []);
  assert.equal(held(h.chatLog).length, 0);
  assert.deepEqual(h.chatLog.children.map(n => n.textContent), ['the reply that was running', 'second', 'third', 'fourth', 'ok: second']);

  // A line the platform acts on is never sent with others: it goes alone, in its place, and so does what follows it.
  const mixed = harness();
  mixed.ctx.window.cosTurnRunning = true;
  for (const t of ['one', 'two', '/new', 'three']) { mixed.ctx.sendInput.value = t; await mixed.ctx.api.sendMessage(); }
  mixed.ctx.window.cosTurnRunning = false;
  await mixed.ctx.api.drainQueue();
  assert.deepEqual(mixed.server.payloads.map(p => [p.text, ...(p.together || []).map(q => q.text)]), [['one', 'two'], ['/new'], ['three']]);

  // The server takes fewer lines than offered: the one it left stays held, is shown once, and is sent after.
  const fewer = harness();
  fewer.ctx.window.cosTurnRunning = true;
  for (const t of ['a', 'b', 'c']) { fewer.ctx.sendInput.value = t; await fewer.ctx.api.sendMessage(); }
  fewer.ctx.window.cosTurnRunning = false;
  fewer.server.take = 1;
  await fewer.ctx.api.drainQueue();
  assert.deepEqual(fewer.server.payloads.map(p => [p.text, ...(p.together || []).map(q => q.text)]), [['a', 'b', 'c'], ['c']]);
  assert.deepEqual(fewer.chatLog.children.map(n => n.textContent), ['a', 'b', 'ok: a', 'c', 'ok: c']);
  assert.deepEqual(fewer.server.queue, []);

  // A held line taken back elsewhere before the send: nothing is sent, the line is read again, and the rest go once.
  const gone = harness();
  gone.ctx.window.cosTurnRunning = true;
  for (const t of ['a', 'b', 'c']) { gone.ctx.sendInput.value = t; await gone.ctx.api.sendMessage(); }
  gone.ctx.window.cosTurnRunning = false;
  gone.server.refuse = { code: 'queue_item_missing', gone: gone.server.queue[1].request_id };
  await gone.ctx.api.drainQueue();
  assert.deepEqual(gone.server.payloads.map(p => [p.text, ...(p.together || []).map(q => q.text)]), [['a', 'b', 'c'], ['a', 'c']]);
  assert.equal(gone.ctx.sendInput.value, '');
  assert.deepEqual(gone.chatLog.children.map(n => n.textContent), ['a', 'a', 'c', 'ok: a']);
  assert.deepEqual(gone.server.queue, []);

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

  // A failed send stops the line: the next message is not sent past it. The line is still held on the server, so
  // its words are not also put back in the box (v0.8: a second copy there could be sent twice).
  const f = harness({ failSend: true });
  f.server.queue.push(item('33333333', 'one'), item('44444444', 'two'));
  await f.ctx.api.drainQueue();
  assert.deepEqual(f.server.sends, ['one']);
  assert.equal(f.ctx.sendInput.value, '');
  assert.deepEqual(held(f.chatLog).map(heldText), ['one', 'two']);
  assert.equal(f.server.payloads[0].from_queue, true);          // the server checks a held line against its queue
  // The same when the lines were to go together: nothing is shown as sent that was not.
  const fb = harness({ failSend: true });
  fb.server.queue.push({...item('33333333', 'one'), plain: true}, {...item('44444444', 'two'), plain: true});
  await fb.ctx.api.drainQueue();
  assert.equal(fb.server.payloads.length, 1);
  assert.deepEqual(held(fb.chatLog).map(heldText), ['one', 'two']);
  assert.equal(fb.chatLog.children.filter(n => n.textContent === 'two').length, 0);

  // v0.8 section 4, item 6. A turn that was saved and failed comes back as HTTP 200 with the failure as its reply.
  // That is a failure: the next held line is not sent, the server's pause is shown, and only he resumes it.
  const pauseRows = (chatLog) => chatLog.children.filter(n => n.className.includes('cos-held-pause'));
  const sf = harness();
  sf.server.savedFailure = true;
  sf.server.queue.push(item('33333333', 'one'), item('44444444', 'two'), item('55555555', 'three'));
  await sf.ctx.api.drainQueue();
  assert.deepEqual(sf.server.sends, ['one']);
  assert.deepEqual(held(sf.chatLog).map(heldText), ['two', 'three']);
  assert.deepEqual(held(sf.chatLog).map(heldState), ['Held · waiting for you', 'Held · waiting for you']);
  const [paused] = pauseRows(sf.chatLog);
  assert.match(paused.children[0].textContent, /may not have gone through/);
  assert.deepEqual(paused.children[1].children.map(b => b.textContent), ['Send the rest']);   // unknown outcome: no Retry
  await sf.ctx.api.drainQueue();                              // another pass, a repaint, a timer: still nothing
  assert.deepEqual(sf.server.sends, ['one']);
  sf.server.savedFailure = false;
  await paused.children[1].children[0].onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(sf.server.resumed, ['send_rest']);
  assert.deepEqual(sf.server.sends, ['one', 'two', 'three']);
  assert.equal(pauseRows(sf.chatLog).length, 0);

  // A reload, or another device: the pause comes from the server with the held lines, and nothing is sent.
  const rl = harness();
  rl.server.pause = { reason: 'failed', held: false, lines: ['x'], turn_id: 't-1' };
  rl.server.queue.push(item('33333333', 'two'));
  await rl.ctx.api.loadQueue();
  await rl.ctx.api.drainQueue();
  assert.equal(rl.server.sends.length, 0);
  assert.deepEqual(pauseRows(rl.chatLog)[0].children[1].children.map(b => b.textContent), ['Retry', 'Send the rest']);
  // A held line that itself could not be carried out is still first: retry it or drop it.
  rl.server.pause = { reason: 'failed', held: true, lines: ['33333333-0000-4000-8000-000000000000'], turn_id: null };
  await rl.ctx.api.loadQueue();
  assert.deepEqual(pauseRows(rl.chatLog)[0].children[1].children.map(b => b.textContent), ['Retry', 'Drop it']);

  // The server says a held line is not the next one (another device changed the order): read again, send nothing blind.
  const stale = harness();
  stale.server.queue.push(item('33333333', 'one'), item('44444444', 'two'));
  stale.server.refuse = { code: 'not_next' };
  await stale.ctx.api.drainQueue();
  assert.deepEqual(stale.server.sends, ['one', 'one', 'two']);  // refused, read again, then in order
  assert.equal(stale.ctx.sendInput.value, '');

  // Five waiting is the limit; the sixth stays in the box.
  const full = harness();
  full.ctx.window.cosTurnRunning = true;
  for (const t of ['1', '2', '3', '4', '5', '6']) { full.ctx.sendInput.value = t; await full.ctx.api.sendMessage(); }
  assert.equal(full.server.queue.length, 5);
  assert.equal(full.ctx.sendInput.value, '6');

  // Send now, checked against this design (Codex's handoff of 23 December, items 3 and 4).
  // Idle chat: Send now is not offered. With a typed reply running, or a line held, it is.
  const idle = harness();
  await idle.ctx.api.loadQueue();
  assert.equal(idle.priorityButton.hidden, true);
  idle.server.queue.push(item('22222222', 'held'));
  await idle.ctx.api.loadQueue();
  assert.equal(idle.priorityButton.hidden, false);

  // A second held correction must not offer a silent no-op during priority work, in this chat or another.
  const busy = harness();
  busy.ctx.window.cosActiveTyped = {cid:'cosc-aaaaaaaaaaaa', id:'t-'+'1'.repeat(32)};
  busy.ctx.window.cosTurnRunning = true;
  busy.server.queue.push(item('22222222','first'), item('33333333','next'));
  await busy.ctx.api.loadQueue();
  let finish;
  const priorityRun = busy.ctx.runTurn;
  busy.ctx.runTurn = payload => new Promise(resolve => { finish = () => resolve(priorityRun(payload)); });
  const pendingPriority = busy.ctx.window.cosPrioritySend(busy.server.queue[0]);
  const checkBusy = () => {
    assert.deepEqual(held(busy.chatLog).map(heldText), ['next']);
    assert.equal(heldState(held(busy.chatLog)[0]), 'Held · a priority reply is in progress');
    assert.deepEqual(heldButtons(held(busy.chatLog)[0]), ['Take back']);
    assert.equal(busy.priorityButton.hidden, true);
  };
  checkBusy();
  await busy.ctx.api.loadQueue();
  checkBusy();
  const originalQueue = busy.server.queue;
  busy.ctx.window.cosHistory.conversationId = 'cosc-bbbbbbbbbbbb';
  busy.server.queue = [{...item('22222222','other'), conversation_id:'cosc-bbbbbbbbbbbb'}];
  await busy.ctx.api.loadQueue();
  assert.equal(heldState(held(busy.chatLog)[0]), 'Held · a priority reply is running in another chat');
  assert.deepEqual(heldButtons(held(busy.chatLog)[0]), ['Take back']);
  busy.ctx.window.cosHistory.conversationId = 'cosc-aaaaaaaaaaaa';
  busy.server.queue = originalQueue;
  await busy.ctx.api.loadQueue();
  checkBusy();
  finish();
  await pendingPriority;
  assert.equal(busy.server.payloads[0].send_now, true);
  assert.equal(busy.server.payloads[0].together, undefined);       // Send now takes no other line with it
  assert.equal(busy.ctx.window.cosPriorityBusy, false);

  // An unconfirmed priority send gives the controls back.
  const failedNow = harness({ failSend: true });
  failedNow.server.queue.push(item('44444444','urgent'), item('55555555','later'));
  await failedNow.ctx.api.loadQueue();
  await failedNow.ctx.window.cosPrioritySend(failedNow.server.queue[0]);
  assert.equal(failedNow.ctx.window.cosPriorityBusy, false);
  assert.deepEqual(failedNow.server.sends, ['urgent']);
  assert.deepEqual(heldButtons(held(failedNow.chatLog)[0]), ['Send now', 'Take back']);

  // Send now on the middle of three held lines: only that line jumps ahead. The other two stay, in order, and
  // go together afterwards without it.
  const middle = harness();
  middle.ctx.window.cosTurnRunning = true;
  middle.ctx.window.cosActiveTyped = {cid:'cosc-aaaaaaaaaaaa', id:'t-'+'1'.repeat(32)};
  for (const t of ['x', 'y', 'z']) { middle.ctx.sendInput.value = t; await middle.ctx.api.sendMessage(); }
  middle.ctx.window.cosActiveTyped = null;
  await middle.ctx.window.cosPrioritySend(middle.server.queue[1]);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(middle.server.payloads.map(p => [p.send_now === true, p.text, ...(p.together || []).map(q => q.text)]),
    [[true, 'y'], [false, 'x', 'z']]);
  assert.deepEqual(middle.server.queue, []);

  // v0.8 section 4, item 3. Send now on a line the platform acts on itself: held first, nothing interrupted, and
  // the page says so. From the box, and on a held line.
  const cmd = harness();
  cmd.server.commandFirst = true;
  cmd.ctx.window.cosTurnRunning = true;
  cmd.ctx.window.cosActiveTyped = {cid:'cosc-aaaaaaaaaaaa', id:'t-'+'1'.repeat(32)};
  cmd.server.queue.push(item('22222222','a thought'), item('33333333','/note buy milk'));
  await cmd.ctx.api.loadQueue();
  cmd.ctx.sendInput.value = '/new';
  await cmd.ctx.window.cosPrioritySend();
  assert.equal(cmd.server.payloads[0].send_now, true);
  assert.equal(cmd.ctx.sendInput.value, '');                    // held on the server, not left in the box
  assert.deepEqual(cmd.server.notices.at(-1), ['cos-priority', 'This command will run first when the reply ends.']);
  assert.equal(cmd.server.events.length, 0);                    // no turn completed: the reply was not interrupted
  assert.deepEqual(held(cmd.chatLog).map(heldText), ['/new', 'a thought', '/note buy milk']);
  assert.equal(heldState(held(cmd.chatLog)[0]), 'Held · this command runs first when the reply ends');
  assert.deepEqual(heldButtons(held(cmd.chatLog)[0]), ['Take back']);          // already first: no Send now on it
  await cmd.ctx.window.cosPrioritySend(cmd.server.queue[2]);    // Send now on the held note
  assert.deepEqual(held(cmd.chatLog).map(heldText), ['/note buy milk', '/new', 'a thought']);
  assert.equal(cmd.server.payloads[1].from_queue, true);
  assert.deepEqual(cmd.server.sends, ['/new', '/note buy milk']);              // two requests to hold; no turn was run

  // Issue 1064: the server sent a held line while this page was open and idle. The row goes, nothing is sent from here,
  // and a look that finds nothing new repaints nothing.
  const away = harness();
  away.server.queue.push(item('22222222','/note buy milk'), item('33333333','after'));
  await away.ctx.api.loadQueue();
  const before = held(away.chatLog)[0];
  await away.ctx.api.refreshHeld();
  assert.equal(held(away.chatLog)[0], before);
  away.server.queue = away.server.queue.slice(1);
  await away.ctx.api.refreshHeld();
  assert.deepEqual(held(away.chatLog).map(heldText), ['after']);
  assert.deepEqual(away.server.sends, []);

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
  console.log('CoS held lines: shown in the thread at once, sent together in order when CoS is free, stop on failure; Send now offers no silent no-op');
})().catch(e => { console.error(e); process.exitCode = 1; });
