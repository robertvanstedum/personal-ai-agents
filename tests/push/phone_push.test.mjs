// Phone push front end (#787), run on stand-ins (no DOM, network, push service or permission prompt):
//   core/founders_ui/static/phone-push.js  the shared module both twins load (re-sync, visible report, ⋯ control);
//   minimoi_portal/push/static/sw.js        the push-only service worker;
//   domains/cos/static/cos-history-ui.js    Chief of Staff's /app/cos/?c=<id> link (openLinked).
import assert from 'node:assert/strict';
import { createHash, webcrypto } from 'node:crypto';
import fs from 'node:fs';
import vm from 'node:vm';
import * as push from '../../core/founders_ui/static/phone-push.js';

let checks = 0;
const check = async (name, fn) => { await fn(); checks += 1; };
const ENDPOINT = 'https://web.push.apple.com/QX-synthetic-endpoint';
const PUBLIC = 'B' + 'A'.repeat(86);                                           // 87 base64url characters: 65 bytes
const short = (e) => createHash('sha256').update(e).digest('hex').slice(0, 16);

function storage() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), m };
}

function el() {
  const listeners = {};
  return { hidden: true, textContent: '', disabled: false, dataset: {},
    addEventListener(kind, fn) { (listeners[kind] ??= []).push(fn); },
    click() { return Promise.all((listeners.click || []).map((fn) => fn({}))); } };
}

// A browser: permission, a service worker with a push manager, the portal's answers, a clock of intervals.
function browser({ permission = 'granted', ios = false, installed = false, existing = null, answers = {}, push: on = true,
  ask = 'granted', serverKnows = true, keyBytes = null } = {}) {
  const calls = [], intervals = [], docListeners = {}, winListeners = {};
  let sub = existing;
  const makeSub = (key) => ({ endpoint: ENDPOINT, options: { applicationServerKey: key.buffer },
    toJSON: () => ({ endpoint: ENDPOINT, keys: { p256dh: 'p', auth: 'a' } }),
    unsubscribe: async () => { calls.push({ unsubscribe: true }); sub = null; return true; } });
  if (sub === 'same') sub = makeSub(push.keyBytes(PUBLIC));
  if (sub === 'other') sub = makeSub(keyBytes || new Uint8Array(65).fill(7));
  const pushManager = {
    getSubscription: async () => sub,
    subscribe: async (opts) => { calls.push({ subscribe: opts }); sub = makeSub(opts.applicationServerKey); return sub; },
  };
  const reg = { pushManager };
  const env = {
    document: { visibilityState: 'visible', querySelector: (s) => (on && s === 'meta[name="minimoi-push"]' ? { getAttribute: () => 'on' } : null),
      addEventListener(kind, fn) { (docListeners[kind] ??= []).push(fn); } },
    navigator: { userAgent: ios ? 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X)' : 'Mozilla/5.0 (Macintosh) Chrome/131',
      maxTouchPoints: ios ? 5 : 0, standalone: installed,
      serviceWorker: { register: async (url, o) => { calls.push({ register: url, scope: o.scope }); return reg; }, ready: Promise.resolve(reg),
        getRegistration: async () => reg } },
    PushManager: function PushManager() {},
    Notification: { permission, requestPermission: async () => { calls.push({ ask: true }); env.Notification.permission = ask; return ask; } },
    matchMedia: () => ({ matches: installed }),
    localStorage: storage(),
    crypto: webcrypto,
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval: () => {},
    addEventListener(kind, fn) { (winListeners[kind] ??= []).push(fn); },
    fetch: async (url, opts) => {
      const body = opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method: opts.method, body, headers: opts.headers, keepalive: opts.keepalive });
      const path = url.replace('/push/v1', '');
      let answer = answers[path];
      if (answer === undefined) {
        answer = { '/key': [200, { public_key: PUBLIC }], '/subscribe': [200, { device_id: short(ENDPOINT), new: true }],
          '/status': [200, { enabled: true, key: 'ok', devices: 1, device_ids: serverKnows ? [short(ENDPOINT)] : ['0000000000000000'] }],
          '/seen': [200, { ok: true }], '/test': [200, { outcome: 'sent' }], '/unsubscribe': [200, { removed: 1 }] }[path];
      }
      const [status, json] = answer;
      return { ok: status >= 200 && status < 300, status, json: async () => json };
    },
  };
  if (ios && !installed) { delete env.PushManager; delete env.Notification; }       // Safari in a tab has no push
  return { env, calls, intervals, docListeners, winListeners, sub: () => sub };
}
const request = (b) => push.requester(b.env, () => 'csrf-synthetic');
const posts = (b, path) => b.calls.filter((c) => c.url === '/push/v1' + path);

