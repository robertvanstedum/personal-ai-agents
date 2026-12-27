// The owner's Actions page (specs/action-log.md). It holds no rows of its own: every list and every change is one
// request to the portal, which passes it to the task service signed for the signed-in owner. "Saved" is shown only
// from the server's answer; when no answer comes, the page says the outcome is not known and never shows an empty list.
import { apiGet, apiPost, recordMode } from './api.js';
import { $, $$, el, toast } from './dom.js';
import { newKey } from './actions.js';

const NAMES = { owner: 'You', mc: 'MC', cos: 'CoS' };
const name = (id) => NAMES[id] || id;
const names = (ids) => ids.map(name).join(', ');
const state = { view: 'all', agent: '', type: '', closed: false, query: '', items: [], next: null, open: null };

function query(offset) {
  const q = new URLSearchParams({ view: state.view, open_only: state.closed ? '0' : '1', offset: String(offset) });
  if (state.agent) q.set('agent', state.agent);
  if (state.type) q.set('type', state.type);
  if (state.query) q.set('query', state.query);
  return `/action-log?${q}`;
}

async function load(root, more = false) {
  const status = $('[data-al-status]', root);
  const r = await apiGet(query(more ? state.next : 0));
  if (!r.ok) { status.textContent = (r.body && r.body.message) || 'The Action Log could not be read. Try Refresh.'; return; }
  state.items = more ? state.items.concat(r.body.items) : r.body.items;
  state.next = r.body.next_offset;
  const n = r.body.total;
  const what = state.closed ? 'open and closed' : 'open';
  status.textContent = state.view === 'daily'
    ? (n ? `${n} ${n === 1 ? 'needs' : 'need'} you or ${n === 1 ? 'is' : 'are'} picked for today.` : 'Nothing needs you today.')
    : (n ? `${n} ${what}.` : `Nothing ${what}.`);
  agents(root, r.body.agents || []);
  draw(root);
}

function agents(root, ids) {
  const select = $('[data-al-agent]', root);
  const list = $('#al-agents', root);
  for (const id of ids) {
    if (!$$('option', select).some((o) => o.value === id)) select.append(el('option', { value: id }, name(id)));
    if (!$$('option', list).some((o) => o.value === id)) list.append(el('option', { value: id }));
  }
  for (const id of ['mc', 'cos']) if (!$$('option', select).some((o) => o.value === id)) select.append(el('option', { value: id }, name(id)));
}

function draw(root) {
  const list = $('[data-al-list]', root);
  list.replaceChildren(...state.items.map((a) => {
    const closed = a.status === 'done' || a.status === 'cancelled';
    const row = el('button', { type: 'button', class: `al-row${closed ? ' is-closed' : ''}`, 'data-al-open': a.id });
    row.append(el('span', {}, a.type === 'note' ? 'Note' : `P${a.priority}`), el('span', { class: 'al-title' }, a.title),
      el('span', { class: 'al-meta' }, [name(a.party), a.status, a.due ? `due ${a.due}` : '',
        closed ? '' : `next: ${name(a.next_move)}`, a.owner_picked ? 'picked' : ''].filter(Boolean).join(' · ')));
    return row;
  }));
  $('[data-al-more]', root).hidden = state.next == null;
}

async function send(operation, args, key) {
  const r = await apiPost('/action-log', { operation, arguments: args, idempotency_key: key, record_mode: recordMode() });
  if (!r.ok) toast((r.body && r.body.message) || 'That could not be saved. Nothing was changed.');
  return r.ok ? r.body.action : null;
}

async function open(root, id) {
  const panel = $('[data-al-detail]', root);
  const r = await apiGet(`/action-log/${encodeURIComponent(id)}`);
  if (!r.ok) { toast((r.body && r.body.message) || 'That action could not be read.'); return; }
  state.open = id;
  detail(root, panel, r.body);
  panel.hidden = false;
  panel.scrollIntoView({ block: 'nearest' });
}

function field(label, control) { const l = el('label', {}, label); l.append(control); return l; }
function pick(options, value) {
  const s = el('select');
  for (const [v, text] of options) s.append(el('option', { value: v, selected: v === value }, text));
  return s;
}

