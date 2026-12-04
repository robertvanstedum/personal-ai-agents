// mini-moi service worker (#787): push only. There is no fetch handler and no cache, so the signed-in, proxied pages
// are never served stale and nothing about them is kept on the device.
//
// The message is Declarative Web Push JSON (the portal's core/push/sender.py):
//   {"web_push": 8030, "notification": {"title", "body", "navigate", "lang", "dir", "silent"}}
// iPhone (iOS 18.4 and later) shows it by itself; everywhere else this worker shows the same notification. Every push is
// shown inside event.waitUntil, so Safari never counts a silent push (it drops a subscription after a few).
// The lock screen shows only the partner's name and "New message"; the message text is never in a push.
// A tap opens "navigate", only when it is on this site; anything else opens the Shop floor.
const FALLBACK = '/guild-next/guild/build';
const ICON = '/push/icons/icon-192.png';
const BADGE = '/push/icons/badge-96.png';

function onThisSite(value) {
  if (typeof value !== 'string' || !value) return null;
  try {
    const url = new URL(value, self.location.origin);
    return url.origin === self.location.origin && (url.protocol === 'https:' || url.protocol === 'http:') ? url.href : null;
  } catch (_) {
    return null;
  }
}

function text(value, fallback, max) {
  return typeof value === 'string' && value.trim() ? value.trim().slice(0, max) : fallback;
}

// The notification to show for one push message; any malformed part falls back to a plain "New message".
function noteFor(data) {
  let message = null;
  try {
    message = data ? data.json() : null;
  } catch (_) {
    message = null;
  }
  const note = (message && typeof message.notification === 'object' && message.notification) || {};
  const url = onThisSite(note.navigate) || new URL(FALLBACK, self.location.origin).href;
  return {
    title: text(note.title, 'mini-moi', 60),
    options: {
      body: text(note.body, 'New message', 120),
      lang: text(note.lang, 'en', 16),
      dir: ['ltr', 'rtl', 'auto'].includes(note.dir) ? note.dir : 'auto',
      silent: note.silent === true,
      icon: ICON,
      badge: BADGE,
      data: { url },
    },
  };
}

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  const { title, options } = noteFor(event.data);
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const url = onThisSite(event.notification.data && event.notification.data.url)
    || new URL(FALLBACK, self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if (client.url === url && 'focus' in client) {
        await client.focus();
        return;
      }
    }
    for (const client of windows) {
      if (client.url.startsWith(self.location.origin + '/') && 'navigate' in client) {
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