// ---- states ------------------------------------------------------------------------------------------------------
await check('the device state without asking', () => {
  assert.equal(push.localState(browser({ ios: true }).env), 'install');               // iPhone Safari tab
  assert.equal(push.localState(browser({ ios: true, installed: true, permission: 'default' }).env), 'off');
  assert.equal(push.localState(browser({ permission: 'denied' }).env), 'blocked');
  assert.equal(push.localState(browser({ permission: 'default' }).env), 'off');
  assert.equal(push.localState(browser({ permission: 'granted' }).env), 'granted');
  const bare = browser(); delete bare.env.PushManager;
  assert.equal(push.localState(bare.env), 'unsupported');
  const ipad = browser({ installed: false }); ipad.env.navigator.userAgent = 'Mozilla/5.0 (Macintosh) Safari'; ipad.env.navigator.maxTouchPoints = 5;
  assert.equal(push.localState(ipad.env), 'install');                                 // iPadOS reports a Mac with touch
  const oldIcon = browser({ ios: true, installed: true }); delete oldIcon.env.PushManager;
  assert.equal(push.localState(oldIcon.env), 'readd');                                // full screen, but no push: add it again
  assert.match(push.WORDS.readd, /Delete it/);
  const icon = browser({ ios: true, installed: true, permission: 'default' });
  assert.equal(push.localState(icon.env), 'off');                                     // an existing icon with push: no re-add
});

await check('the device id is made once and kept', () => {
  const b = browser();
  const first = push.deviceId(b.env), again = push.deviceId(b.env);
  assert.match(first, /^d[0-9a-f]{32}$/);
  assert.equal(first, again);
  assert.equal(b.env.localStorage.getItem('minimoi-push-device'), first);
  b.env.localStorage = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
  assert.equal(push.deviceId(b.env), null);
});

// ---- re-sync on every open (the contract) ------------------------------------------------------------------------
await check('no subscription: key, subscribe, POST /subscribe, confirmed by the status hash', async () => {
  const b = browser();
  assert.equal(await push.resync(b.env, request(b)), 'on');
  assert.deepEqual(b.calls[0], { register: '/sw.js', scope: '/' });
  assert.equal(posts(b, '/key').length, 1);
  const sub = b.calls.find((c) => c.subscribe);
  assert.equal(sub.subscribe.userVisibleOnly, true);
  assert.deepEqual(Array.from(sub.subscribe.applicationServerKey), Array.from(push.keyBytes(PUBLIC)));
  const saved = posts(b, '/subscribe')[0];
  assert.equal(saved.method, 'POST');
  assert.equal(saved.headers['X-CSRF-Token'], 'csrf-synthetic');
  assert.equal(saved.headers['Content-Type'], 'application/json');
  assert.equal(saved.body.device, push.deviceId(b.env));
  assert.equal(saved.body.subscription.endpoint, ENDPOINT);
  assert.equal(posts(b, '/status').length, 1);
});

await check('an existing subscription is posted again on every open, without a new one', async () => {
  const b = browser({ existing: 'same' });
  assert.equal(await push.resync(b.env, request(b)), 'on');
  assert.equal(posts(b, '/key').length, 0);
  assert.equal(b.calls.filter((c) => c.subscribe).length, 0);
  assert.equal(posts(b, '/subscribe').length, 1);
  const again = await push.resync(b.env, request(b));
  assert.equal(again, 'on');
  assert.equal(posts(b, '/subscribe').length, 2);                                   // always POST /subscribe
  assert.equal(posts(b, '/subscribe')[0].body.device, posts(b, '/subscribe')[1].body.device);
});

await check('a subscription made with another key is replaced when the owner turns on', async () => {
  const b = browser({ existing: 'other' });
  assert.equal(await push.resync(b.env, request(b), { create: true }), 'on');
  assert.equal(b.calls.filter((c) => c.unsubscribe).length, 1);
  assert.equal(b.calls.filter((c) => c.subscribe).length, 1);
});

