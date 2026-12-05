// Phone notifications (#787), for Master Craftsman and Chief of Staff alike: one code path, so the twins cannot drift.
// The portal holds the key and the devices (/push/v1/*); this page only:
//   * re-syncs this device on every open (contract: _working/787-build-report-2026-12-04.md): a stable device id kept
//     in this browser, getSubscription(), a new subscription only when there is none (or it was made with another key),
//     then always POST /subscribe, and the server's device_ids must hold the first 16 hex of SHA-256(endpoint);
//   * reports the open, visible chat every 30 s (POST /seen visible:true) and visible:false when it is hidden or closed,
//     so no notification goes out for a chat the owner is reading;
//   * shows the small control in the shared ⋯ menu: on, off, blocked, or "add to Home Screen first" (iPhone push works
//     only inside the installed Home Screen app), with Turn on, Send a test and Turn off.
// Nothing here runs unless the portal marked the page <meta name="minimoi-push" content="on"> (MINIMOI_PUSH=on).
// URLs are kept in variables, never written as a literal path inside a fetch call: Chief of Staff's page passes through
// the portal's proxy, which prefixes such a literal with /app/cos.

const API = '/push/v1';
const WORKER = '/sw.js';
const DEVICE_KEY = 'minimoi-push-device';
const EVERY_MS = 30000;
const SEEN_ID = /^[A-Za-z0-9._:/-]{1,128}$/;
export const PARTNERS = { mc: 'master_craftsman', cos: 'chief_of_staff' };

export const WORDS = {
  checking: 'Checking notifications…',
  on: 'Notifications are on for this device.',
  off: 'Notifications are off on this device.',
  blocked: 'Notifications are blocked for mini-moi in this browser. To allow them, open this site’s settings from the icon beside the address, allow Notifications, then reload the page.',
  install: 'On iPhone, notifications work only in the mini-moi app on your Home Screen. In Safari, tap Share, then Add to Home Screen, and open mini-moi from there.',
  readd: 'This Home Screen icon cannot show notifications. Delete it, then in Safari tap Share, then Add to Home Screen, keep Open as Web App on, and open mini-moi from the new icon.',
  unsupported: 'This browser cannot show notifications from mini-moi.',
  unconfirmed: 'This device asked for notifications, but the server has not confirmed it yet. Try again.',
  not_set_up: 'Notifications are not set up on this server yet.',
  failed: 'Notifications could not be turned on. Try again.',
  turned_off: 'Notifications are off on this device.',
};
// Where the owner turns a block off differs by platform; WORDS.blocked is the desktop browser's.
export const BLOCKED_WORDS = {
  ios: 'Notifications are blocked for mini-moi. To allow them, open Settings, then Notifications, then mini-moi.',
  android: 'Notifications are blocked for mini-moi. To allow them, tap the icon beside the address, then Permissions, and allow Notifications.',
  mac_app: 'Notifications are blocked for mini-moi. To allow them, open System Settings, then Notifications, then mini-moi.',
  mac_safari: 'Notifications are blocked for mini-moi. To allow them, open Safari, then Settings, then Websites, then Notifications, and allow this site.',
  desktop: WORDS.blocked,
};
export function blockedWords(env) {
  const nav = env.navigator || {}, ua = String(nav.userAgent || '');
  if (isIOS(nav)) return BLOCKED_WORDS.ios;
  if (/Android/.test(ua)) return BLOCKED_WORDS.android;
  const safari = /Macintosh/.test(ua) && /Safari\//.test(ua) && !/Chrome|Chromium|CriOS|Edg|Firefox|OPR/.test(ua);
  if (safari) return standalone(env) ? BLOCKED_WORDS.mac_app : BLOCKED_WORDS.mac_safari;
  return BLOCKED_WORDS.desktop;
}

