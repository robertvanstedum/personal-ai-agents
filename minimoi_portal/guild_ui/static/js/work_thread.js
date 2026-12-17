// The thread page: reads what is new every 1.5 s (10 s while the tab is hidden) and adds the owner's notes.
const api = document.body.dataset.api;
const $ = id => document.getElementById(id);
let after = 0;
let names = {};
let pending = null;                       // the note being sent keeps its id until the server confirms it
let timer = null;
let busy = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function line(m) {
  const li = el('li', m.kind === 'system' ? 'system' : (m.author === 'owner' ? 'owner' : ''));
  if (m.kind === 'system') {
    li.textContent = m.body.replace(/^(\S+)/, who => names[who] || who);
    return li;
  }
  const meta = el('div', 'meta');
  meta.append(el('span', 'who', names[m.author] || m.author));
  const what = { request: 'asked for this', note: 'added', ask: `asks ${names[m.target] || m.target}`, answer: `answered ${m.reply_no}` };
  meta.append(` ${what[m.kind] || m.kind} · ${m.no} · ${new Date(m.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`);
  li.append(meta, el('p', 'body', m.body));
  return li;
}

function show(view) {
  $('presence').textContent = view.presence.map(p => `${p.name}: ${p.state}`).join(' · ');
  $('empty').hidden = Boolean(view.thread);
  $('add').hidden = !view.thread || view.thread.state !== 'open';
  if (!view.thread) return;
  names = view.names;
  $('title').textContent = `${view.thread.ref} · ${view.thread.title}`;
  const atEnd = window.innerHeight + window.scrollY >= document.body.scrollHeight - 80;
  for (const m of view.messages) {
    if (m.no <= after) continue;
    $('messages').append(line(m));
    after = m.no;
  }
  $('waiting').replaceChildren(...view.waiting.map(w => el('li', '', `Message ${w.no} to ${w.name}: ${w.state}`)));
  if (atEnd && view.messages.length) window.scrollTo(0, document.body.scrollHeight);
}

async function look() {
  if (busy) return;
  busy = true;
  window.clearTimeout(timer);
  try {
    const r = await fetch(`${api}?after=${after}`, { headers: { Accept: 'application/json' }, cache: 'no-store' });
    if (r.ok) { show(await r.json()); if ($('status').dataset.kind === 'read') $('status').textContent = ''; }
    else { $('status').dataset.kind = 'read'; $('status').textContent = 'The thread could not be read. Trying again.'; }
  } catch {
    $('status').dataset.kind = 'read';
    $('status').textContent = 'Offline. Trying again.';
  } finally {
    busy = false;
    timer = window.setTimeout(look, document.hidden ? 10000 : 1500);
  }
}

$('add').addEventListener('submit', async event => {
  event.preventDefault();
  const text = $('text').value.trim();
  if (!text) return;
  if (!pending || pending.text !== text) pending = { id: crypto.randomUUID(), text };
  const button = $('add').querySelector('button');
  button.disabled = true;
  $('status').dataset.kind = 'write';
  $('status').textContent = 'Adding…';
  try {
    const r = await fetch(api, {
      method: 'POST', body: JSON.stringify(pending),
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': document.body.dataset.csrf, 'X-Record-Mode': 'on_record' },
    });
    if (r.ok) { pending = null; $('text').value = ''; $('status').textContent = ''; look(); }
    else $('status').textContent = (await r.json().catch(() => ({}))).message || 'Not added.';
  } catch {
    $('status').textContent = 'I could not confirm it was added. Press again; it will not be added twice.';
  } finally {
    button.disabled = false;
  }
});

document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); });
look();