await check('the server not knowing the device, or not set up, is said plainly', async () => {
  const unknown = browser({ serverKnows: false });
  assert.equal(await push.resync(unknown.env, request(unknown)), 'unconfirmed');
  const noKey = browser({ answers: { '/key': [503, { error: 'not_configured' }] } });
  assert.equal(await push.resync(noKey.env, request(noKey)), 'not_set_up');
  assert.equal(noKey.calls.filter((c) => c.subscribe).length, 0);
  const refused = browser({ answers: { '/subscribe': [403, { error: 'csrf' }] } });
  assert.equal(await push.resync(refused.env, request(refused)), 'unconfirmed');
  const broken = browser(); broken.env.navigator.serviceWorker.register = async () => { throw new Error('no'); };
  assert.equal(await push.resync(broken.env, request(broken)), 'failed');
});

// ---- the visible report ------------------------------------------------------------------------------------------
await check('every 30 s while the chat is open and visible; visible:false when hidden', async () => {
  const b = browser();
  let open = true, cid = 'c-0123456789ab';
  const seen = push.startSeenReport({ partner: 'master_craftsman', conversationId: () => cid, chatOpen: () => open, request: request(b), env: b.env });
  assert.equal(b.intervals[0].ms, 30000);
  let s = posts(b, '/seen');
  assert.deepEqual(s.map((c) => c.body), [{ partner: 'master_craftsman', conversation_id: 'c-0123456789ab', visible: true }]);
  assert.equal(s[0].headers['X-CSRF-Token'], 'csrf-synthetic');
  b.intervals[0].fn();
  assert.equal(posts(b, '/seen').length, 2);
  b.env.document.visibilityState = 'hidden';
  b.docListeners.visibilitychange[0]();
  s = posts(b, '/seen');
  assert.deepEqual(s.at(-1).body, { partner: 'master_craftsman', conversation_id: 'c-0123456789ab', visible: false });
  assert.equal(s.at(-1).keepalive, true);                                           // still sent while the page goes away
  b.intervals[0].fn();
  assert.equal(posts(b, '/seen').length, 3);                                        // nothing while hidden
  b.env.document.visibilityState = 'visible';
  b.docListeners.visibilitychange[0]();
  assert.equal(posts(b, '/seen').at(-1).body.visible, true);
  cid = 'c-ffffffffffff'; seen.tick();
  const last2 = posts(b, '/seen').slice(-2).map((c) => [c.body.conversation_id, c.body.visible]);
  assert.deepEqual(last2, [['c-0123456789ab', false], ['c-ffffffffffff', true]]);
  open = false; seen.tick();
  assert.deepEqual(posts(b, '/seen').at(-1).body, { partner: 'master_craftsman', conversation_id: 'c-ffffffffffff', visible: false });
  const n = posts(b, '/seen').length; seen.tick();
  assert.equal(posts(b, '/seen').length, n);                                        // closed chat: no report
  open = true; seen.tick(); b.winListeners.pagehide[0]();
  assert.equal(posts(b, '/seen').at(-1).body.visible, false);
  cid = null; open = true; const m = posts(b, '/seen').length; seen.tick();
  assert.equal(posts(b, '/seen').length, m);                                        // no conversation yet: nothing
});

// ---- the ⋯ control -----------------------------------------------------------------------------------------------
function control(b) {
  const parts = { '[data-push-state]': el(), '[data-push-on]': el(), '[data-push-test]': el(), '[data-push-off]': el(), '[data-push-note]': el() };
  const root = { hidden: true, dataset: {}, querySelector: (s) => parts[s] || null };
  return { root, parts, c: push.initControl({ root, env: b.env, request: request(b) }) };
}

await check('the control shows each state in plain words', async () => {
  for (const [opts, state] of [[{ ios: true }, 'install'], [{ permission: 'denied' }, 'blocked'], [{ permission: 'default' }, 'off'],
    [{}, 'on'], [{ serverKnows: false }, 'unconfirmed']]) {
    const b = browser(opts), { root, parts, c } = control(b);
    await c.refresh();
    assert.equal(root.hidden, false);
    assert.equal(root.dataset.push, state);
    assert.equal(parts['[data-push-state]'].textContent, push.WORDS[state]);
    assert.equal(parts['[data-push-on]'].hidden, !['off', 'unconfirmed'].includes(state), state);
    assert.equal(parts['[data-push-test]'].hidden, state !== 'on', state);
    assert.equal(parts['[data-push-off]'].hidden, state !== 'on', state);
  }
  assert.match(push.WORDS.install, /Home Screen/);
  assert.match(push.WORDS.install, /Share/);
});