export const TEST_WORDS = {
  sending: 'Sending a test…',
  sent: 'Test sent. It should arrive in a few seconds.',
  no_devices: 'No device is signed up yet. Turn on notifications first.',
  ceiling: 'Today’s limit of notifications is reached. The test was not sent.',
  failed: 'The test could not be sent.',
};

export function enabled(doc = globalThis.document) {
  const meta = doc && doc.querySelector && doc.querySelector('meta[name="minimoi-push"]');
  return Boolean(meta && meta.getAttribute('content') === 'on');
}

export function supported(env) {
  return Boolean(env.navigator && env.navigator.serviceWorker && env.PushManager && env.Notification);
}

// iPhone and iPad (iPadOS reports itself as a Mac with touch).
export function isIOS(nav) {
  if (!nav) return false;
  const ua = String(nav.userAgent || '');
  return /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && Number(nav.maxTouchPoints || 0) > 1);
}

export function standalone(env) {
  try {
    if (env.navigator && env.navigator.standalone === true) return true;
    return Boolean(env.matchMedia && env.matchMedia('(display-mode: standalone)').matches);
  } catch (e) { return false; }
}

export function deviceId(env) {
  const make = () => {
    const bytes = new Uint8Array(16);
    env.crypto.getRandomValues(bytes);
    return 'd' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  };
  try {
    const kept = env.localStorage.getItem(DEVICE_KEY);
    if (kept && /^[A-Za-z0-9_-]{8,64}$/.test(kept)) return kept;
    const made = make();
    env.localStorage.setItem(DEVICE_KEY, made);
    return made;
  } catch (e) {
    return null;                     // no storage: the server would keep a new entry on every open, so do not subscribe
  }
}

export async function shortHash(env, endpoint) {
  const digest = await env.crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
}

