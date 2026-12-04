// mini-moi service worker (#787): push only. No fetch handler and no cache, so the signed-in, proxied pages are never
// served stale. Every push shows a notification inside event.waitUntil, so Safari never counts a silent push (it
// revokes a subscription after a few). The message is Declarative Web Push JSON:
//   {"web_push": 8030, "notification": {"title", "body", "navigate", "lang", "dir", "silent", "app_badge"?}}
// A tap opens "navigate" (a URL on this site only). Minimal on purpose: the front end replaces this file.
const FALLBACK = '/guild-next/guild/build';

function onThisSite(value) {
  try {
    const url = new URL(value, self.location.origin);
    return url.origin === self.location.origin ? url.href : null;
  } catch (_) {
    return null;
  }
}

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  let note = {};
  try {
    const message = event.data ? event.data.json() : {};
    note = (message && typeof message.notification === 'object' && message.notification) || {};
  } catch (_) {
    note = {};
  }
  const title = (typeof note.title === 'string' && note.title) || 'mini-moi';
  const body = (typeof note.body === 'string' && note.body) || 'New message';
  const url = onThisSite(note.navigate) || new URL(FALLBACK, self.location.origin).href;
  event.waitUntil(self.registration.showNotification(title, { body, lang: 'en', data: { url } }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const url = onThisSite(event.notification.data && event.notification.data.url)
    || new URL(FALLBACK, self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if (client.url.startsWith(self.location.origin) && 'navigate' in client) {
        try {
          await client.focus();
          await client.navigate(url);
          return;
        } catch (_) {
          break;
        }
      }
    }
    await self.clients.openWindow(url);
  })());
});