await check('Turn on asks inside the tap, then subscribes; a refusal shows blocked', async () => {
  const b = browser({ permission: 'default' }), { root, parts, c } = control(b);
  await c.refresh();
  await parts['[data-push-on]'].click();
  assert.equal(b.calls.findIndex((x) => x.ask), 0);                               // the question comes first, nothing before it
  assert.equal(root.dataset.push, 'on');
  assert.equal(posts(b, '/subscribe').length, 1);
  const no = browser({ permission: 'default', ask: 'denied' }), ctl = control(no);
  await ctl.c.refresh();
  await ctl.parts['[data-push-on]'].click();
  assert.equal(ctl.root.dataset.push, 'blocked');
  assert.equal(posts(no, '/subscribe').length, 0);
});

await check('Send a test posts /test and says what happened', async () => {
  for (const [outcome, words] of [['sent', push.TEST_WORDS.sent], ['no_devices', push.TEST_WORDS.no_devices],
    ['ceiling', push.TEST_WORDS.ceiling], ['failed', push.TEST_WORDS.failed], ['odd', push.TEST_WORDS.failed]]) {
    const b = browser({ answers: { '/test': [200, { outcome }] } }), { parts, c } = control(b);
    await c.refresh();
    await parts['[data-push-test]'].click();
    assert.equal(posts(b, '/test').length, 1);
    assert.deepEqual(posts(b, '/test')[0].body, {});
    assert.equal(parts['[data-push-note]'].textContent, words);
  }
});

await check('Turn off forgets the device on the server, then in the browser', async () => {
  const b = browser({ existing: 'same' }), { root, parts, c } = control(b);
  await c.refresh();
  await parts['[data-push-off]'].click();
  assert.deepEqual(posts(b, '/unsubscribe')[0].body, { endpoint: ENDPOINT });
  assert.equal(b.sub(), null);
  assert.equal(root.dataset.push, 'turned_off');
  const kept = browser({ existing: 'same', answers: { '/unsubscribe': [503, {}] } }), k = control(kept);
  await k.c.refresh(); await k.parts['[data-push-off]'].click();
  assert.notEqual(kept.sub(), null);                                                // the server still has it: keep both
  assert.equal(k.root.dataset.push, 'failed');
});

await check('nothing runs while the portal has push off; an embedded page only reports', async () => {
  const off = browser({ push: false });
  assert.equal(push.initPhonePush({ partner: 'mc', root: null, csrfToken: () => 't', conversationId: () => 'c-0123456789ab', chatOpen: () => true, env: off.env }), null);
  assert.equal(off.calls.length, 0);
  const framed = browser();
  const r = push.initPhonePush({ partner: 'mc', root: null, csrfToken: () => 't', conversationId: () => 'c-0123456789ab', chatOpen: () => true, env: framed.env, frame: true });
  assert.equal(r.control, null);
  await new Promise((res) => setTimeout(res, 0));
  assert.equal(framed.calls.filter((c) => c.register).length, 0);
  assert.equal(posts(framed, '/seen').length, 1);
  const cos = browser();
  push.initPhonePush({ partner: 'cos', root: null, csrfToken: () => 't', conversationId: () => 'cosc-0123456789abcdef01234567', chatOpen: () => true, env: cos.env });
  assert.equal(posts(cos, '/seen')[0].body.partner, 'chief_of_staff');
});

// ---- the service worker ------------------------------------------------------------------------------------------
function worker() {
  const listeners = {}, shown = [], opened = [], focused = [], navigated = [];
  let windows = [];
  const self = {
    location: { origin: 'https://dev.minimoi.ai' },
    addEventListener(kind, fn) { listeners[kind] = fn; },
    registration: { showNotification: async (title, options) => { shown.push({ title, options }); } },
    clients: { claim: async () => {}, matchAll: async () => windows, openWindow: async (u) => { opened.push(u); } },
    skipWaiting() {},
  };
  vm.runInNewContext(fs.readFileSync(new URL('../../minimoi_portal/push/static/sw.js', import.meta.url), 'utf8'), { self, URL });
  const fire = async (kind, event) => { let p = null; listeners[kind]({ ...event, waitUntil: (x) => { p = x; } }); assert.ok(p, `${kind} uses waitUntil`); await p; };
  return { listeners, shown, opened, focused, navigated, fire, setWindows: (w) => { windows = w; } };
}
const dwp = (notification) => ({ json: () => ({ web_push: 8030, notification }) });