export function keyBytes(base64url) {
  const padded = (base64url + '='.repeat((4 - (base64url.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(padded);
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

function sameKey(subscription, wanted) {
  const have = subscription && subscription.options && subscription.options.applicationServerKey;
  if (!have) return true;            // the browser does not say: keep it, the server confirms it below
  const bytes = new Uint8Array(have);
  return bytes.length === wanted.length && bytes.every((b, i) => b === wanted[i]);
}

// The page's own fetch: same origin, JSON, the page's CSRF token on writes.
export function requester(env, csrfToken) {
  return async function request(method, path, body, { keepalive = false } = {}) {
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      const token = csrfToken();
      if (token) headers['X-CSRF-Token'] = token;
    }
    try {
      const r = await env.fetch(API + path, { method, headers, credentials: 'same-origin', cache: 'no-store', keepalive,
        body: body == null ? undefined : JSON.stringify(body) });
      let data = {};
      try { data = await r.json(); } catch (e) { data = {}; }
      return { ok: r.ok, status: r.status, body: data || {} };
    } catch (e) {
      return { ok: false, status: 0, body: {} };
    }
  };
}

// The device's state without asking anything: unsupported, install, blocked, off, or granted (re-sync decides on/off).
// An iPhone Home Screen icon that opens full screen but offers no push (an old icon, or an iOS before 16.4) is 'readd':
// the owner deletes it and adds mini-moi again. An icon that does offer push needs no re-add: the service worker
// registers here at run time and permission is asked from the tap.
export function localState(env) {
  const ios = isIOS(env.navigator);
  if (ios && !standalone(env)) return 'install';
  if (!supported(env)) return ios ? 'readd' : 'unsupported';
  const permission = env.Notification.permission;
  if (permission === 'denied') return 'blocked';
  if (permission !== 'granted') return 'off';
  return 'granted';
}

async function registration(env) {
  const sw = env.navigator.serviceWorker;
  await sw.register(WORKER, { scope: '/' });
  return sw.ready;
}

// The contract's re-sync. Returns 'on', 'off', 'unconfirmed', 'not_set_up' or 'failed'; never throws.
export async function resync(env, request, { create = false } = {}) {
  try {
    const device = deviceId(env);
    if (!device) return 'failed';
    const reg = await registration(env);
    let sub = await reg.pushManager.getSubscription();
    let key = null;
    if (!sub || create) {
      const k = await request('GET', '/key');
      if (!k.ok || !k.body.public_key) return 'not_set_up';
      key = keyBytes(k.body.public_key);
    }
    if (sub && key && !sameKey(sub, key)) {
      try { await sub.unsubscribe(); } catch (e) { /* replaced below */ }
      sub = null;
    }
    if (!sub) {
      if (!key) {
        const k = await request('GET', '/key');
        if (!k.ok || !k.body.public_key) return 'not_set_up';
        key = keyBytes(k.body.public_key);
      }
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    }
    const json = typeof sub.toJSON === 'function' ? sub.toJSON() : sub;
    const saved = await request('POST', '/subscribe', { subscription: json, device });
    if (!saved.ok) return saved.status === 503 ? 'not_set_up' : 'unconfirmed';
    const status = await request('GET', '/status');
    if (!status.ok) return 'unconfirmed';
    const mine = await shortHash(env, sub.endpoint);
    return (status.body.device_ids || []).includes(mine) ? 'on' : 'unconfirmed';
  } catch (e) {
    return 'failed';
  }
}

// Turn off on this device: forget it on the server, then drop the browser's subscription.
export async function turnOff(env, request) {
  const device = deviceId(env);
  try {
    const reg = await env.navigator.serviceWorker.getRegistration('/');
    const sub = reg && await reg.pushManager.getSubscription();
    const gone = await request('POST', '/unsubscribe', sub ? { endpoint: sub.endpoint } : { device });
    if (!gone.ok) return 'failed';                  // the server still knows it: keep the browser's side as well
    if (sub) await sub.unsubscribe();
    return 'off';
  } catch (e) {
    return 'failed';
  }
}

// The "this chat is open and visible" report. chatOpen() and conversationId() are the page's own. While the chat stays
// open and visible, visible:true goes out once every 30 s (the server trusts it for 45 s); when it stops (hidden,
// closed, another conversation, the page going away), visible:false goes out at once, so a reply that lands then still
// reaches the phone. tick() may be called as often as the page likes (its own events, a re-render, a page that flips
// between shown and hidden): the report keeps its own pace. visible:true goes out at most once per 30 s for one
// conversation and at most once per 5 s across a switch; visible:false only follows a visible:true. A re-show inside
// those windows waits for the window to end, at most a few seconds in which a notification may still arrive.
const SWITCH_MS = 5000;
const REPORTS = new WeakMap();                      // env → partner → the running report: a second start replaces it
export function startSeenReport({ partner, conversationId, chatOpen, request, env, every = EVERY_MS, clock = () => Date.now() }) {
  const running = REPORTS.get(env) || {};
  REPORTS.set(env, running);
  if (running[partner]) running[partner].stop();
  const doc = env.document;
  let reported = null;                              // the conversation the server was last told is visible, until told not
  let lastId = null, lastAt = -Infinity;            // the last visible:true
  let later = null, stopped = false;
  const want = () => {
    if (!doc || doc.visibilityState !== 'visible') return null;
    let open = false;
    try { open = Boolean(chatOpen()); } catch (e) { open = false; }
    if (!open) return null;
    const id = conversationId();
    return typeof id === 'string' && SEEN_ID.test(id) ? id : null;
  };
  const send = (id, visible) => request('POST', '/seen', { partner, conversation_id: id, visible }, { keepalive: !visible });
  const wait = () => { if (later !== null) { env.clearTimeout(later); later = null; } };
  function settle(beat) {
    if (stopped) return;
    wait();
    const id = want(), t = clock();
    if (reported && reported !== id) { send(reported, false); reported = null; }
    if (!id) return;
    if (reported === id) {
      if (beat && t - lastAt >= every / 2) { send(id, true); lastAt = t; }
      return;
    }
    const due = lastAt + (id === lastId ? every : SWITCH_MS) - t;
    if (due > 0) { later = env.setTimeout(() => { later = null; settle(false); }, due); return; }
    send(id, true);
    reported = lastId = id; lastAt = t;
  }
  function hide() {
    wait();
    if (reported) send(reported, false);
    reported = null;
  }
  const tick = () => settle(false);
  const timer = env.setInterval(() => settle(true), every);
  doc.addEventListener('visibilitychange', tick);
  if (env.addEventListener) env.addEventListener('pagehide', () => { if (!stopped) hide(); });
  const report = { tick, hide, stop() { if (stopped) return; env.clearInterval(timer); hide(); stopped = true; if (running[partner] === report) delete running[partner]; } };
  running[partner] = report;
  tick();
  return report;
}

// The ⋯ menu control: [data-push-control] holds [data-push-state], [data-push-on], [data-push-test], [data-push-off].
export function initControl({ root, env, request }) {
  if (!root) return null;
  const q = (s) => root.querySelector(s);
  const text = q('[data-push-state]'), on = q('[data-push-on]'), test = q('[data-push-test]'), off = q('[data-push-off]');
  const note = q('[data-push-note]');
  if (!text || !on || !test || !off) return null;
  let state = 'checking', busy = false;
  const say = (el, words) => { if (!el) return; el.textContent = words || ''; el.hidden = !words; };
  function paint(next) {
    state = next;
    root.hidden = false;
    root.dataset.push = state;                          // data-push, not data-push-state: that names the words
    say(text, state === 'blocked' ? blockedWords(env) : WORDS[state] || WORDS.failed);
    on.hidden = !['off', 'unconfirmed', 'failed', 'turned_off'].includes(state);
    on.textContent = state === 'unconfirmed' || state === 'failed' ? 'Try again' : 'Turn on notifications';
    test.hidden = state !== 'on';
    off.hidden = state !== 'on';
    for (const b of [on, test, off]) b.disabled = busy;
  }
  async function refresh() {
    const local = localState(env);
    if (local !== 'granted') { paint(local); return state; }
    paint('checking');
    paint(await resync(env, request));
    return state;
  }
  on.addEventListener('click', async () => {
    if (busy) return;
    busy = true; say(note, '');
    try {
      // Asked inside the tap: iPhone shows the question only for a tap.
      const answer = await env.Notification.requestPermission();
      if (answer !== 'granted') { busy = false; paint(answer === 'denied' ? 'blocked' : 'off'); return; }
      paint('checking');
      const next = await resync(env, request, { create: true });
      busy = false; paint(next);
    } catch (e) { busy = false; paint('failed'); }
  });
  test.addEventListener('click', async () => {
    if (busy) return;
    busy = true; paint(state); say(note, TEST_WORDS.sending);
    const r = await request('POST', '/test', {});
    busy = false; paint(state);
    const outcome = r.ok ? r.body.outcome : 'failed';
    say(note, TEST_WORDS[outcome] || TEST_WORDS.failed);
  });
  off.addEventListener('click', async () => {
    if (busy) return;
    busy = true; paint(state); say(note, '');
    const next = await turnOff(env, request);
    busy = false; paint(next === 'off' ? 'turned_off' : 'failed');
  });
  return { refresh, paint, state: () => state };
}

// One call per page. partner: 'mc' or 'cos'. Returns null when push is off here.
export function initPhonePush({ partner, root, csrfToken, conversationId, chatOpen, env = globalThis, frame = false }) {
  if (!enabled(env.document) || !PARTNERS[partner]) return null;
  const request = requester(env, csrfToken);
  // An embedded page (Master Craftsman inside Chief of Staff's page) only reports what is visible; the top page owns
  // the device's subscription and the control.
  const seen = startSeenReport({ partner: PARTNERS[partner], conversationId, chatOpen, request, env });
  if (frame) return { seen, control: null };
  const control = initControl({ root, env, request });
  if (control) control.refresh();
  else if (localState(env) === 'granted') resync(env, request);
  return { seen, control };
}