function detail(root, panel, data) {
  const a = data.action;
  const closed = a.status === 'done' || a.status === 'cancelled';
  let key = newKey();                      // one key per opened form: a second click sends the same change, not another
  const act = async (operation, args) => {
    const saved = await send(operation, { id: a.id, revision: a.revision, ...args }, key);
    if (saved) { toast('Saved.'); await load(root); await open(root, a.id); }
  };
  const dl = el('dl');
  const add = (k, v) => { dl.append(el('dt', {}, k), el('dd', {}, v)); };
  add('With', name(a.party)); add('Status', closed ? `${a.status} (${(a.closed_at || '').slice(0, 10)})` : a.status);
  add('Who can see it', names(a.visible_to)); add('Accountable', names(a.accountable));
  add('Can work on it', names(a.workers)); add('Can close it', names(a.closers));
  if (a.due) add('Due', a.due_timezone && a.due_timezone !== 'UTC' ? `${a.due} (${a.due_timezone})` : a.due);
  if (a.thread_ref) add('Work thread', a.thread_ref);
  add('Id', a.id);
  panel.replaceChildren(el('h2', {}, a.title), dl);

  for (const c of data.comments || []) {
    const box = el('div', { class: 'al-comment' }, c.text);
    box.prepend(el('small', {}, `${name(c.author)} · ${(c.at || '').slice(0, 16).replace('T', ' ')} UTC`));
    panel.append(box);
  }
  if (closed) {
    const reopen = el('button', { type: 'button' }, 'Reopen');
    reopen.addEventListener('click', () => act('reopen', {}));
    panel.append(reopen);
    return;
  }
  const edit = el('div', { class: 'al-edit' });
  const status = pick([['open', 'Open'], ['doing', 'Working'], ['waiting', 'Waiting']], a.status);
  const priority = pick([['1', 'P1 · High'], ['2', 'P2'], ['3', 'P3 · Low']], String(a.priority));
  const next = pick(a.visible_to.map((id) => [id, name(id)]), a.next_move);
  const due = el('input', { type: 'date', value: a.due || '' });
  const save = el('button', { type: 'button' }, 'Save');
  save.addEventListener('click', () => act('update', { status: status.value, priority: Number(priority.value),
    next_move: next.value, due: due.value || null }));
  const picked = el('button', { type: 'button' }, a.owner_picked ? 'Remove from Daily' : 'Add to Daily');
  picked.addEventListener('click', () => act('pick', { picked: !a.owner_picked }));
  const done = el('button', { type: 'button' }, 'Close as done');
  done.addEventListener('click', () => act('close', { outcome: 'done' }));
  const cancel = el('button', { type: 'button' }, 'Cancel it');
  cancel.addEventListener('click', () => act('close', { outcome: 'cancelled' }));
  edit.append(field('Status', status), field('Priority', priority), field('Next move', next), field('Due', due), save, picked, done, cancel);
  panel.append(edit);

  const text = el('textarea', { 'aria-label': 'Add a comment', placeholder: 'Add a comment', maxlength: 4000 });
  const say = el('button', { type: 'button' }, 'Comment');
  say.addEventListener('click', () => { if (text.value.trim()) act('comment', { text: text.value.trim() }); });
  panel.append(text, say);

  // Who can see, answer for, work on and close it: the owner's alone to change. Agent ids, separated by commas.
  const who = el('div', { class: 'al-edit al-who' });
  const inputs = {};
  for (const [k, label] of [['visible_to', 'Who can see it'], ['accountable', 'Accountable'], ['workers', 'Can work on it'], ['closers', 'Can close it']]) {
    inputs[k] = el('input', { value: a[k].join(', '), 'aria-label': label });
    who.append(field(label, inputs[k]));
  }
  const share = el('button', { type: 'button' }, 'Change who');
  share.addEventListener('click', () => {
    const lists = {};
    for (const [k, input] of Object.entries(inputs)) lists[k] = input.value.split(',').map((x) => x.trim()).filter(Boolean);
    act('share', lists);
  });
  who.append(share);
  panel.append(who);
}

// Binds the page and loads the list. Returns { refresh }: read the list again and leave an open action as it is.
export function initActionLog() {
  const root = $('[data-al]');
  if (!root) return null;
  state.agent = $('[data-al-agent]', root).value;          // the page may open on one agent's actions
  const reload = () => { $('[data-al-detail]', root).hidden = true; return load(root); };
  $('[data-al-refresh]', root).addEventListener('click', reload);
  $('[data-al-more]', root).addEventListener('click', () => load(root, true));
  for (const b of $$('[data-al-view]', root)) {
    b.addEventListener('click', () => {
      state.view = b.dataset.alView;
      for (const o of $$('[data-al-view]', root)) o.setAttribute('aria-pressed', String(o === b));
      reload();
    });
  }
  $('[data-al-agent]', root).addEventListener('change', (e) => { state.agent = e.target.value; reload(); });
  $('[data-al-type]', root).addEventListener('change', (e) => { state.type = e.target.value; reload(); });
  $('[data-al-closed]', root).addEventListener('change', (e) => { state.closed = e.target.checked; reload(); });
  let timer = null;
  $('[data-al-search]', root).addEventListener('input', (e) => {
    clearTimeout(timer);
    timer = setTimeout(() => { state.query = e.target.value.trim(); reload(); }, 300);
  });
  $('[data-al-list]', root).addEventListener('click', (e) => {
    const row = e.target.closest('[data-al-open]');
    if (row) open(root, row.dataset.alOpen);
  });
  const form = $('[data-al-new]', root);
  let key = newKey();
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = new FormData(form);
    const args = { title: String(f.get('title')).trim(), party: String(f.get('party')).trim(), type: String(f.get('type')) };
    if (f.get('due')) args.due = String(f.get('due'));
    const saved = await send('open', args, key);
    if (saved) { key = newKey(); form.querySelector('[name=title]').value = ''; form.querySelector('[name=due]').value = ''; toast('Saved.'); reload(); }
  });
  load(root);
  return { refresh: () => load(root) };
}