await check('the worker shows every push, name and "New message" only, inside waitUntil', async () => {
  const w = worker();
  assert.equal(w.listeners.fetch, undefined);
  await w.fire('push', { data: dwp({ title: 'Master Craftsman', body: 'New message', navigate: 'https://dev.minimoi.ai/guild-next/guild/build?c=c-0123456789ab', lang: 'en', dir: 'ltr', silent: false }) });
  assert.equal(w.shown[0].title, 'Master Craftsman');
  assert.equal(w.shown[0].options.body, 'New message');
  assert.equal(w.shown[0].options.data.url, 'https://dev.minimoi.ai/guild-next/guild/build?c=c-0123456789ab');
  assert.equal(w.shown[0].options.icon, '/push/icons/icon-192.png');
  await w.fire('push', { data: dwp({ title: 'Chief of Staff', body: 'New message', navigate: 'https://evil.example/x' }) });
  assert.equal(w.shown[1].options.data.url, 'https://dev.minimoi.ai/guild-next/guild/build');       // another site: never
  await w.fire('push', { data: dwp({ navigate: 'javascript:alert(1)' }) });
  assert.equal(w.shown[2].options.data.url, 'https://dev.minimoi.ai/guild-next/guild/build');
  await w.fire('push', { data: { json: () => { throw new Error('not json'); } } });
  await w.fire('push', { data: null });
  assert.deepEqual(w.shown.slice(3).map((s) => [s.title, s.options.body]), [['mini-moi', 'New message'], ['mini-moi', 'New message']]);
});

await check('a tap opens the conversation: focus it, else navigate a window of ours, else open one', async () => {
  const url = 'https://dev.minimoi.ai/app/cos/?c=cosc-0123456789ab';
  const tap = (data) => ({ notification: { data, close() {} } });
  let w = worker();
  await w.fire('notificationclick', tap({ url }));
  assert.deepEqual(w.opened, [url]);
  w = worker();
  const calls = [];
  w.setWindows([{ url: 'https://dev.minimoi.ai/guild-next/guild/build', focus: async () => calls.push('focus'), navigate: async (u) => calls.push(u) }]);
  await w.fire('notificationclick', tap({ url }));
  assert.deepEqual(calls, ['focus', url]);
  assert.deepEqual(w.opened, []);
  w = worker();
  await w.fire('notificationclick', tap({ url: 'https://evil.example/' }));
  assert.deepEqual(w.opened, ['https://dev.minimoi.ai/guild-next/guild/build']);
});

// ---- Chief of Staff's ?c= link -----------------------------------------------------------------------------------
async function linked(href, apiFails = false) {
  const src = fs.readFileSync(new URL('../../domains/cos/static/cos-history-ui.js', import.meta.url), 'utf8');
  const fn = src.slice(src.indexOf('async function openLinked(){'), src.indexOf('  (async()=>{try{await openLinked();'));
  const posted = [], replaced = [];
  const ctx = { URL, device: 'dev-1', state: { textContent: '' }, location: { href },
    history: { state: null, replaceState: (_s, _t, u) => replaced.push(u) },
    api: async (path, body) => { posted.push({ path, body }); if (apiFails) throw new Error('conversation_not_found'); return {}; } };
  vm.runInNewContext(fn + '\nthis.openLinked = openLinked;', ctx);
  await ctx.openLinked();
  return JSON.parse(JSON.stringify({ posted, replaced, state: ctx.state.textContent }));   // out of the vm's realm
}

await check('Chief of Staff: ?c= selects that conversation for this device, then leaves the address bar', async () => {
  let r = await linked('https://dev.minimoi.ai/app/cos/?c=cosc-0123456789ab');
  assert.deepEqual(r.posted, [{ path: 'history/selection', body: { device: 'dev-1', conversation_id: 'cosc-0123456789ab' } }]);
  assert.deepEqual(r.replaced, ['/app/cos/']);
  r = await linked('https://dev.minimoi.ai/app/cos/?c=../../etc&x=1');
  assert.deepEqual(r.posted, []);
  assert.deepEqual(r.replaced, ['/app/cos/?x=1']);
  r = await linked('https://dev.minimoi.ai/app/cos/');
  assert.deepEqual(r.posted, []); assert.deepEqual(r.replaced, []);
  r = await linked('https://dev.minimoi.ai/app/cos/?c=cosc-0123456789ab', true);
  assert.equal(r.state, 'That conversation could not be opened.');               // then the page opens as always
});

console.log(`${checks} phone push front end checks passed (module, service worker, Chief of Staff link); no network.`);
