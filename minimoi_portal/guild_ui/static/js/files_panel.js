// "Files from Master Craftsman" in the chat's Files panel (issue 951), the twin of Chief of Staff's "Files from CoS".
// The panel itself (the header's Files button, opening, Close, Escape, focus) is the rail in floorlayout.js. This fills
// its first section. A list that could not be read is shown as that, and the button then says "?": never "no files".
import { $, $$, el } from './dom.js';
import { apiGet } from './api.js';
import { syncFiles } from './floorlayout.js';

let page;
let asked = 0;          // only the newest answer is drawn
let drawn = null;       // an unchanged list is left alone, so a refresh never takes the focus off a link
let timer = null;

const size = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`);

function row(f) {
  const li = el('li', { class: 'fc-saved' });
  li.append(el('a', { href: `${page.urls.api}${f.path}`, download: f.name }, f.name),
    el('span', { class: 'small' }, `${size(f.bytes)} · ${f.modified.replace('T', ' ').slice(0, 16)} UTC`));
  return li;
}

function draw(state, files, words) {
  const key = JSON.stringify([state, files, words]);
  if (key === drawn) return;
  drawn = key;
  const note = $('[data-saved-files-note]');
  note.textContent = words;
  note.hidden = !words;
  $('[data-saved-files]').replaceChildren(...files.map(row));
  const section = $('[data-saved-files-sec]');
  section.dataset.state = state;
  section.hidden = state === 'ok' && !files.length;
  syncFiles();
}

async function load() {
  asked += 1;
  const mine = asked;
  const r = await apiGet(`/conversations/${encodeURIComponent(page.conversation.id)}/files`);
  if (mine !== asked) return;
  if (r.ok && Array.isArray(r.body.files)) draw('ok', r.body.files, r.body.more ? `The latest ${r.body.files.length} are shown.` : '');
  else draw('unknown', [], (r.status !== 0 && r.body.message) || 'Could not load the list.');
}

export function initFilesPanel(p) {
  page = p;
  if (page.page !== 'floor' || !page.conversation || !$('[data-saved-files-sec]')) return;     // beside Chief of Staff there is no Files button
  const soon = () => { window.clearTimeout(timer); timer = window.setTimeout(load, 600); };
  document.addEventListener('guild:answer-arrived', soon);                                   // a file may have been saved in this answer
  const thread = $('[data-mc-thread]');
  if (thread) new MutationObserver(soon).observe(thread, { childList: true });               // or in one that arrived from elsewhere
  for (const b of $$('[data-rail-toggle]')) b.addEventListener('click', () => { if (document.body.dataset.rail === 'open') load(); });
  load();
}
