// Rooms (Guild 1.1 slice 4, spec §6): group chat on Records, through the dev
// bridge at /app/records/api/, signed in with mini-moi and nothing else. This
// page never holds a Records credential. Three different problems are never
// confused: the mini-moi session ended (Sign in to mini-moi), no Rooms access
// (ask the owner), Rooms unavailable or not set up (a connection problem,
// never a sign-in prompt); the draft stays in this tab. Records' own actor and grant checks
// decide every action; a paused room refuses writes (409) and says so. Agent
// messages carry their Records actor and an "agent" label; no live presence
// is implied. Take to a Room shares a kept, on-the-record Chat note by id
// only: the Guild API answers with the stored note, and only that is sent.
// No model call here. Rooms R1 (docs/specs/minimoi-connected-work/ROOMS_R1.md):
// Master Craftsman answers in the room through the Rooms worker; this page
// shows the meeting from Records (/turns): who is here or reachable, what MC
// is doing, and what Robert can do next (Retry, Continue without, End).
import { $, $$, el, announce } from './dom.js';
import { apiGet, apiPost, recordMode } from './api.js';
import { live, onChange, setOff } from './state.js';
import { newKey } from './actions.js';

let cfg;
let roomSidebar;
let page;
let rooms = [];
let listPage = 0;
let archiveView = new URLSearchParams(window.location.search).get("view") === "archived" ? "archived" : "active";
let listGeneration = 0;
let archiveSnapshot = null;
const ROOMS_PER_PAGE = 10;
let room = null;              // the open room, as Records answers it
let current = null;           // its id
let signedOut = false;
let takeNote = null;          // { id, text, ... } from the Guild API
let poll = null;
let meeting = null;           // Records' /turns view: participants, turns, routing notes (Rooms R1)
let createdMeeting = null;
let creatingMeeting = false;
let cards = [];               // teammate cards (owner)
const targets = new Set();    // recipients for the next message
let recipientFilter = '';
let fast = null;              // the quick poll while a turn is in flight
let here = null;              // the presence heartbeat
let pendingAct = null;        // 'paused' or 'closed', waiting for its note
const dismissed = new Set();  // turns Robert chose to continue without
const skippedRecipients = new Set();
let requireRecipient = false; // Continue without must not fall back to the same facilitator
let meetingStale = false;
let meetingReadGeneration = 0, roomReadGeneration = 0;
let meetingAppliedRead = 0, roomAppliedRead = 0;
let meetingConnectionMessage = 'Connection interrupted — checking again. Agent status may be out of date; your draft is kept.';
const participationPending = new Set();
const ACTIVE = ['queued', 'claimed', 'running', 'recovering', 'cancel_requested'];
const keys = new Map();
const sendingRooms = new Set();
const expandedLearning = new Set(); // presentation only, retained across room refreshes
const IMAGE = /\.(png|jpe?g|gif|webp)$/i;
const TEXT = /\.(txt|md|csv|json)$/i;

function bodyParagraph(text) {
  const p = el('p', {class:'rm-body'});
  // Match whole URL tokens so a foreign origin cannot become a local link by suffix.
  const links = /https?:\/\/[^\s<>"']+|\/[^\s<>"']+/g;
  const floor = page?.urls?.floor;
  const matches = [...text.matchAll(links)].map(match => {
    match[0] = match[0].replace(/[.,;!)\]]*$/, '');
    return match;
  }).filter(match => {
    const value = match[0];
    if (/^https:\/\/github\.com\/robertvanstedum\/personal-ai-agents\/issues\/\d+$/.test(value)) return true;
    if (!floor) return false;
    try {
      const url = new URL(value, window.location.origin);
      const expected = new URL(floor, window.location.origin);
      return url.origin === window.location.origin && url.pathname === expected.pathname &&
        /^\?c=[A-Za-z0-9_-]+$/.test(url.search) && !url.hash && !url.username && !url.password;
    } catch { return false; }
  });
  if (!matches.length) return el('p', {class:'rm-body'}, text);
  let offset = 0;
  for (const match of matches) {
    p.append(document.createTextNode(text.slice(offset, match.index)));
    p.append(el('a', {href:match[0], rel:'noopener noreferrer'}, match[0].includes('github.com/') ? match[0] : 'Open Craft request and approval'));
    offset = match.index + match[0].length;
  }
  p.append(document.createTextNode(text.slice(offset)));
  return p;
}

function h(tag, attrs, ...kids) { const n = el(tag, attrs); n.append(...kids); return n; }
function keyFor(name) { if (!keys.has(name)) keys.set(name, newKey()); return keys.get(name); }
const store = {
  get(k) { try { return window.sessionStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { if (v) window.sessionStorage.setItem(k, v); else window.sessionStorage.removeItem(k); } catch (e) { /* the draft then lives in the page only */ } },
};
const recoveryKey = () => `${page.storage_ns}.rooms.recovery.${current}`;
function saveRecovery() {
  store.set(recoveryKey(), JSON.stringify({ targets: [...targets], dismissed: [...dismissed], skipped: [...skippedRecipients], requireRecipient }));
}
function restoreRecovery() {
  targets.clear(); dismissed.clear(); skippedRecipients.clear(); requireRecipient = false;
  try {
    const saved = JSON.parse(store.get(recoveryKey()) || 'null');
    if (!saved || !Array.isArray(saved.targets) || !Array.isArray(saved.dismissed)) return;
    saved.targets.filter(x => typeof x === 'string').forEach(x => targets.add(x));
    saved.dismissed.filter(x => typeof x === 'string').forEach(x => dismissed.add(x));
    (Array.isArray(saved.skipped) ? saved.skipped : []).filter(x => typeof x === 'string').forEach(x => skippedRecipients.add(x));
    requireRecipient = saved.requireRecipient === true;
  } catch (_) { /* Malformed device state never changes the meeting record. */ }
}
const draftKey = () => `${page.storage_ns}.rooms.draft.${current || 'none'}`;
const signedOutDraftKey = () => `${page.storage_ns}.rooms.draft.none`;
const when = (iso) => { const t = Date.parse(iso); return Number.isNaN(t) ? '' : new Date(t).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }); };
const initial = (label) => (label || '?').trim().slice(0, 2).toUpperCase();
// Review 06: a row's or a message's time, short: the time today, the day otherwise.
const shortWhen = (iso) => {
  const t = Date.parse(iso); if (Number.isNaN(t)) return '';
  const d = new Date(t), now = new Date();
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
    : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
};
// A room row's time in the list: the same rule as MC's and CoS's chat lists (chat-sidebar.js, Robert's zone, 12 Nov 2026).
const listWhen = (iso) => window.MiniMoiChatSidebar?.when ? window.MiniMoiChatSidebar.when(iso).label : shortWhen(iso);
// Who is who, at a glance: MC's portrait, CoS's mark, everyone else their initials; MC and CoS by their short names.
const FACES = { mc: '/static/guild/guild-mc-portrait.jpg', cos: '/static/guild/cos-mark-96.webp' };
const faceKey = (id, label) => (id === 'mc' || /^Master Craftsman/.test(label || '') ? 'mc' : id === 'cos' || /^Chief of Staff/.test(label || '') ? 'cos' : null);
const shortName = (id, label) => ({ mc: 'MC', cos: 'CoS' }[faceKey(id, label)] || (label || id || '').trim().split(/\s+/)[0]);
function face(id, label, kind) {
  const key = faceKey(id, label);
  if (key) return el('img', { class: 'rm-face', src: FACES[key], alt: '', 'data-face': key });
  return el('span', { class: 'rm-face rm-face-initials', 'data-kind': kind || 'human' }, initial(label));
}

async function records(path, { method = 'GET', body, key } = {}) {
  const headers = { Accept: 'application/json' };
  if (method !== 'GET') { headers['Content-Type'] = 'application/json'; headers['Idempotency-Key'] = key || newKey(); }
  let res;
  try {
    res = await fetch(`${cfg.api}${path}`, { method, headers, credentials: 'same-origin', cache: 'no-store', redirect: 'manual',
      body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    return { status: 0, body: { error: 'Rooms could not confirm a response. Your draft is kept; check the saved state before retrying.' } };
  }
  if (res.type === 'opaqueredirect') { portalSignedOut(); return { status: 401, body: { error: 'Your mini-moi sign-in ended.' } }; }
  let data = {};
  try { data = await res.json(); } catch (e) { data = {}; }
  if (res.status === 401) showBlocked('session');
  else if (res.status === 403 && data.code === 'rooms_no_access') showBlocked('no_access');
  else if ((res.status === 502 || res.status === 503) && data.code) { status(''); error(data.error || 'Rooms is not available right now.'); }
  return { status: res.status, body: data };
}

function portalSignedOut() {
  // The portal session ended: the portal's own redirect to the mini-moi login answered. Say so, with the link back; nothing else.
  showBlocked('session');
}

const BLOCKED = {
  session: ['Your mini-moi session ended.', 'Sign in to mini-moi, then come back to Rooms.', true],
  no_access: ["You don't have access to Rooms.", 'Ask the owner to switch it on for your account.', false],
};

function showBlocked(kind) {
  signedOut = true;
  const [title, text, link] = BLOCKED[kind];
  $('[data-rm-blocked-title]').textContent = title;
  $('[data-rm-blocked-text]').textContent = text;
  $('[data-rm-blocked-link]').hidden = !link;
  $('[data-rm-blocked-note]').hidden = kind !== 'session';
  $('[data-rm-blocked]').hidden = false;
  $('[data-rm-send]').disabled = true;
  announce(`${title} ${text}`);
}

function error(text) {
  const box = $('[data-rm-error]');
  box.hidden = !text;
  box.textContent = text || '';
}

// A file that was NOT shared is said in an alert that stays until the next attempt or send; the small status line is not enough (it is cleared by the next poll).
function attachError(text) {
  const box = $('[data-rm-attach-error]');
  if (!box) return;
  box.hidden = !text;
  box.textContent = text || '';
  if (text) announce(text);
}

function megabytes(n) { return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)} MB`; }

function status(text) {
  const out = $('[data-rm-status]');
  out.hidden = !text;
  out.textContent = text || '';
  if (text) announce(text);
}

// ── the room list ────────────────────────────────────────────────────────────
function renderList() {
  const list = $('[data-rm-list]');
  const query = $('[data-chat-filter]')?.value.trim().toLowerCase() || '';
  const shown = rooms.filter(r => !query || String(r.title || '').toLowerCase().includes(query));
  listPage = Math.min(listPage, Math.max(0, Math.ceil(shown.length / ROOMS_PER_PAGE) - 1));
  const start = listPage * ROOMS_PER_PAGE;
  list.replaceChildren(...shown.slice(start, start + ROOMS_PER_PAGE).map((r) => {
    const a = el('a', { href: roomQuery(r.id, archiveView), 'data-rm-room': r.id,
      title: `${r.state === 'active' ? 'Join' : 'View'} · ${r.archived_at ? 'archived' : r.state === 'active' ? 'recording' : r.state} · ${when(r.updated)}` });
    // Review 06: the row is the title and its time; a meeting that is not recording says so in the time's place.
    a.append(el('span', { class: 'rm-row-t' }, r.title), el('small', { class: 'rm-row-w' }, r.archived_at ? 'archived' : r.state === 'active' ? listWhen(r.updated) : r.state));
    if (r.id === current) a.setAttribute('aria-current', 'true');
    return h('li', {}, a);
  }));
  if (!shown.length && !signedOut) list.append(el('li', { class: 'small' }, query ? 'No meetings match your search.' : archiveView === 'archived' ? 'No archived meetings.' : 'No meetings yet.'));
  $('[data-rm-list-pages]').hidden = shown.length <= ROOMS_PER_PAGE;
  $('[data-rm-newer]').disabled = listPage === 0;
  $('[data-rm-older]').disabled = start + ROOMS_PER_PAGE >= shown.length;
  $('[data-rm-list-range]').textContent = `${start + 1}–${Math.min(start + ROOMS_PER_PAGE, shown.length)}`;
}

// ── the conversation ─────────────────────────────────────────────────────────
const KIND_TAG = { proposal: 'proposal', decision: 'decision', task: 'task', task_update: 'task update', checkpoint: 'checkpoint' };
const SYSTEM = ['session_opened', 'state_change', 'membership', 'moderator', 'artifact_link', 'note_filed'];

// Invitations, joins and the session's own notices are one quiet centred line (Review 06), never a message. A run of them
// in a row is said once: "Robert: Recorded working session opened · MC invited as contributor · MC accepted · 8:10".
function systemPart(e, prev) {
  const m = e.kind === 'membership' && /^([^:]+):\s*(.*)$/.exec(e.body || '');
  const said = m ? `${shortName(m[1], labelOf(m[1]))} ${m[2]}` : e.body;
  return prev && prev.actor === e.actor ? said : `${e.actor_label}: ${said}`;
}
function systemLine(run) {
  const last = run[run.length - 1];
  const text = run.map((e, i) => systemPart(e, run[i - 1])).join(' · ');
  return el('li', { class: 'rm-sys', 'data-rm-event': run[0].id, 'data-rm-events': run.map((e) => e.id).join(' '), 'data-kind': run[0].kind,
    title: run.map((e) => `${e.actor_label} · ${e.body} · ${when(e.created)}`).join('\n') }, `${text} · ${shortWhen(last.created)}`);
}
function threadLines(events) {
  const out = [];
  let run = [];
  for (const e of events) {
    if (SYSTEM.includes(e.kind)) { run.push(e); continue; }
    if (run.length) { out.push(systemLine(run)); run = []; }
    out.push(eventLine(e));
  }
  if (run.length) out.push(systemLine(run));
  return out;
}

// Keep the original event intact. Only a complete agent capture fence is folded;
// ordinary prose, owner messages and incomplete fences remain visible verbatim.
function eventBody(e) {
  const body = String(e.body || '');
  if (e.actor_kind !== 'agent') return el('p', { class: 'rm-body' }, body);
  const pattern = /^```capture[^\S\r\n]*\r?\n[\s\S]*?^```[^\S\r\n]*(?=\r?$)(?:\r?\n(?:\r?\n)?Captured \d+ correction pairs?[^\S\r\n]*(?=\r?$))?/gm;
  const pieces = [...body.matchAll(pattern)];
  if (!pieces.length) return bodyParagraph(body);
  const content = el('div', { class: 'rm-message-content' });
  let offset = 0;
  for (const match of pieces) {
    if (match.index > offset) content.append(bodyParagraph(body.slice(offset, match.index)));
    const key = `${current}:${e.id}:${match.index}`;
    const details = el('details', { class: 'rm-learning' });
    details.open = expandedLearning.has(key);
    details.append(el('summary', {}, 'Learning note'), bodyParagraph(match[0]));
    details.addEventListener('toggle', () => {
      if (details.open) expandedLearning.add(key); else expandedLearning.delete(key);
    });
    content.append(details);
    offset = match.index + match[0].length;
  }
  if (offset < body.length) content.append(bodyParagraph(body.slice(offset)));
  return content;
}

function eventLine(e) {
  if (SYSTEM.includes(e.kind)) return systemLine([e]);
  const li = el('li', { class: 'rm-msg', 'data-rm-event': e.id, 'data-seq': e.seq, 'data-kind': e.kind, 'data-actor': e.actor, 'data-actor-kind': e.actor_kind });
  li.append(el('span', { class: 'rm-av', 'data-kind': e.actor_kind, 'aria-hidden': 'true' }, initial(e.actor_label)));
  const card = el('div', { class: 'rm-card' });
  const meta = h('p', { class: 'rm-meta' }, face(e.actor, e.actor_label, e.actor_kind), el('b', { 'data-rm-actor': e.actor }, e.actor_label), el('span', { class: 'rm-when', title: when(e.created) }, shortWhen(e.created)));
  if (e.actor === 'robert' && typeof e.target === 'string' && e.target) meta.append(el('span', { class: 'rm-to-chip', 'data-rm-sent-to': e.target }, `to ${shortName(e.target, labelOf(e.target))}`));
  if (e.actor_kind === 'agent') meta.append(el('span', { class: 'rm-tag', 'data-tag': 'agent', title: 'An agent, posting with its own Records key. No live presence is implied.' }, 'agent'));
  if (KIND_TAG[e.kind]) meta.append(el('span', { class: 'rm-tag', 'data-tag': e.kind }, KIND_TAG[e.kind]));
  if (e.origin && e.origin.source_application === 'guild-chat' && e.actor_kind !== 'agent') meta.append(el('span', { class: 'rm-tag', 'data-tag': 'chat' }, 'from Guild Chat'));
  if (earlier().has(e.id)) meta.append(el('span', { class: 'rm-tag', 'data-tag': 'earlier', title: 'You wrote again while this reply was being written.' }, 'answered an earlier message'));
  if (lateInRound().has(e.id)) meta.append(el('span', { class: 'rm-tag', 'data-tag': 'late', title: 'The round went on without this reply; it arrived afterwards.' }, 'answered later in this round'));
  card.append(meta);
  if (e.actor === 'robert' && e.kind === 'message' && Number.isInteger(e.seq) && cfg.access === 'ok' && room && room.state !== 'closed' && $('[data-rm-handoff-dialog]')) {
    card.append(el('button', { type: 'button', class: 'rm-handoff-open btn-quiet', 'data-rm-handoff': String(e.seq), 'data-rm-handoff-text': String(e.body || '').slice(0, 600),
      title: 'Turn this message into a work request for Claude Code and/or Codex, through the request ledger' }, 'Hand to agents…'));
  }
  if (e.kind === 'document') {
    const doc = (room.documents || []).find((d) => d.id === e.reference);
    card.append(el('p', { class: 'rm-body' }, 'Shared a file'));
    if (doc) {
      const b = el('button', { type: 'button', class: 'rm-file', 'data-rm-open-file': doc.id });
      b.append(el('span', { class: 'rm-fi' }, (doc.name.split('.').pop() || 'file').toUpperCase().slice(0, 4)), el('span', {}, doc.name));
      card.append(b);
    }
  } else {
    card.append(eventBody(e));
  }
  li.append(card);
  return li;
}

// The talk, and what is said about who is answering, scroll together; someone reading at its end stays there.
function keepEnd(draw) {
  const box = $('[data-rm-scroll]');
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 40;
  draw();
  if (stick) box.scrollTop = box.scrollHeight;
}

function renderRoom() {
  renderParticipation();
  const thread = $('[data-rm-thread]');
  if (!room) { thread.replaceChildren(); return; }
  $('[data-rm]').dataset.meeting = 'open';
  $('[data-rm-welcome]').hidden = true;
  $('[data-rm-title]').textContent = room.title;
  const st = $('[data-rm-state]');
  st.hidden = room.state === 'active';
  st.textContent = room.state === 'paused' ? 'Paused' : room.state === 'closed' ? 'Closed' : '';
  renderPeople();
  const files = $('[data-rm-files-toggle]');
  files.disabled = false;
  files.textContent = `Files · ${(room.documents || []).length}`;
  // Artwork belongs on the welcome page, leaving the meeting itself for conversation.
  keepEnd(() => { thread.replaceChildren(...threadLines(room.events)); renderTurns(); });
  const writable = room.state === 'active' && !signedOut;
  $('[data-rm-send]').disabled = !writable;
  $('[data-rm-attach]').disabled = !writable;
  $('[data-rm-input]').disabled = room.state === 'closed' || signedOut;
  $('[data-rm-input]').dataset.roomState = room.state;                 // dictation reads this: a paused or closed room takes no new writing
  $('[data-rm-closed]').hidden = room.state !== 'closed';
  renderControls();
  if (room.state !== 'active') status(room.state === 'paused' ? 'Paused: this room is not recording, so nothing can be added. Your draft is kept.' : 'Closed: the record is kept. Continue the conversation to go on.');
  else if (/^(Paused|Closed):/.test($('[data-rm-status]').textContent)) status('');
  renderDetails();
  if (!$('[data-rm-files]').hidden) renderFiles();
}

function meetingPeople() {
  return meeting && meeting.room === current ? meeting.participants.filter((p) => !p.teammate || p.rsvp === 'accepted' || p.rsvp === 'invited')
    : (room?.members || []);
}
function namesOf(people) {
  const names = people.map((p) => shortName(p.id, p.label));
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names.join('');
}
// The header: the faces of who is in the meeting, and their names.
function renderFaces() {
  const faces = $('[data-rm-faces]');
  const names = $('[data-rm-names]');
  const people = room ? meetingPeople() : [];
  faces.replaceChildren(...people.slice(0, 6).map((p) => face(p.id, p.label, p.kind)));
  names.textContent = people.map((p) => shortName(p.id, p.label)).join(', ');
}

function renderDetails() {
  const box = $('[data-rm-details-body]');
  const facts = h('dl', { class: 'rm-facts' });
  const add = (k, v) => facts.append(el('dt', {}, k), el('dd', {}, v));
  add('Purpose', room.purpose || '');
  add('State', room.state);
  add('Moderator', (room.members.find((m) => m.id === room.moderator) || {}).label || room.moderator);
  add('Opened', when(room.created));
  add('People', room.members.map((m) => `${m.label}${m.kind === 'agent' ? ' (agent)' : ''}`).join(', '));
  const parts = [facts, el('p', { class: 'small' }, 'Teammates show as here, reachable or away from real check-ins only. Other agents post with their own Records keys.')];
  if (room.state !== 'closed') {
    const next = room.state === 'active' ? 'paused' : 'active';
    const note = el('input', { 'data-rm-state-note': true, placeholder: next === 'paused' ? 'Why pause? (required)' : 'Resumption note (required)', 'aria-label': 'Checkpoint note' });
    parts.push(note, el('button', { type: 'button', class: 'rm-btn', 'data-rm-set-state': next }, next === 'paused' ? 'Pause recording' : 'Resume recording'));
  }
  if (archiveSnapshot?.room === room.id) {
    parts.push(el('p', {class:'small'}, archiveSnapshot.archived_at ? 'Archived from the Active list. The record is kept.' : 'An idle conversation can be archived after 30 days. The record is kept; pending work blocks archive.'));
    parts.push(el('button', {type:'button',class:'rm-btn','data-rm-archive-action':archiveSnapshot.archived_at ? 'restore':'archive'}, archiveSnapshot.archived_at ? 'Restore to Active':'Archive if idle'));
  }
  box.replaceChildren(...parts);
  const transcript = $('[data-rm-transcript]');
  transcript.href = `${cfg.api}/v1/rooms/${encodeURIComponent(room.id)}/export?format=markdown`;
  transcript.hidden = false;
}

async function loadRoom(id) {
  const read = ++roomReadGeneration;
  const r = await records(`/v1/rooms/${encodeURIComponent(id)}`);
  if (id !== current || read < roomAppliedRead) return false;
  roomAppliedRead = read;
  if (r.status === 200) { const changed = room?.id !== r.body.id; if (changed) { restoreRecovery(); recipientFilter = ''; } room = r.body; archiveSnapshot = null; error(''); renderRoom();
    const snapshot = await records(`/v1/rooms/${encodeURIComponent(id)}/archive-check`);
    if (id !== current || read !== roomAppliedRead) return false;
    if (snapshot.status === 200 && snapshot.body.room === id) { archiveSnapshot = snapshot.body; renderDetails(); } loadMeeting(); if (changed) { heartbeat(); reportHandoffs(id); } return true; }
  if (r.status === 401) return false;
  if (r.status === 0 || r.status >= 500) {
    meetingStale = true; meetingConnectionMessage = 'Connection interrupted — checking again. Agent status may be out of date; your draft is kept.'; renderParticipation();
    error('Connection interrupted. Your conversation and draft are kept; checking again automatically.');
    return false;
  }
  room = null;
  renderRoom();
  error(r.status === 403 ? 'You have no access to this room.' : r.status === 404 ? 'That room is not there, or you have no access to it.' : (r.body.error || 'Rooms could not be read.'));
  return false;
}

async function loadAll({keepCurrent=false}={}) {
  const generation=++listGeneration, selectedView=archiveView;
  if (cfg.state !== 'on') {
    $('[data-rm-new]').disabled = true;
    $('[data-rm-start]').disabled = true;
    const proxy = $('[data-rm-new-proxy]');
    if (proxy) proxy.disabled = true;
    $('[data-rm-off]').hidden = false;
    $('[data-rm-send]').disabled = true;
    const recorded = $('[data-rm-recorded]');
    if (recorded) recorded.hidden = true;
    return;
  }
  if (cfg.access === 'no_access') { showBlocked('no_access'); renderList(); return; }       // the same live check the bridge makes; nothing is sent
  const r = await records(`/v1/rooms?view=${selectedView}`);
  if (generation !== listGeneration) return;
  if (r.status !== 200) { if (r.status !== 401 && !(r.status === 403 && r.body.code === 'rooms_no_access')) error(r.body.error || 'Rooms could not be read.'); renderList(); return; }
  signedOut = false;
  $('[data-rm-blocked]').hidden = true;
  rooms = r.body.rooms || [];
  const wanted = new URLSearchParams(window.location.search).get('room');
  // Coming back opens the meeting he was in; the welcome page is for when there is none to return to (Robert, 7 Nov).
  const last = selectedView === 'active' ? store.get(`${page.storage_ns}.rooms.last`) : null;
  current = keepCurrent && current ? current : wanted || (rooms.some((r) => r.id === last) ? last : null);
  listPage = Math.floor(Math.max(0, rooms.findIndex((r) => r.id === current)) / ROOMS_PER_PAGE);
  renderList();
  if (current) {
    store.set(`${page.storage_ns}.rooms.last`, current);
    // A draft typed before the Records sign-in (or before any room) was kept
    // under "none"; it follows into the room now (#288 review F3).
    const early = store.get(signedOutDraftKey());
    const draft = keepCurrent ? $('[data-rm-input]').value : store.get(draftKey()) || early || $('[data-rm-input]').value;
    $('[data-rm-input]').value = draft;
    if (early) { store.set(draftKey(), draft); store.set(signedOutDraftKey(), ''); }
    await loadRoom(current);
  } else {
    $('[data-rm-title]').textContent = 'Meet with your Guild';
    $('[data-rm-send]').disabled = true;
  }
  if (cfg.take) await prepareTake();
}

// ── writing ──────────────────────────────────────────────────────────────────
async function send() {
  const input = $('[data-rm-input]');
  const draft = input.value;
  const text = draft.trim();
  const destination = current;
  if (!text || !destination || sendingRooms.has(destination)) return;
  const savedDraftKey = draftKey();
  const selected = (meeting?.room === destination ? meeting.participants : []).filter((p) => p.teammate && p.rsvp === 'accepted' && targets.has(p.id));
  if (requireRecipient && !selected.length) { status('Choose who should answer in To before sending. Your draft is kept.'); return; }
  const body = { body: text, kind: 'message' };
  if (selected.length === 1) body.target = selected[0].id;
  else if (selected.length > 1) {
    body.recipients = selected.map((p) => p.id);
  }
  const name = `msg:${destination}:${JSON.stringify(body)}`;
  sendingRooms.add(destination);
  $('[data-rm-send]').disabled = true;
  try {
    const r = await records(`/v1/rooms/${encodeURIComponent(destination)}/events`, { method: 'POST', body, key: keyFor(name) });
    if (r.status === 201 || r.status === 200) {
      keys.delete(name);
      // A correction typed during the POST belongs to the next message.
      // A room switch also must not clear the newly opened room's composer.
      if (store.get(savedDraftKey) === draft) store.set(savedDraftKey, '');
      if (current !== destination) return;
      if (input.value === draft) { input.value = ''; store.set(savedDraftKey, ''); }
      else store.set(savedDraftKey, input.value);
      status('');
      await loadRoom(destination);
    } else if (current === destination) {
      if (r.status === 409) {
        keys.delete(name);
        status(`Not sent: ${r.body.error || 'the room is paused'}. Your draft is kept.`);
        await loadRoom(destination);
      } else if (r.status !== 401) {
        status(`Not sent: ${r.body.error || 'Rooms answered with an error'}. Your draft is kept; Send again to retry safely.`);
      }
    }
  } catch (error) {
    if (current === destination) status('Not confirmed: the connection was interrupted. Your draft is kept; Send again to retry safely.');
  } finally {
    sendingRooms.delete(destination);
    $('[data-rm-send]').disabled = signedOut || sendingRooms.has(current) || room?.state !== 'active';
  }
}

async function attach(file) {
  if (!file || !current) return;
  attachError('');
  if (file.size > cfg.max_bytes) { attachError(`${file.name} was NOT shared: it is ${megabytes(file.size)}, over the ${megabytes(cfg.max_bytes)} limit for a Room file. Nothing was sent to the room.`); return; }
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  const name = `file:${current}:${file.name}:${file.size}:${file.lastModified}`;
  status(`Sharing ${file.name}…`);
  let r;
  try { r = await records(`/v1/rooms/${encodeURIComponent(current)}/documents`, { method: 'POST', body: { name: file.name, base64: btoa(binary) }, key: keyFor(name) }); }
  catch (e) { status(''); attachError(`${file.name} was NOT shared: the connection to Rooms failed. Try again.`); return; }
  if (r.status === 201 || r.status === 200) { keys.delete(name); attachError(''); status(`Shared ${file.name}. In a private meeting MC and CoS get a verified copy with their next turn; in a shared room teammates see its name, and only invited agents get a copy.`); await loadRoom(current); }
  else if (r.status === 401) { status(''); }
  else {
    status('');
    const why = r.status === 413 ? `it is too large for Rooms (${megabytes(file.size)}; the limit is ${megabytes(cfg.max_bytes)})` : ((r.body && (r.body.error || r.body.message)) || `Rooms answered with an error (${r.status})`);
    attachError(`${file.name} was NOT shared: ${why}. Nothing was sent to the room.`);
  }
}

// ── files ────────────────────────────────────────────────────────────────────
let openFile = null;

function docEvent(doc) { return room.events.find((e) => e.kind === 'document' && e.reference === doc.id); }
function who(id) { const m = room.members.find((x) => x.id === id); return m ? m.label : id; }

function renderFiles() {
  const body = $('[data-rm-files-body]');
  $('[data-rm-files-back]').hidden = !openFile;
  if (!openFile) {
    $('[data-rm-files-h]').textContent = `Files · ${room.documents.length}`;
    const list = el('div', { class: 'rm-flist' });
    for (const d of room.documents) {
      const b = el('button', { type: 'button', 'data-rm-open-file': d.id });
      const text = el('span');
      text.append(el('strong', {}, d.name), el('small', {}, `${who(d.actor)} · ${when(d.created)} · ${Math.ceil(d.size / 1024)} KB${d.source_note ? ` · ${d.source_note}` : ''}`));
      b.append(el('span', { class: 'rm-fi' }, (d.name.split('.').pop() || 'file').toUpperCase().slice(0, 4)), text);
      list.append(b);
    }
    if (!room.documents.length) list.append(el('p', { class: 'small' }, 'No files yet. Attach one from the composer.'));
    body.replaceChildren(list);
    return;
  }
  const d = room.documents.find((x) => x.id === openFile);
  if (!d) { openFile = null; renderFiles(); return; }
  $('[data-rm-files-h]').textContent = d.name;
  const preview = el('div', { class: 'rm-preview', 'data-rm-preview': d.id }, 'Loading the preview…');
  const facts = h('dl', { class: 'rm-facts' });
  const add = (k, v) => facts.append(el('dt', {}, k), el('dd', {}, v));
  const ev = docEvent(d);
  add('Shared by', who(d.actor));
  add('When', when(d.created));
  add('Size', `${d.size.toLocaleString()} bytes`);
  add('SHA-256', d.sha256);
  if (d.source_note) add('Description', d.source_note);
  if (ev) add('Record', `event ${ev.id.slice(0, 8)}`);
  const refs = (room.artifact_refs || []).filter((a) => ev && a.event_id === ev.id);
  for (const a of refs) add('Project home', `${a.value} · ${a.revision}`);
  const details = h('details', { class: 'rm-details', 'data-rm-file-details': d.id }, el('summary', {}, 'Version and location details'), facts);
  const save = el('form', { class: 'rm-save', 'data-rm-save': d.id });
  save.append(el('label', { for: `rm-save-${d.id}` }, 'Project home'),
    el('input', { id: `rm-save-${d.id}`, 'data-rm-save-path': true, placeholder: 'docs/design/…', required: true }),
    el('button', { type: 'submit', class: 'rm-btn' }, 'Record home'),
    el('p', { class: 'small' }, 'Records keeps the chosen project path as this file\'s home, version v1, with its SHA-256. Nothing is written into the repository; commit the file there yourself.'));
  details.append(save);
  const download = el('a', { href: `${cfg.api}/v1/documents/${encodeURIComponent(d.id)}`, download: d.name }, 'Download');
  body.replaceChildren(preview, download, details);
  loadPreview(d, preview);
}

async function loadPreview(d, box) {
  if (!IMAGE.test(d.name) && !TEXT.test(d.name)) { box.textContent = 'No preview for this type here. Download it to open.'; return; }
  let res;
  try { res = await fetch(`${cfg.api}/v1/documents/${encodeURIComponent(d.id)}`, { credentials: 'same-origin', cache: 'no-store', redirect: 'manual' }); } catch (e) { box.textContent = 'The preview could not be loaded.'; return; }
  if (res.type === 'opaqueredirect') { portalSignedOut(); box.textContent = 'Sign in to mini-moi again to see this file.'; return; }
  if (res.status === 401) { showBlocked('session'); box.textContent = 'Sign in to mini-moi again to see this file.'; return; }
  if (!res.ok) { box.textContent = 'The preview could not be loaded.'; return; }
  const blob = await res.blob();
  if (TEXT.test(d.name)) {
    const text = await blob.text();
    box.replaceChildren(el('pre', {}, text.length > 200000 ? `${text.slice(0, 200000)}\n…` : text));
    return;
  }
  const type = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp' }[d.name.split('.').pop().toLowerCase()];
  const reader = new FileReader();
  reader.onload = () => box.replaceChildren(el('img', { src: reader.result, alt: d.name }));   // a data: URL, allowed by the CSP
  reader.readAsDataURL(new Blob([blob], { type }));
}

let filesOpener = null;
function toggleFiles(open) {
  if (open && $('[data-rm-files]').hidden) filesOpener = document.activeElement;
  const pane = $('[data-rm-files]');
  pane.hidden = !open;
  $('[data-rm]').dataset.files = open ? 'open' : 'closed';
  $('[data-rm-files-toggle]').setAttribute('aria-expanded', String(open));
  if (open) { renderFiles(); $('[data-rm-files-close]').focus(); }
  else {
    const target = filesOpener?.isConnected && filesOpener.getClientRects().length ? filesOpener : $('[data-rm-panel-toggle]');
    target.focus();
  }
}

// ── Take to a Room (a kept note, by id only) ─────────────────────────────────
const takeKeyName = (noteId) => `${page.storage_ns}.rooms.take.${current}.${noteId}`;

// The address of a meeting. A Chat note on its way to a meeting stays in it: Guildhall opens with no meeting chosen, so
// the owner opens one with the note in hand.
function roomQuery(id, view = '') {
  const to = new URLSearchParams(view ? { view, room: id } : { room: id });
  const take = new URLSearchParams(window.location.search).get('take');
  if (take) to.set('take', take);
  return `?${to}`;
}

function dropTakeParam() {
  const url = new URL(window.location.href);
  url.searchParams.delete('take');
  window.history.replaceState(null, '', url);
  if (rooms.length) renderList();                 // its links no longer carry the note
}

// Switching mode, either way, discards a prepared Take (spec §8, §11): it is
// never sent after the switch; open it again from Chat (#288 review F2).
function discardTake(reason) {
  const shown = takeNote || !$('[data-rm-take]').hidden;
  takeNote = null;
  $('[data-rm-take-send]').disabled = true;
  $('[data-rm-take]').hidden = true;
  dropTakeParam();
  if (shown && reason) status(reason);
}

async function prepareTake() {
  const box = $('[data-rm-take]');
  if (live.off) { dropTakeParam(); return; }
  if (!live.known) {
    // This tab does not know its record mode yet: nothing is fetched until
    // Robert confirms on the record here (#288 re-check R1).
    box.hidden = false;
    $('[data-rm-take-text]').textContent = '';
    $('[data-rm-take-meta]').textContent = 'This tab does not know whether you are on the record. Confirm on the record to prepare this share.';
    $('[data-rm-take-confirm]').hidden = false;
    $('[data-rm-take-send]').disabled = true;
    return;
  }
  $('[data-rm-take-confirm]').hidden = true;
  const r = await apiPost(`/notes/${cfg.take}/share`, { idempotency_key: newKey(), record_mode: recordMode() });
  box.hidden = false;
  if (!r.ok || !r.body.note) {
    $('[data-rm-take-text]').textContent = '';
    $('[data-rm-take-meta]').textContent = (r.body && r.body.message) || 'That note cannot be shared.';
    $('[data-rm-take-send]').disabled = true;
    return;
  }
  takeNote = r.body.note;
  $('[data-rm-take-text]').textContent = takeNote.text;
  $('[data-rm-take-meta]').textContent = `${current ? '' : 'Choose a meeting, or start a new one, to share this note. '}${takeNote.author_label} · ${when(takeNote.created_at)} · note #${takeNote.id}. Only this kept note is shared, never a selection or text from the screen.`;
  $('[data-rm-take-send]').disabled = !current || signedOut || (room && room.state !== 'active');
}

async function sendTake() {
  if (!takeNote || !current) return;
  if (live.off || !live.known) { discardTake('Not shared: you went off the record. Open Take to a Room from Chat again.'); return; }
  // One idempotency key per room and note, kept for this tab, so a reload
  // cannot share the same note twice (#288 review F8).
  const name = `take:${current}:${takeNote.id}`;
  const stored = store.get(takeKeyName(takeNote.id));
  if (stored && !keys.has(name)) keys.set(name, stored);
  store.set(takeKeyName(takeNote.id), keyFor(name));
  const body = { kind: 'message', body: `From Guild Chat · note #${takeNote.id}\n\n${takeNote.text}`,
    origin: { source_application: 'guild-chat', mode: 'relay', execution_id: `guild-note-${takeNote.id}` } };
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/events`, { method: 'POST', body, key: keyFor(name) });
  const out = $('[data-rm-take-result]');
  out.hidden = false;
  if (r.status === 201 || r.status === 200) {
    out.textContent = 'Shared into this room.';
    $('[data-rm-take-send]').disabled = true;
    takeNote = null;
    dropTakeParam();
    await loadRoom(current);
  } else if (r.status !== 401) {
    out.textContent = `Not shared: ${r.body.error || 'Rooms answered with an error'}.`;
  }
}

function bind() {
  $('[data-rm-archive-view]').value=archiveView;
  $('[data-rm-archive-view]').addEventListener('change',async event=>{
    if (current) store.set(draftKey(),$('[data-rm-input]').value);
    archiveView=event.target.value==='archived'?'archived':'active';listPage=0;
    const url=new URL(window.location.href);url.searchParams.set('view',archiveView);window.history.replaceState(null,'',url);
    await loadAll({keepCurrent:true});
  });
  $('[data-rm-details-body]').addEventListener('click',async event=>{
    const button=event.target.closest('[data-rm-archive-action]');
    if (!button || !archiveSnapshot || archiveSnapshot.room!==current) return;
    if (live.off || !live.known) {status('Choose on the record before changing archive visibility.');return;}
    const id=current, snapshot=archiveSnapshot, action=button.dataset.rmArchiveAction;
    if (!['archive','restore'].includes(action)) return;
    button.disabled=true;
    const body=Object.fromEntries(['version','archive_version','latest_seq','last_activity'].map(k=>[k,snapshot[k]]));
    const name=`archive:${action}:${id}:${JSON.stringify(body)}`, key=keyFor(name);
    const response=action==='restore' ? await records(`/v1/rooms/${encodeURIComponent(id)}/restore`,{method:'POST',body,key}) : await apiPost('/rooms/archive',{room:id,...body,idempotency_key:key});
    if (id!==current) {await loadAll({keepCurrent:true});return;}
    const ok=action==='restore' ? response.status===200 : response.ok;
    if (ok) {keys.delete(name);status(action==='restore'?'Restored to Active.':'Archived; the record is kept.');await loadAll({keepCurrent:true});}
    else {button.disabled=false;status(!response.status || response.status>=500 ? 'Archive change is unconfirmed; check before retrying.' : response.body?.message||response.body?.error||'Archive change was refused.');}
  });
  $('[data-rm-newer]').addEventListener('click', () => { listPage = Math.max(0, listPage - 1); renderList(); });
  $('[data-rm-older]').addEventListener('click', () => { listPage += 1; renderList(); });
  const input = $('[data-rm-input]');
  input.addEventListener('input', () => {
    store.set(draftKey(), input.value);
    input.style.setProperty('height', 'auto');
    input.style.setProperty('height', `${Math.min(input.scrollHeight, 160)}px`);
  });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
  $('[data-rm-composer]').addEventListener('submit', (e) => { e.preventDefault(); send(); });
  $('[data-rm-attach]').addEventListener('change', (e) => { attach(e.target.files[0]); e.target.value = ''; });
  const roomPanel = $('[data-rm]');
  const roomPanelToggle = $('[data-rm-panel-toggle]');
  const setRoomPanel = (open) => {
    roomPanel.dataset.panel = open ? 'open' : 'closed';
    roomPanelToggle.setAttribute('aria-expanded', String(open));
  };
  setRoomPanel(false);
  roomPanelToggle.addEventListener('click', () => {
    const open = roomPanel.dataset.panel !== 'open';
    setRoomPanel(open);
    if (open) $('[data-rm-panel-close]').focus();
  });
  $('[data-rm-panel-close]').addEventListener('click', () => { setRoomPanel(false); roomPanelToggle.focus(); });
  $('#rm-participants')?.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { setRoomPanel(false); roomPanelToggle.focus(); }
  });
  $('[data-rm-files-toggle]').addEventListener('click', () => { openFile = null; toggleFiles($('[data-rm-files]').hidden); });
  $('[data-rm-files-close]').addEventListener('click', () => toggleFiles(false));
  $('[data-rm-files-back]').addEventListener('click', () => { openFile = null; renderFiles(); });
  document.addEventListener('click', (e) => {
    const f = e.target.closest('[data-rm-open-file]');
    if (f) { openFile = f.dataset.rmOpenFile; toggleFiles(true); }
  });
  $('[data-rm-files]').addEventListener('submit', async (e) => {
    const form = e.target.closest('[data-rm-save]');
    if (!form) return;
    e.preventDefault();
    const d = room.documents.find((x) => x.id === form.dataset.rmSave);
    const path = $('[data-rm-save-path]', form).value.trim();
    if (!path || path.startsWith('/') || path.split('/').includes('..')) { status('Use a project path inside the repository, like docs/design/name.md.'); return; }
    const ev = docEvent(d);
    const name = `save:${d.id}:${path}`;
    const r = await records(`/v1/rooms/${encodeURIComponent(current)}/artifact-refs`, { method: 'POST',
      body: { event_id: ev.id, kind: 'work_artifact', value: path, revision: 'v1', sha256: d.sha256, label: d.name }, key: keyFor(name) });
    status(r.status === 201 || r.status === 200 ? `Project home recorded: ${path} · v1. Nothing was written to the repository.` : `Not recorded: ${r.body.error || 'Rooms answered with an error'}.`);
    if (r.status === 201 || r.status === 200) { keys.delete(name); await loadRoom(current); }
  });
  $('[data-rm-details-body]').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-rm-set-state]');
    if (!b) return;
    const note = $('[data-rm-state-note]').value.trim();
    if (!note) { status('Add a short note for the record first.'); return; }
    if (await setState(b.dataset.rmSetState, note)) $('[data-rm-details]').open = false;
  });
  // Review 06: ✎ is the list's New meeting; ⋯ holds help, Invite (the panel's own button) and setup (the panel).
  $('[data-rm-new-proxy]')?.addEventListener('click', () => $('[data-rm-new]').click());
  document.addEventListener('click', (e) => {
    if (!e.target.isConnected) return;                 // a pick inside To ▾ redraws it; that click was inside, it stays open
    for (const m of $$('[data-rm-more], [data-rm-to-menu]')) if (m.open && !m.contains(e.target)) m.open = false;
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    for (const m of $$('[data-rm-more], [data-rm-to-menu]')) if (m.open) { m.open = false; m.querySelector('summary').focus(); }
  });
  roomSidebar = window.MiniMoiChatSidebar.mount({
    key: 'guildhall-list-folded', panel: $('[data-rm-list-pane]'),
    open: '[data-rm-list-open]', fold: '[data-rm-list-close]',
    filter: $('[data-chat-filter]'), onFilter: () => { listPage = 0; renderList(); },
    newButton: '[data-rm-new]', newLabel: 'New meeting',
    render: ({drawerOpen}) => { $('[data-rm]').dataset.list = drawerOpen ? 'open' : 'closed'; }
  });
  $('[data-rm-take-send]').addEventListener('click', sendTake);
  $('[data-rm-take-cancel]').addEventListener('click', () => { $('[data-rm-take]').hidden = true; takeNote = null; dropTakeParam(); });
  $('[data-rm-take-confirm]').addEventListener('click', () => setOff(false));
  onChange(() => {
    const wanted = cfg.take && new URLSearchParams(window.location.search).has('take');
    // Off the record, a pending or prepared Take is always dropped (#288 re-check R2).
    if (takeNote || live.off) {
      discardTake('Take to a Room was discarded because the record mode changed. Nothing was shared.');
    } else if (wanted && live.known && !signedOut) {
      prepareTake();                         // confirmed on the record after loading: prepare it now
    }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && current && !signedOut) { loadRoom(current); const a=$('[data-rm-agents]'); if (a && a.open && !a.contains(document.activeElement)) loadAgents(); } });
}

// ── the meeting (Rooms R1, ROOMS_R1.md §3.11) ────────────────────────────────
// Everything here comes from Records: the participant strip (cards and
// people only), turn states, routing notes. Nothing is inferred on the page.
const labelOf = (id) => ((meeting?.participants || []).find((p) => p.id === id) || {}).label
  || ((room?.members || []).find((m) => m.id === id) || {}).label || id;
const handle = (id) => (id === 'everyone' ? 'everyone' : id.length <= 3 ? id.toUpperCase() : labelOf(id).split(' ')[0]);
const facilitator = () => meeting?.meeting?.facilitator || null;

function lateInRound() {
  return new Set((meeting?.turns || []).filter((t) => t.state === 'committed' && t.late_in_round && t.event_id).map((t) => t.event_id));
}

const ROUND_WORD = (t) => {
  if (t.state === 'committed') return t.late_in_round ? 'answered (later)' : 'answered';
  if (['claimed', 'running', 'recovering'].includes(t.state)) return 'is answering…';
  if (t.state === 'queued') return 'next';
  if (t.state === 'cancel_requested') return 'stopping…';
  if (t.state === 'uncertain') return 'may have answered';
  if (t.state === 'cancelled' && t.disposition === 'skipped_away') return 'skipped (away)';
  if (t.state === 'cancelled' && t.disposition === 'round_deadline') return 'stopped (out of time)';
  if (t.state === 'cancelled' && t.disposition === 'budget_exhausted') return 'out of turns this hour';
  if (t.state === 'superseded') return 'superseded by your newer message';
  return t.state === 'failed' || t.state === 'expired' ? 'not answered' : t.state;
};

function roundLine() {
  // Rooms R3a: the newest round, one line: "Round: MC answered · Claude Code is answering… · Codex next".
  const lastMine = [...(room?.events || [])].reverse().find((e) => e.actor === 'robert' && e.kind === 'message');
  const inRounds = (meeting?.turns || []).filter((t) => t.round && t.trigger_seq === lastMine?.seq);
  if (!inRounds.length) return null;
  const newest = inRounds.reduce((a, b) => (a.created > b.created ? a : b)).round.round_id;
  const members = inRounds.filter((t) => t.round.round_id === newest).sort((a, b) => a.round.position - b.round.position);
  // A confirmed retry keeps the original trigger but is not itself a round member.
  // Show its newest attempt instead of leaving a successful reply labelled unanswered.
  const effective = members.map(original => (meeting.turns || []).filter(t =>
    t.addressee === original.addressee && t.trigger_seq === original.trigger_seq
  ).reduce((latest, t) => (t.attempt || 0) > (latest.attempt || 0) ? t : latest, original));
  return { text: `${meeting.turns.length >= 20 ? 'Round (recent activity; earlier turns may be omitted)' : 'Round'}: ${effective.map((t) => `${labelOf(t.addressee)} ${ROUND_WORD(t)}`).join(' · ')}`, ids: new Set(members.map((t) => t.id)),
    over: !effective.some((t) => ACTIVE.includes(t.state)) };
}

function earlier() {
  return new Set((meeting?.turns || []).filter((t) => t.state === 'committed' && t.answered_earlier && t.event_id).map((t) => t.event_id));
}

async function loadMeeting() {
  if (!current || signedOut) return;
  const roomId = current, read = ++meetingReadGeneration;
  const r = await records(`/v1/rooms/${encodeURIComponent(roomId)}/turns`);
  if (roomId !== current || read < meetingAppliedRead) return;
  meetingAppliedRead = read;
  if (r.status !== 200) {
    meetingStale = true;
    meetingConnectionMessage = r.status === 403 || r.status === 404
      ? 'Meeting access is unavailable. Agent status cannot be refreshed.'
      : r.status === 401 ? 'Sign in again to refresh meeting status.'
      : 'Connection interrupted — checking again. Agent status may be out of date; your draft is kept.';
    renderParticipation(); return;
  }
  meetingStale = false;
  const committed = new Set((meeting?.room === current ? meeting.turns : []).filter((t) => t.state === 'committed').map((t) => t.id));
  const first = !meeting || meeting.room !== current;
  meeting = r.body;
  renderPeople();
  renderParticipation();
  renderProofNeeded();
  renderTurns();
  if ($('[data-rm-invite-dialog]').open) loadCards().then(renderCards);      // an open list says what is true now
  renderTo();
  renderControls();
  const fresh = meeting.turns.some((t) => t.state === 'committed' && !committed.has(t.id));
  if (fresh && !first) await loadRoom(current);         // the reply arrived: show it
  else if (earlier().size) renderRoomThreadTags();
  window.clearTimeout(fast);
  const joining = meeting.participants.some((p) => p.teammate && p.rsvp === 'invited' && p.proven_at);
  if (joining || meeting.turns.some((t) => ACTIVE.includes(t.state))) fast = window.setTimeout(loadMeeting, 2500);
}

function renderRoomThreadTags() {
  for (const id of earlier()) {
    const meta = $(`[data-rm-event="${id}"] .rm-meta`);
    if (meta && !meta.querySelector('[data-tag="earlier"]')) {
      meta.append(el('span', { class: 'rm-tag', 'data-tag': 'earlier' }, 'answered an earlier message'));
    }
  }
}

const REACH = { here: 'here', reachable: 'reachable', answering: 'answering…', away: 'away' };

function renderPeople() {
  const people = $('[data-rm-people]');
  const list = meeting && meeting.room === current ? meeting.participants
    : (room?.members || []).filter((m) => m.kind === 'human').map((m) => ({ ...m, rsvp: 'accepted', reach: { state: 'away' } }));
  const live = meeting?.room === current && room?.id === current && !signedOut && room.state !== 'closed';
  const focused = document.activeElement?.dataset?.participationRoom === current ? document.activeElement.dataset.rmParticipationActor : null;
  let restoreFocus;
  people.replaceChildren(...list.map((p) => {
    const reach = p.reach || { state: 'away' };
    const why = reach.state === 'away' && reach.reason ? `away: ${reach.reason}`
      : reach.state === 'reachable' && reach.held ? `${REACH.reachable} · ${heldText(reach.held)}` : REACH[reach.state] || reach.state;
    const chip = el('span', { class: 'rm-person', 'data-person': p.id, 'data-reach': reach.state, 'data-rsvp': p.rsvp,
      title: `${p.label} · ${why}${p.rsvp && p.rsvp !== 'accepted' ? ` · ${p.rsvp.replace('_', ' ')}` : ''}` });
    const key = faceKey(p.id, p.label);
    chip.append(key ? el('img', { class: 'rm-av rm-av-face', src: FACES[key], alt: '', 'aria-hidden': 'true' }) : el('span', { class: 'rm-av', 'data-kind': p.kind, 'aria-hidden': 'true' }, initial(p.label)),
      el('span', { class: 'rm-dot', 'aria-hidden': 'true' }), el('span', { class: 'rm-pname' }, p.label));
    if (p.rsvp && p.rsvp !== 'accepted') chip.append(el('span', { class: 'rm-rsvp' }, p.needs_proof ? 'needs proof' : p.rsvp === 'no_response' ? 'no response' : p.rsvp));
    if (live && p.teammate) chip.append(el('span', { class: 'rm-pstate' }, participantState(p)));
    else chip.append(el('span', { class: 'visually-hidden' }, `: ${why}`));
    if (live && p.teammate && p.rsvp === 'accepted' && room.state === 'active') {
      const b = el('button', { type: 'button', class: 'rm-btn', 'data-rm-participation-actor': p.id, 'data-waiting': String(!p.waiting),
        'data-participation-room': current, 'aria-label': `${p.waiting ? 'Resume' : 'Wait'} ${p.label}` }, p.waiting ? 'Resume' : 'Wait');
      b.disabled = meetingStale || participationPending.has(`${current}:${p.id}`);
      chip.append(b);
      if (p.id === focused && !b.disabled) restoreFocus = b;
    }
    return chip;
  }));
  restoreFocus?.focus();
  renderFaces();
}

// How each hosted teammate signs in again (R2 v0.4 §3.6.6).
const SIGN_IN = {
  'claude-code': 'run "claude auth login" in Terminal',
  codex: 'run "scripts/staging/codex-room.sh login" in Terminal',
  'grok-build': 'sign in the Grok Build meeting program chosen for this seat',
};

// #699: connected and holding for the owner. A paused MC is reachable; it waits for Continue in Craft.
function heldText(held) { return held === 'mc_paused' ? 'paused, waiting for you' : 'holding'; }

// Why a teammate did not answer, said plainly with what to do next.
// #690: a paused MC's "Review in Craft" opens the conversation the pause names (the Craft page resolves it when the link
// is followed, so it is always the pause that holds MC now), not whichever chat was used last.
function pausedReviewUrl(floor) { return `${floor}${String(floor).includes('?') ? '&' : '?'}paused=1`; }

function failureText(who, reason, principal) {
  if (reason === 'stop_unconfirmed') return `${who}: stop requested; tool activity could not be confirmed stopped. Check the outcome before retrying.`;
  const signIn = SIGN_IN[principal] || 'sign it in again';
  switch (reason) {
    case 'signed_out': return `${who} is signed out (its sign-in was rejected). To fix: ${signIn}, then Retry. A retry before that cannot help.`;
    case 'model_unavailable': return `${who}'s seat asks for a model its plan no longer offers. A retry cannot help until the seat is updated.`;
    case 'usage_limit': return `${who} has reached its plan's usage limit. A retry cannot help until the limit resets.`;
    case 'out_of_credit': return `${who}'s account is out of credit. A retry cannot help until credit is added.`;
    case 'agent_not_connected': return `${who} is not connected right now, so it never took the message. A retry cannot help until it shows Available again.`;
    case 'agent_no_answer': return `${who} finished its turn without giving an answer. Nothing was received. A retry may help.`;
    case 'runner_unavailable': return `${who} could not start on your Mac (the app is missing or would not launch). A retry cannot help until that is put right.`;
    case 'startup_inputs': return `${who} did not start: your Mac has settings or files for it that Rooms does not allow. A retry cannot help until they are gone.`;
    case 'not_proven_with_this_runner': return `${who} needs a new proof first.`;
    case 'runner_changed_since_proof': return `${who} was updated and needs a new proof first.`;
    case 'agent_budget_limit': return `${who} hit its cost cap for this session, so it did not answer. Nothing is running. The limit is in Operate → Usage & limits; Retry after it is raised or the session restarts.`;
    case 'agent_usage_hold': return `${who} is holding new work because of its usage limits (see Operate → Usage & limits), so it did not answer. Retry once that clears.`;
    case 'agent_turn_failed': return `${who}'s own turn failed before it could answer, and it gave no reason that can be named here. Nothing was received. A retry may help; if it fails again, check its status in Operate.`;
    case 'mc_paused': return `${who} is paused after an earlier failed or uncertain action in this conversation. Review the saved result in Craft and use Continue there before retrying this message. Other chats stay sendable. The earlier action is not replayed.`;
    case 'mc_busy': return `${who} did not take this message: it is still answering an earlier one of yours (in Craft, voice or another meeting). Nothing was sent. Retry when that answer is in.`;
    case 'mc_queue_pending': return `${who} did not take this message: you have messages waiting to be sent in Craft, and they go first. Nothing was sent. Retry once they have gone.`;
    case 'admission_refused': return `${who} did not take this message: the meeting or this turn changed just before it was sent, so Records did not admit it. Nothing was sent. Retry if you still want it.`;
    case 'admission_unavailable': return `${who} did not take this message: its connection to Records could not confirm the turn. Nothing was sent. Retry; if it repeats, check MC's Rooms connection.`;
    case 'relay_busy': return `${who} was busy.`;
    case 'empty_reply': return `${who} answered with nothing.`;
    case 'signed_out_after_start': return `${who}'s sign-in was rejected partway through. It may have started answering; nothing was received. To fix: ${signIn}, then Retry.`;
    case 'unresolved_started': return `${who} started but no reply arrived in time. It may still have answered; nothing was received.`;
    // A code no line above names stays out of the room: it says nothing to the owner, and the worker's log keeps it.
    default: return `${who}'s reply failed, and the reason is not one that can be named here. A retry may help; if it fails again, check its status in Operate.`;
  }
}

function participantState(p) {
  const active = (meeting?.turns || []).filter(t => t.addressee === p.id && ACTIVE.includes(t.state));
  if (active.some(t => t.state === 'cancel_requested')) return 'Stopping reply';
  if (active.some(t => t.state === 'recovering')) return 'Checking saved reply';
  if (active.some(t => ['claimed','running'].includes(t.state))) return 'Working';
  if ((meeting?.turns || []).some(t => t.addressee === p.id && t.state === 'uncertain')) return p.waiting ? 'Waiting · reply outcome unknown' : 'Reply outcome unknown';
  if (p.waiting) return 'Waiting';
  if (active.length) return 'Queued';
  // FF-05: Records says no connector reaches this teammate on this host (production has no Claude Code route yet).
  if (p.rsvp !== 'accepted' && p.available_here === false) return 'Not available here';
  // #548: an unproven teammate never answers its invite; say what joins it instead of a silent two-minute wait.
  if (p.rsvp !== 'accepted' && p.needs_proof) return `Needs a proof first — ${PROOF_COST}`;
  if (p.rsvp === 'no_response') return 'Invite timed out: no answer, it may not be connected here';
  if (p.rsvp !== 'accepted') return p.rsvp === 'invited' ? 'Invited' : 'Not joined';
  if (p.reach?.state === 'reachable' && p.reach.held) return `Connected · ${heldText(p.reach.held)}`;
  return ['here','reachable','answering'].includes(p.reach?.state) ? 'Available' : 'Not reachable';
}

// The meeting's connection, and each teammate's state with its Wait button beside the name in the Meeting panel.
function renderParticipation() {
  const connection = $('[data-rm-connection]');
  connection.hidden = !(meeting?.room === current && room?.id === current && !signedOut) || !meetingStale;
  connection.textContent = meetingConnectionMessage;
  renderPeople();
}

async function changeParticipation(button) {
  const roomId = current, actor = button.dataset.rmParticipationActor;
  const pending = `${roomId}:${actor}`;
  if (meetingStale || signedOut || meeting?.room !== roomId || room?.id !== roomId || button.dataset.participationRoom !== roomId || participationPending.has(pending)) return;
  participationPending.add(pending); renderParticipation();
  try {
    const r = await records(`/v1/rooms/${encodeURIComponent(roomId)}/participation`, {
      method:'POST',body:{actor,waiting:button.dataset.waiting === 'true'},key:newKey()});
    if (current !== roomId) return;
    status(r.status === 200 ? (button.dataset.waiting === 'true'
      ? `${labelOf(actor)} will wait. A direct request can also resume them.`
      : `${labelOf(actor)} can answer your next request. No new reply was started.`)
      : 'Participation change not confirmed. Checking the saved state.');
    await loadMeeting();
  } finally { participationPending.delete(pending); if (current === roomId) renderParticipation(); }
}

// Records says no connection of this teammate has checked in lately. Not away: one that is unknown here (not in the list), or
// one whose last reply failed, which Records also marks away although its connection works.
function isAway(principal) {
  const p = (meeting?.participants || []).find((m) => m.id === principal);
  return p?.available_here === false || (p?.reach?.state === 'away' && !String(p.reach.reason || '').startsWith('last reply failed'));
}

const UNPROVEN = ['not_proven_with_this_runner', 'runner_changed_since_proof'];     // a retry cannot help; a proof does
function turnLine(t) {
  const who = labelOf(t.addressee);
  const seconds = Math.max(0, Math.floor((Date.now() - Date.parse(t.created)) / 1000));
  const elapsed = Number.isFinite(seconds) ? ` (${seconds}s since your message)` : '';
  switch (t.state) {
    case 'queued': return { text: `${who} is queued…${elapsed}`, wait: true, actions: ['stop'] };
    case 'claimed': case 'running': return { text: `${who} is answering…${elapsed}`, wait: true, actions: ['stop'] };
    case 'recovering': return { text: `Checking ${who}'s saved reply…${elapsed}`, wait: true, actions: ['stop'] };
    case 'cancel_requested': return { text: `Stopping ${who}'s reply…`, wait: true };
    case 'uncertain':
      if (t.disposition === 'stop_unconfirmed') return { text: failureText(who, t.disposition, t.addressee), actions: ['continue'] };
      if (t.disposition === 'confirmed_absent') return { text: `Not answered: ${who}'s worker stopped before answering.`, actions: ['retry', 'continue'] };
      if (['unresolved_started', 'signed_out_after_start'].includes(t.disposition)) return { text: failureText(who, t.disposition, t.addressee), actions: ['attempt', 'continue'] };
      return { text: `Checking whether ${who}'s reply was saved…`, actions: ['continue'] };
    case 'expired': return { text: isAway(t.addressee) ? `Not answered: ${failureText(who, 'agent_not_connected', t.addressee)}`
      : `Not answered: ${who} was busy with an earlier message.`, actions: ['retry', 'continue'] };
    case 'failed': return { text: `Not answered: ${failureText(who, t.disposition, t.addressee)}`, actions: [UNPROVEN.includes(t.disposition) ? 'prove' : 'retry', 'continue'] };
    case 'cancelled':
      if (['budget_exhausted', 'window_expired'].includes(t.disposition) &&
          Date.parse(meeting?.meeting?.window_expires) > Date.now() && meeting?.meeting?.remaining > 0) return null;
      if (t.disposition === 'budget_exhausted') return { text: `${who} has used its ${meeting?.meeting?.max_turns || 20} turns for this hour.`, actions: ['renew'] };
      if (t.disposition === 'window_expired') return { text: `${who}'s hour in this meeting is over.`, actions: ['renew'] };
      if (t.stop_ack === 'worker') return { text: 'Reply stopped.' };
      if (t.stop_ack === 'none') return { text: "Reply fenced; worker didn't confirm the stop." };
      if (t.disposition === 'continued_without') return null;
      if (['paused_by_owner', 'meeting_ended', 'stopped_by_owner', 'resumed'].includes(t.disposition)) return null;
      return { text: `Not answered: ${(t.disposition || 'cancelled').replace(/_/g, ' ')}.`, actions: ['retry', 'continue'] };
    default: return null;
  }
}

function noteLine(n) {
  const f = facilitator();
  const alt = f ? ` ${labelOf(f)} can answer — say @${handle(f)} or leave it unaddressed.` : '';
  if (n.disposition === 'answer_in_private_chat') return `Nothing is approved from a meeting, so nothing was done and ${n.label} is unchanged. Answer it in your private chat with MC or CoS.`;
  // Notes kept from before meetings became talk only.
  if (n.disposition === 'no_such_proposal') return `Nothing named ${n.label} is waiting in this meeting, so nothing was done.`;
  if (n.disposition === 'proposal_expired') return `${n.label} expired, so nothing was done. Ask for it again to get a new code.`;
  if (n.disposition && n.disposition.startsWith('proposal_already_')) return `${n.label} was already ${n.disposition.slice(17)}; nothing new was done.`;
  if (n.disposition === 'wait_needs_choice') return `Not sent to ${n.label}: did you want them to wait? Choose Wait, or select Send to and write a fresh request.`;
  if (n.disposition === 'waiting_by_request') return `${n.label} is waiting as requested. Address them directly to resume.`;
  if (n.disposition === 'no_connector') return `Not sent to ${n.label}: not available in Rooms yet.${alt}`;
  if (n.disposition === 'not_proven') return `Not sent to ${n.label}: not yet proven. Use Invite → Prove first.`;
  if (n.disposition === 'not_invited') return `Not sent to ${n.label}: not invited to this meeting. Use Invite.`;
  return `Not sent to ${n.label}: not in this meeting.`;
}

const settledNotes = [];
function renderTurns() {
  const box = $('[data-rm-turns]'), thread = $('[data-rm-thread]');
  const rows = [];
  let lastMine;
  if (meeting && meeting.room === current) {
    const round = roundLine();
    if (round && !round.over) rows.push({ text: round.text, round: true });
    const latest = new Map();
    for (const t of meeting.turns) if (!latest.has(t.addressee)) latest.set(t.addressee, t);   // newest first
    // An unresolved earlier turn stays visible beside newer ones (review F9).
    const shown = [...meeting.turns.filter((t) => ['uncertain', 'queued', 'claimed', 'running', 'recovering', 'cancel_requested'].includes(t.state) && latest.get(t.addressee) !== t), ...latest.values()];
    for (const t of shown) {
      if (dismissed.has(t.id)) continue;
      // Round turns are summed up in the round line; only those needing an action get their own.
      if (round && round.ids.has(t.id) && !['queued', 'claimed', 'running', 'recovering', 'uncertain', 'failed', 'expired', 'cancelled', 'cancel_requested'].includes(t.state)) continue;
      const line = turnLine(t);
      if (line) rows.push({ ...line, turn: t });
    }
    // Every member of the round has a line of its own: the round's line would only say the same again.
    if (rows[0]?.round && [...round.ids].every((id) => rows.some((row) => row.turn?.id === id))) rows.shift();
    lastMine = [...(room?.events || [])].reverse().find((e) => e.actor === 'robert' && e.kind === 'message');
    for (const n of meeting.routing_notes) if (lastMine && n.trigger_seq === lastMine.seq) rows.push({ text: noteLine(n), note: n });
  }
  const draw = (row) => {
    const p = el('p', { class: 'rm-turn', 'data-rm-turn': row.turn ? row.turn.id : '', 'data-state': row.turn ? row.turn.state : (row.round ? 'round' : 'note') });
    p.append(el('span', {}, row.text));
    if (row.note?.disposition === 'wait_needs_choice') {
      const actor = row.note.addressee, roomId = current;
      const wait = el('button', {type:'button',class:'rm-btn','data-rm-participation-actor':actor,'data-waiting':'true','data-participation-room':roomId}, `Wait ${row.note.label}`);
      const sendTo = el('button', {type:'button',class:'rm-btn'}, `Send to ${row.note.label}`);
      wait.disabled = sendTo.disabled = meetingStale || signedOut || room?.state !== 'active';
      wait.addEventListener('click', () => changeParticipation(wait));
      sendTo.addEventListener('click', () => {
        if (current !== roomId || meetingStale || signedOut || room?.state !== 'active') return;
        targets.clear(); targets.add(actor); requireRecipient = true;
        saveRecovery(); renderTo(); $('[data-rm-input]').focus();
        status(`Write a fresh request for ${row.note.label}. Nothing was resent.`);
      });
      p.append(wait, sendTo);
    }
    if (row.turn?.disposition === 'mc_paused') p.append(el('a', {href: pausedReviewUrl(page.urls.floor), class: 'rm-btn'}, 'Review in Craft'));
    for (const a of row.actions || []) {
      if (a === 'prove') { p.append(proveButton(row.turn.addressee, 'Prove again')); continue; }
      const label = { stop: 'Stop reply', retry: 'Retry', attempt: 'Start a new attempt', continue: `Continue without ${labelOf(row.turn.addressee)}`, end: 'End',
        renew: 'Renew meeting — reset its hour and shared turn budget' }[a];
      p.append(el('button', { type: 'button', class: 'rm-btn', 'data-rm-turn-action': a, 'data-turn': row.turn.id }, label));
    }
    return p;
  };
  // What is over stays with the message it was about, and moves up with it; only what the owner's last message is waiting
  // for stands at the end of the talk (the owner, 31 December: nothing about the agents stays fixed under it).
  keepEnd(() => {
    for (const li of settledNotes.splice(0)) li.remove();
    const after = new Map(), end = [];
    for (const row of rows) {
      const seq = row.turn && !row.wait && row.turn.state !== 'uncertain' && row.turn.trigger_seq < lastMine?.seq ? row.turn.trigger_seq : null;
      const place = seq === null ? null : after.get(seq) || thread.querySelector(`[data-seq="${seq}"]`);
      if (!place) { end.push(draw(row)); continue; }
      const li = el('li', { class: 'rm-settled' });
      li.append(draw(row));
      place.after(li); after.set(seq, li); settledNotes.push(li);
    }
    box.hidden = !end.length;
    box.replaceChildren(...end);
  });
}

async function turnAction(button) {
  const id = button.dataset.turn;
  const action = button.dataset.rmTurnAction;
  if (action === 'stop') {
    const roomId = current; button.disabled = true;
    const r = await records(`/v1/rooms/${encodeURIComponent(roomId)}/turns/${encodeURIComponent(id)}/cancel`, {method:'POST',body:{},key:keyFor(`cancel:${id}`)});
    if (roomId !== current) return;
    status(r.status === 200 ? 'Stop requested. Any external action already started still needs its result checked.' : 'Could not confirm the stop request. Checking status; do not assume the work stopped.');
    await loadMeeting(); return;
  }
  if (action === 'end') { openAct('closed'); return; }
  if (action === 'renew') {
    const r = await records(`/v1/rooms/${encodeURIComponent(current)}/renew`, { method: 'POST', body: {}, key: keyFor(`renew:${id}`) });
    if (r.status !== 200) { status(`Not renewed: ${r.body.error || 'Rooms answered with an error'}.`); return; }
    status('Meeting renewed with a fresh turn budget. Send a new message to continue.');
    for (const t of meeting?.turns || []) if (['window_expired', 'budget_exhausted'].includes(t.disposition)) dismissed.add(t.id);
    await loadMeeting();
    return;
  }
  if (action === 'continue') {
    const t = meeting.turns.find((x) => x.id === id);
    if (!t) return;
    const roomId = current;
    button.disabled = true;
    if (['queued', 'claimed', 'running', 'recovering'].includes(t.state)) {
      const r = await records(`/v1/rooms/${encodeURIComponent(roomId)}/turns/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: {}, key: keyFor(`cancel:${id}`) });
      if (current !== roomId) return;
      if (![200, 201].includes(r.status)) { button.disabled = false; status('Could not confirm the request to stop. Your draft is kept.'); return; }
    }
    // Acknowledge the displayed failures for this teammate together, but keep their records intact.
    for (const prior of meeting.turns) if (prior.addressee === t.addressee &&
        ['uncertain', 'failed', 'expired', 'cancelled'].includes(prior.state)) dismissed.add(prior.id);
    dismissed.add(id);
    skippedRecipients.add(t.addressee);
    const others = meeting.participants.filter(p => p.teammate && p.rsvp === 'accepted' && !skippedRecipients.has(p.id));
    targets.delete(t.addressee);
    if (!targets.size) others.forEach(p => targets.add(p.id));
    requireRecipient = true;
    saveRecovery(); renderTo(); renderTurns();
    status(`Continuing without ${labelOf(t.addressee)}. Earlier attempts stay in the record. ` +
      (targets.size ? 'The To menu shows who will answer next; mentions can add recipients.' : 'Choose another person in To before sending.'));
    return;
  }
  // Retry / a new attempt may use a second turn: one more click confirms it.
  if (button.dataset.armed !== 'yes') {
    button.dataset.armed = 'yes';
    button.textContent = 'Confirm: may use a second turn';
    return;
  }
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/turns/${encodeURIComponent(id)}/retry`, { method: 'POST', body: { confirm: true }, key: keyFor(`retry:${id}`) });
  status(r.status === 201 || r.status === 200 ? '' : `Not retried: ${r.body.error || 'Rooms answered with an error'}.`);
  await loadMeeting();
}

// Who hears you (Review 06): one "To: Everyone ▾" in the composer, in place of the row of buttons. It holds exactly the
// buttons it replaces, so a send is unchanged: Everyone picks every teammate (subject to named addressees and waiting controls); one name picks
// that one; a named addressee narrows a group selection; no selection uses the message's addressees, or the room for an open question.
function renderTo() {
  const box = $('[data-rm-to]');
  const mates = (meeting?.room === current ? meeting.participants : []).filter((p) => p.teammate && p.rsvp === 'accepted');
  for (const id of targets) if (!mates.some((p) => p.id === id)) targets.delete(id);
  const selected = mates.filter((p) => targets.has(p.id));
  box.hidden = !mates.length || !room || room.state === 'closed';
  const wasOpen = box.querySelector('[data-rm-picker]')?.open;
  const menuWasOpen = box.querySelector('[data-rm-to-menu]')?.open;
  const priorSearch = box.querySelector('[data-rm-to-search]');
  const searchFocused = priorSearch && document.activeElement === priorSearch;
  const selection = searchFocused ? [priorSearch.selectionStart, priorSearch.selectionEnd] : null;
  const chips = mates.map((p) => el('button', {
    type: 'button', class: 'rm-chip', 'data-rm-to-chip': p.id, 'aria-pressed': String(targets.has(p.id)),
    title: `${targets.has(p.id) ? 'Remove' : 'Add'} ${p.label}` }, p.label));
  const all = mates.length > 0 && selected.length === mates.length;
  // FF-09: with two teammates, "Everyone" reads as "Both": the one way (besides naming them) to have both answer.
  const everyone = mates.length === 2 ? 'Both' : 'Everyone';
  const said = !selected.length ? (requireRecipient ? 'Choose recipient' : 'Automatic') : all ? (mates.length > 1 ? everyone : shortName(mates[0].id, mates[0].label))
    : selected.map((p) => shortName(p.id, p.label)).join(', ');
  const controls = [el('button', { type: 'button', class: 'rm-chip rm-to-all', 'data-rm-to-all': true,
      'aria-pressed': String(all) }, everyone)];
  if (mates.length > 5) {
    const picker = el('details', { 'data-rm-picker': true, class: 'rm-picker' });
    picker.open = !!wasOpen;
    picker.append(el('summary', {}, `Choose people (${selected.length} selected)`));
    const search = el('input', { type: 'search', 'data-rm-to-search': true, 'aria-label': 'Find a recipient', placeholder: 'Find a person…' });
    search.value = recipientFilter;
    const list = el('div', { class: 'rm-picker-list' });
    list.append(...chips);
    picker.append(search, list);
    controls.push(picker);
  } else controls.push(...chips);
  controls.push(el('button', { type: 'button', class: 'rm-btn rm-to-clear', 'data-rm-to-clear': true }, 'Automatic'));
  controls.push(el('span', { class: 'small rm-to-hint', 'aria-live': 'polite' }, selected.length
    ? (all ? `${everyone} answer and discuss. Name someone — typed or spoken — to have them act.` : `${selected.map((p) => p.label).join(', ')} selected to answer.`)
    : requireRecipient ? 'Choose who should answer before sending. Your draft is kept.'
      : mates.length > 1 ? `Automatic: one teammate answers — CoS for planning and how things work, MC for build and technical. Name someone, or choose ${everyone}, for more.`
        : 'Address a teammate by name, or ask the room. Name someone — typed or spoken — to have them act.'));
  const menu = el('details', { class: 'rm-to-menu', 'data-rm-to-menu': true });
  menu.open = !!menuWasOpen;
  const sum = el('summary', { class: 'rm-to-sum', 'aria-label': `Send to: ${said}`, title: 'Who hears you' });
  sum.append(el('span', { class: 'rm-to-word' }, 'To:'), ' ', el('b', { 'data-rm-to-said': true }, said), el('span', { 'aria-hidden': 'true' }, ' ▾'));
  const body = el('div', { class: 'rm-to-body', role: 'group', 'aria-label': 'Send to' });
  body.append(...controls);
  menu.append(sum, body);
  box.replaceChildren(menu);
  filterRecipients();
  if (searchFocused) {
    const search = box.querySelector('[data-rm-to-search]');
    search?.focus();
    if (search && selection[0] !== null) search.setSelectionRange(...selection);
  }
}

function filterRecipients() {
  for (const chip of $$('[data-rm-to-chip]')) chip.hidden = !chip.textContent.toLocaleLowerCase().includes(recipientFilter.toLocaleLowerCase());
}

function renderControls() {
  const box = $('[data-rm-controls]');
  box.hidden = !room || signedOut || room.state === 'closed' || cfg.state !== 'on';
  const invite = $('[data-rm-menu-invite]');
  if (invite) invite.disabled = box.hidden;
  if (!room) return;
  $('[data-rm-pause]').textContent = room.state === 'paused' ? 'Resume' : 'Pause';
  $('[data-rm-stop]').disabled = room.state !== 'active';
}

function openAct(next) {
  pendingAct = next;
  const form = $('[data-rm-act]');
  form.hidden = false;
  $('[data-rm-act-label]').textContent = next === 'closed' ? 'End the meeting: a closing note for the record'
    : next === 'paused' ? 'Pause: why? (a note for the record)' : 'Resume: a note for the record';
  $('[data-rm-act-confirm]').textContent = next === 'closed' ? 'End meeting' : next === 'paused' ? 'Pause' : 'Resume';
  $('[data-rm-act-note]').focus();
}

async function setState(next, note) {
  const name = `state:${current}:${room.version}:${next}`;
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/state`, { method: 'POST',
    body: { state: next, version: room.version, checkpoint: note }, key: keyFor(name) });
  if (r.status === 200) { status(''); await loadRoom(current); return true; }
  status(`Not changed: ${r.body.error || 'Rooms answered with an error'}.`);
  return false;
}

async function stopAll() {
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/stop`, { method: 'POST', body: {}, key: keyFor(`stop:${current}:${room.version}`) });
  if (r.status === 200) { await loadRoom(current); status('Stop requested; the meeting is paused. Each reply shows when it has actually stopped.'); }
  else status(`Not stopped: ${r.body.error || 'Rooms answered with an error'}.`);
}

// ── Invite and Prove (M1: first use is explicit and server-enforced) ────────
async function loadCards() {
  const r = await records('/v1/teammates');
  cards = r.status === 200 ? r.body.teammates : [];
  return cards;
}

const PROOF_COST = 'one paid turn, needs your OK';
const proofState = new Map();     // principal -> 'armed' | 'running' (#548: the same button in the dialog and the meeting)
let proofNote = null;             // { room, text }: the meeting page's line about a proof in progress or one that failed

function cardState(c) {
  // The connector says the proof on record is not for the program it runs now: it stays away until proven again.
  if (c.proven_at && c.proof_needed_here) return `Proven ${when(c.proven_at)} with another runner — Prove again (${PROOF_COST})`;
  return c.proven_at ? `Proven ${when(c.proven_at)}` : `Not yet proven here — Prove first (${PROOF_COST})`;
}

function proveButton(principal, label, thenInvite = false) {
  const state = proofState.get(principal);
  return el('button', { type: 'button', class: 'rm-btn', 'data-rm-prove': principal, 'data-rm-then-invite': thenInvite ? 'yes' : null,
    disabled: state === 'running' ? '' : null },
  state === 'armed' ? 'Confirm: use one paid turn' : state === 'running' ? 'Proving…' : label);
}

async function openInvite() {
  await loadCards();
  renderCards();
  $('[data-rm-invite-status]').textContent = '';
  $('[data-rm-invite-dialog]').showModal();
}

function renderCards() {
  const list = $('[data-rm-cards]');
  const inRoom = new Map((meeting?.participants || []).map((p) => [p.id, p]));
  const open = Boolean(room) && room.state !== 'closed';
  list.replaceChildren(...cards.map((c) => {
    const li = el('li', { class: 'rm-card-row', 'data-rm-card': c.principal });
    const member = inRoom.get(c.principal);
    // FF-05: a teammate no connector reaches on this host is shown, not offered: its invite could only time out.
    const unavailable = c.available_here === false;
    li.append(el('strong', {}, c.label), el('span', { class: 'small', 'data-rm-card-state': true },
      unavailable ? 'Not available here: no connector reaches it on this host' : c.connected ? cardState(c) : 'No connector in Rooms yet'));
    const invited = member && member.rsvp !== 'declined';
    if (unavailable && !invited) return li;
    if (c.connected && c.proven_at && c.proof_needed_here && !unavailable) {
      // 31 December: "I didn't see Invite". One press proves it and brings it into this meeting, as for a first proof.
      li.append(!invited && open ? proveButton(c.principal, 'Prove again, then invite', true) : proveButton(c.principal, 'Prove again'));
      return li;
    }
    if (c.connected && !c.proven_at && !unavailable) {
      // #548: an unproven teammate is never invited into a silent wait. One button proves it (with Robert's OK for
      // the paid turn) and invites it in the same flow; it joins as soon as the proof is answered.
      if (invited && member.rsvp !== 'accepted') { li.append(proveButton(c.principal, 'Prove first')); return li; }
      if (!invited && open) { li.append(proveButton(c.principal, 'Prove first, then invite', true)); return li; }
      if (!invited) { li.append(proveButton(c.principal, 'Prove first')); return li; }
    }
    li.append(el('button', { type: 'button', class: 'rm-btn', 'data-rm-invite-card': c.principal, disabled: invited || !open ? '' : null },
      invited ? (member.rsvp === 'accepted' ? 'In this meeting' : 'Invited') : 'Invite'));
    return li;
  }));
  if (!cards.length) list.append(el('li', { class: 'small' }, 'No teammate cards yet. A teammate needs a card and a connector before it can join.'));
}

async function inviteCard(principal) {
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/invite`, { method: 'POST', body: { actor: principal }, key: keyFor(`invite:${current}:${principal}`) });
  const out = $('[data-rm-invite-status]');
  if (r.status !== 201 && r.status !== 200) { out.textContent = `Not invited: ${r.body.error || 'Rooms answered with an error'}.`; return; }
  const rsvp = r.body.result.rsvp;
  const name = (cards.find((c) => c.principal === principal) || {}).label || principal;
  await loadMeeting();                          // its connection as Records sees it now, before saying when it joins
  out.textContent = rsvp.rsvp === 'accepted' ? `${name} joined.` : rsvp.rsvp_reason === 'not_proven'
    ? `${name} is invited and joins once proven: Prove first (${PROOF_COST}).` : isAway(principal)
      ? `${name} is invited, but it is not connected right now. It joins when its connection is back; until then it cannot answer.`
      : `${name} is invited and joins within a few seconds.`;
  renderCards();
}

// #548: in the meeting itself, an invited teammate that is not proven says so and offers Prove first right here.
function renderProofNeeded() {
  const box = $('[data-rm-proof-needed]');
  if (!box) return;
  const waiting = meeting?.room === current && room?.id === current && room.state !== 'closed' && !signedOut
    ? meeting.participants.filter((p) => p.teammate && p.needs_proof && p.available_here !== false) : [];
  const said = proofNote && proofNote.room === current ? proofNote.text : '';
  box.hidden = !waiting.length && !said;
  box.replaceChildren(...waiting.map((p) => {
    const row = el('p', { class: 'rm-proof-row', 'data-rm-proof-for': p.id });
    row.append(el('span', {}, `${p.label} has not been proven on this host yet, so it cannot join. Proving it asks one question: ${PROOF_COST}. `),
      proveButton(p.id, 'Prove first'));
    return row;
  }), el('p', { class: 'small', 'data-rm-proof-status': true, role: 'status' }, said));
}

function rerenderProof() {
  renderTurns();
  if ($('[data-rm-invite-dialog]').open) renderCards();
  renderProofNeeded();
}

function proofReport(fromDialog) {
  const roomId = current;
  return (text, done = false) => {
    if (fromDialog) { $('[data-rm-invite-status]').textContent = text; return; }
    // On the meeting page a success is said once in the status line; progress and failures stay by the button.
    proofNote = done ? null : { room: roomId, text };
    if (done && current === roomId) status(text);
    renderProofNeeded();
  };
}

async function prove(button, fromDialog = true) {
  const principal = button.dataset.rmProve;
  if (proofState.get(principal) === 'running') return;
  if (proofState.get(principal) !== 'armed') { proofState.set(principal, 'armed'); rerenderProof(); return; }
  proofState.set(principal, 'running');
  rerenderProof();
  const report = proofReport(fromDialog);
  try {
    await loadCards();                          // whether this is a second proof is read now, not when the list was opened
    await runProof(principal, button.dataset.rmThenInvite === 'yes', report);
  }
  finally { proofState.delete(principal); await loadCards(); rerenderProof(); }
}

async function runProof(principal, thenInvite, report) {
  const card = cards.find((c) => c.principal === principal) || {};
  const name = card.label || principal;
  // Proving again: the old proof is still on record, so success is this proof turn's own answer, not proven_at.
  const again = Boolean(card.proven_at && card.proof_needed_here);
  const roomId = current;
  if (thenInvite && roomId) {
    // Invite first: the invitation waits on the proof, so the teammate joins the moment it is proven.
    const inv = await records(`/v1/rooms/${encodeURIComponent(roomId)}/invite`, { method: 'POST', body: { actor: principal }, key: keyFor(`invite:${roomId}:${principal}`) });
    if (inv.status !== 201 && inv.status !== 200) { report(`Not invited: ${inv.body.error || 'Rooms answered with an error'}. No proof was started.`); return; }
    await loadMeeting();
  }
  const r = await records(`/v1/teammates/${encodeURIComponent(principal)}/prove`, { method: 'POST', body: { confirm: true }, key: keyFor(`prove:${principal}`) });
  if (r.status !== 202 && r.status !== 200) { report(`Proof not started: ${r.body.error || 'Rooms answered with an error'}.`); return; }
  report(`Proving ${name}: one question, one reply…`);
  const until = Date.now() + 240000;              // the turn limit (180 s) plus recovery
  while (Date.now() < until) {
    await new Promise((done) => { window.setTimeout(done, 2000); });
    const s = await records(`/v1/teammates/${encodeURIComponent(principal)}/prove`);
    if (s.status !== 200) continue;
    if (again ? (s.body.proof_room === r.body.result?.proof_room && s.body.turn?.state === 'committed') : s.body.proven_at) {
      keys.delete(`prove:${principal}`);
      const inMeeting = roomId && (meeting?.participants || []).some((p) => p.id === principal && p.rsvp !== 'declined');
      report(inMeeting ? `${name} is proven (${when(s.body.proven_at)}) and joins this meeting in a few seconds.`
        : `${name} is proven (${when(s.body.proven_at)}). Invite it to a meeting when you need it.`, true);
      await loadMeeting();
      return;
    }
    const t = s.body.turn;
    if (t && ['failed', 'cancelled', 'expired', 'uncertain', 'abandoned'].includes(t.state)) {
      keys.delete(`prove:${principal}`);
      report(`The proof did not finish. ${failureText(name, t.disposition || t.state, principal)} You can try again.`);
      return;
    }
  }
  report(`${name} has not answered the proof yet. Its worker may be away; you can close this and check later.`);
}

// ── New conversation and Continue conversation ──────────────────────────────
async function openNew() {
  if (cfg.state !== 'on' || cfg.access === 'no_access' || signedOut) { status('Room creation is unavailable on this portal.'); return; }
  if (createdMeeting) { window.location.search = roomQuery(createdMeeting); return; }
  roomSidebar?.closeDrawer(true);
  await loadCards();
  const box = $('[data-rm-new-cards]');
  box.replaceChildren(...cards.filter((c) => ['mc','cos'].includes(c.principal)).map((c) => {
    const label = el('label', { class: 'rm-new-card' });
    label.append(el('input', { type: 'checkbox', value: c.principal, 'data-rm-new-card': c.principal, checked: '', hidden: '' }),
      el('span', {}, ` ${c.label} · ${!c.connected ? 'connection pending' : c.proven_at ? 'available' : `needs a proof first (${PROOF_COST}); you can prove it in the meeting`}`));
    return label;
  }));
  if (!box.children.length) box.append(el('p', { class: 'small' }, 'No teammate is connected yet; you can still record a conversation.'));
  $('[data-rm-new-status]').textContent = '';
  $('[data-rm-new-create]').disabled = false;
  $('[data-rm-new-dialog]').showModal();
  $('[data-rm-new-title]').focus();
}

async function createNew() {
  if (creatingMeeting) return;
  if (createdMeeting) { window.location.search = roomQuery(createdMeeting); return; }
  creatingMeeting = true;
  $('[data-rm-new-create]').disabled = true;
  try { await createMeeting(); }
  finally { creatingMeeting = false; $('[data-rm-new-create]').disabled = Boolean(createdMeeting); }
}

async function createMeeting() {
  if (cfg.state !== 'on' || cfg.access === 'no_access' || signedOut) { $('[data-rm-new-status]').textContent = 'Room creation is unavailable on this portal. Your draft is kept.'; return; }
  const title = $('[data-rm-new-title]').value.trim() || `Guild meeting · ${new Date().toLocaleDateString()}`;
  const purpose = $('[data-rm-new-purpose]').value.trim() || 'Guild sync';
  const out = $('[data-rm-new-status]');
  if (!title || !purpose) { out.textContent = 'A title and a purpose are needed: both go on the record.'; return; }
  const name = `new:${title}:${purpose}`;
  const r = await records('/v1/rooms', { method: 'POST', body: { title, purpose, mode: 'meeting', recording_acknowledged: true }, key: keyFor(name) });
  if (r.status !== 201 && r.status !== 200) { out.textContent = `Not started: ${r.body.message || r.body.error || 'Rooms could not create the conversation. Your draft is kept'}.`; return; }
  const id = r.body.result.id;
  createdMeeting = id;
  const invitations = [];
  for (const box of $$('[data-rm-new-card]')) {
    if (!box.checked) continue;
    const invitation = await records(`/v1/rooms/${encodeURIComponent(id)}/invite`, { method: 'POST', body: { actor: box.value }, key: keyFor(`invite:${id}:${box.value}`) });
    if (![200, 201].includes(invitation.status)) invitations.push(`${box.value}: ${invitation.body.error || 'connection unavailable'}`);
  }
  keys.delete(name);
  if (invitations.length) {
    out.textContent = `Meeting created. Member connection needs attention: ${invitations.join('; ')}.`;
    const join = el('a', {href:roomQuery(id),class:'btn'}, 'Open meeting');
    out.append(join);
    $('[data-rm-new-create]').disabled = true;
    return;
  }
  window.location.search = roomQuery(id);
}

async function continueConversation() {
  const r = await records(`/v1/rooms/${encodeURIComponent(current)}/continue`, { method: 'POST', body: {}, key: keyFor(`continue:${current}`) });
  if (r.status === 201 || r.status === 200) window.location.search = `?room=${encodeURIComponent(r.body.result.session_id)}`;
  else status(`Not continued: ${r.body.error || 'Rooms answered with an error'}.`);
}

// ── @ suggestions ───────────────────────────────────────────────────────────
function mentionFragment(input) {
  const before = input.value.slice(0, input.selectionStart);
  const m = before.match(/(^|\s)@([A-Za-z0-9_-]*)$/);
  return m ? { start: before.length - m[2].length - 1, text: m[2].toLowerCase() } : null;
}

function renderMentions() {
  const input = $('[data-rm-input]');
  const list = $('[data-rm-mentions]');
  const frag = mentionFragment(input);
  const people = (meeting?.participants || []).filter((p) => p.id !== 'robert');
  const joined = people.filter((p) => p.teammate && p.rsvp === 'accepted');
  const options = joined.length >= 2 ? [{ id: 'everyone', label: 'everyone (one turn each, in order)' }, ...people] : people;
  const hits = frag ? options.filter((p) => p.id.startsWith(frag.text) || p.label.toLowerCase().startsWith(frag.text)) : [];
  list.hidden = !hits.length;
  list.replaceChildren(...hits.map((p) => h('li', { role: 'option' }, el('button', { type: 'button', 'data-rm-mention': p.id }, `@${handle(p.id)} · ${p.label}`))));
}

function insertMention(id) {
  const input = $('[data-rm-input]');
  const frag = mentionFragment(input);
  if (!frag) return;
  const end = input.selectionStart;
  input.value = `${input.value.slice(0, frag.start)}@${handle(id)} ${input.value.slice(end)}`;
  store.set(draftKey(), input.value);
  $('[data-rm-mentions]').hidden = true;
  input.focus();
}

function heartbeat() {
  if (!current || signedOut || document.hidden || !room || room.state === 'closed') return;
  records(`/v1/rooms/${encodeURIComponent(current)}/presence`, { method: 'PUT', body: { kind: 'here' } });
}

function bindMeeting() {
  $('[data-rm-new]').addEventListener('click', openNew);
  $('[data-rm-new-cancel]').addEventListener('click', () => $('[data-rm-new-dialog]').close());
  $('[data-rm-start]').addEventListener('click', openNew);
  $('[data-rm-new-form]').addEventListener('submit', (e) => { e.preventDefault(); createNew(); });
  $('[data-rm-invite]').addEventListener('click', openInvite);
  $('[data-rm-dialog-close]').addEventListener('click', () => $('[data-rm-invite-dialog]').close());
  $('[data-rm-proof-needed]').addEventListener('click', (e) => {
    const p = e.target.closest('[data-rm-prove]');
    if (p) prove(p, false);
  });
  $('[data-rm-cards]').addEventListener('click', (e) => {
    const p = e.target.closest('[data-rm-prove]');
    if (p) { prove(p); return; }
    const i = e.target.closest('[data-rm-invite-card]');
    if (i) inviteCard(i.dataset.rmInviteCard);
  });
  $('[data-rm-pause]').addEventListener('click', () => openAct(room.state === 'paused' ? 'active' : 'paused'));
  $('[data-rm-end]').addEventListener('click', () => openAct('closed'));
  $('[data-rm-stop]').addEventListener('click', stopAll);
  $('[data-rm-act-cancel]').addEventListener('click', () => { $('[data-rm-act]').hidden = true; pendingAct = null; });
  $('[data-rm-act]').addEventListener('submit', async (e) => {
    e.preventDefault();
    const note = $('[data-rm-act-note]').value.trim();
    if (!note || !pendingAct) return;
    if (await setState(pendingAct, note)) { $('[data-rm-act]').hidden = true; $('[data-rm-act-note]').value = ''; pendingAct = null; }
  });
  $('[data-rm-people]').addEventListener('click', e => { const b = e.target.closest('[data-rm-participation-actor]'); if (b) changeParticipation(b); });
  $('[data-rm-turns]').addEventListener('click', (e) => { const b = e.target.closest('[data-rm-turn-action]'); if (b) turnAction(b); });
  $('[data-rm-scroll]').addEventListener('click', (e) => { const p = e.target.closest('[data-rm-turn] [data-rm-prove]'); if (p) prove(p, false); });
  $('[data-rm-continue]').addEventListener('click', continueConversation);
  $('[data-rm-to]').addEventListener('click', (e) => {
    const b = e.target.closest('[data-rm-to-chip], [data-rm-to-all], [data-rm-to-clear]');
    if (!b) return;
    if (b.hasAttribute('data-rm-to-all')) {
      targets.clear();
      for (const p of meeting?.participants || []) if (p.teammate && p.rsvp === 'accepted') targets.add(p.id);
    } else if (b.hasAttribute('data-rm-to-clear')) targets.clear();
    else if (targets.has(b.dataset.rmToChip)) targets.delete(b.dataset.rmToChip);
    else targets.add(b.dataset.rmToChip);
    // An explicit recipient choice replaces the local continue-without preference.
    requireRecipient = false; skippedRecipients.clear(); saveRecovery();
    const id = b.dataset.rmToChip;
    const attr = b.hasAttribute('data-rm-to-all') ? 'data-rm-to-all' : 'data-rm-to-clear';
    renderTo();
    const replacement = id ? $$('[data-rm-to-chip]').find((n) => n.dataset.rmToChip === id) : $(`[${attr}]`);
    replacement?.focus();
  });
  $('[data-rm-to]').addEventListener('input', (e) => {
    if (!e.target.hasAttribute('data-rm-to-search')) return;
    recipientFilter = e.target.value;
    filterRecipients();
  });
  const input = $('[data-rm-input]');
  input.addEventListener('input', renderMentions);
  input.addEventListener('keyup', (e) => { if (e.key === 'Escape') $('[data-rm-mentions]').hidden = true; });
  $('[data-rm-mentions]').addEventListener('click', (e) => { const b = e.target.closest('[data-rm-mention]'); if (b) insertMention(b.dataset.rmMention); });
  here = window.setInterval(heartbeat, 30000);
  document.addEventListener('visibilitychange', heartbeat);
}

// ── who can use Rooms (the owner's switch; the server keeps the data, audited) ──
const ACCESS_WORDS = { granted: 'On', none: 'Off', withdrawn: 'Off', pending: 'Setting up, try again' };

async function loadAccess() {
  const box = $('[data-rm-access]');
  if (!box || cfg.state !== 'on' || cfg.access !== 'ok') return;
  const r = await apiGet('/rooms/access');
  if (!r.ok || !r.body || !r.body.enabled) return;
  const list = $('[data-rm-access-list]');
  list.replaceChildren(...r.body.accounts.map((a) => {
    const on = a.state === 'granted';
    const btn = el('button', { type: 'button', class: 'rm-btn', 'data-rm-access-toggle': a.username, 'data-rm-access-want': on ? 'withdraw' : 'grant' },
      a.is_owner ? 'Owner' : on ? 'Withdraw' : a.state === 'pending' ? 'Try again' : 'Switch on');
    btn.disabled = a.is_owner;
    return h('li', { 'data-rm-access-row': a.username }, el('span', {}, `${a.label}`), el('small', {}, ` ${a.tier || ''} · ${a.is_owner ? 'On (owner)' : ACCESS_WORDS[a.state] || a.state} `), btn);
  }));
  box.hidden = false;
}

async function toggleAccess(btn) {
  const status = $('[data-rm-access-status]');
  const want = btn.dataset.rmAccessWant;
  btn.disabled = true;
  const r = await apiPost(`/rooms/access/${want}`, { username: btn.dataset.rmAccessToggle, idempotency_key: newKey() });
  status.hidden = false;
  status.textContent = r.ok ? (want === 'grant' ? 'Rooms switched on.' : 'Rooms withdrawn.') : ((r.body && r.body.message) || 'Nothing was changed.');
  await loadAccess();
}

async function loadAgents() {
  const list = $('[data-rm-agents-list]');
  const status = $('[data-rm-agents-status]');
  if (!list) return;
  const r = await apiGet('/rooms/agents');
  if (!r.ok || !Array.isArray(r.body.agents)) { status.textContent = 'Agent approvals are unavailable.'; return; }
  const words = {active: 'Approved', pending: 'Setting up', off: 'Off', legacy: 'Legacy access — not adopted'};
  list.replaceChildren(...r.body.agents.map(a => {
    const on = a.state === 'active' || a.state === 'pending';
    const toggle = el('button', {type:'button', class:'rm-btn'}, on ? 'Switch off' : 'Approve');
    const brief = el('textarea', {'aria-label': `${a.label} standing brief`, rows:'3', maxlength:'8000'});
    brief.value = a.brief || '';
    // Issue 1042: where no installer can complete the setup, approving would only cut the agent off. Not offered.
    const noInstaller = !on && a.can_install === false;
    toggle.disabled = noInstaller;
    if (noInstaller) toggle.title = 'Not available here: no installer on this host can complete the setup.';
    toggle.addEventListener('click', async () => {
      toggle.disabled = true;
      const changed = await apiPost(`/rooms/agents/${a.agent}`, {enabled: !on, ...(!on ? {brief:brief.value} : {}), idempotency_key:newKey()});
      const resultText = changed.ok ? (on ? 'Rooms access revoked.' : 'Current Rooms access has ended. It returns when the installer finishes.') : (changed.body?.message || 'Change unconfirmed. Refresh before retrying.');
      await loadAgents();
      status.textContent = resultText;
    });
    const saveBrief = el('button', {type:'button', class:'rm-btn'}, 'Save brief');
    saveBrief.hidden = a.state === 'legacy';
    saveBrief.disabled = a.state === 'pending';
    brief.disabled = a.state === 'pending';
    saveBrief.addEventListener('click', async () => {
      saveBrief.disabled = true;
      const changed = await apiPost(`/rooms/agents/${a.agent}/brief`, {brief:brief.value, idempotency_key:newKey()});
      if (changed.ok) await loadAgents();
      else saveBrief.disabled = false;
      status.textContent = changed.ok ? 'Brief saved for the next turn. Access is unchanged.' : (changed.body?.message || 'Brief change unconfirmed.');
    });
    const pending = a.state === 'pending' ? ' · pending '+Math.max(0,Math.floor((Date.now()-Date.parse(a.changed_at))/60000))+' min; Rooms access paused' : '';
    const legacyOff = el('button', {type:'button', class:'rm-btn'}, 'Switch off legacy access');
    legacyOff.hidden = a.state !== 'legacy';
    legacyOff.addEventListener('click', async () => {
      legacyOff.disabled = true;
      const changed = await apiPost(`/rooms/agents/${a.agent}`, {enabled:false, idempotency_key:newKey()});
      await loadAgents();
      status.textContent = changed.ok ? 'Legacy Rooms access revoked.' : (changed.body?.message || 'Change unconfirmed. Refresh before retrying.');
    });
    return h('li', {}, el('strong', {}, a.label), el('p', {class:'small'}, `${words[a.state] || 'Unknown'} · ${a.availability || 'Unknown'}${pending}${noInstaller ? ' · approval cannot be set up on this host; present access is unchanged' : ''}`),
      el('p', {class:'small'}, `Files: attachment metadata only; image understanding not delivered.${a.brief_hash ? ' Brief '+a.brief_hash.slice(0,12) : ''}`), brief, saveBrief, toggle, legacyOff);
  }));
  status.textContent = 'Approval lasts until switched off. Offline agents remain approved.';
}

// ── Hand to agents (#298, G1): the owner's own message becomes a ledger request, by one click ──
let handoffSeq = null;

function openHandoff(btn) {
  const dlg = $('[data-rm-handoff-dialog]');
  handoffSeq = Number(btn.dataset.rmHandoff);
  $('[data-rm-handoff-quote]').textContent = btn.dataset.rmHandoffText || '';
  for (const c of $$('[data-rm-handoff-agent]')) c.checked = false;
  $('[data-rm-handoff-scope]').value = 'Spec, build and review as discussed; Dev only; nothing to production; no push or merge.';
  $('[data-rm-handoff-tickets]').value = '';
  $('[data-rm-handoff-status]').textContent = '';
  $('[data-rm-handoff-send]').disabled = false;
  if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');
}

async function sendHandoff(e) {
  e.preventDefault();
  const status = $('[data-rm-handoff-status]');
  const agents = $$('[data-rm-handoff-agent]').filter((c) => c.checked).map((c) => c.value);
  if (!agents.length) { status.textContent = 'Choose Claude Code and/or Codex.'; return; }
  const send = $('[data-rm-handoff-send]');
  send.disabled = true;
  const r = await apiPost('/rooms/handoff', { room: current, seq: handoffSeq, agents, scope: $('[data-rm-handoff-scope]').value, tickets: $('[data-rm-handoff-tickets]').value, idempotency_key: newKey() });
  if (!r.ok) { status.textContent = (r.body && r.body.message) || 'Nothing was sent.'; send.disabled = false; return; }
  const lines = (r.body.handed || []).map((m) => (m.ok === true ? `${m.name}: request ${m.request_id} ${m.created ? 'recorded' : 'was already recorded'}; ${m.listening ? 'a listener is running' : 'no listener seen just now'}. Nothing is delivered until it picks it up.`
    : `${m.name}: ${m.error || 'not sent'}.`));
  status.textContent = lines.join(' ') + ' Pickup, questions, reports and failures will be posted in this meeting as platform updates.';
  announce(status.textContent);
  handoffOpen.add(current);
  reportHandoffs(current);
}

// The room hears what really happened to the work handed over: asked once when a room is opened and every poll while any handoff is still open. The server posts each milestone
// once (its own record and an idempotency key), so reloads, a second tab and retries add nothing.
const handoffOpen = new Set();
async function reportHandoffs(id) {
  if (!id || cfg.access === 'no_access') return;
  const r = await apiPost('/rooms/handoff/sync', { room: id, idempotency_key: newKey() });
  if (!r.ok || !r.body) return;
  if (r.body.open > 0) handoffOpen.add(id); else handoffOpen.delete(id);
  if (r.body.posted > 0 && current === id) loadRoom(id);
}

export function initRooms(p) {
  page = p;
  const raw = document.getElementById('rooms-data');
  if (!raw || !$('[data-rm]')) return;
  cfg = JSON.parse(raw.textContent);
  bind();
  bindMeeting();
  loadAll();
  loadAccess();
  loadAgents();
  const threadEl = $('[data-rm-thread]');
  if (threadEl) threadEl.addEventListener('click', (e) => { const b = e.target.closest('[data-rm-handoff]'); if (b) openHandoff(b); });
  if (threadEl) threadEl.addEventListener('click', (e) => { const b = e.target.closest('[data-rm-turn-action]'); if (b) turnAction(b); });
  const hform = $('[data-rm-handoff-form]');
  if (hform) { hform.addEventListener('submit', sendHandoff); $('[data-rm-handoff-cancel]').addEventListener('click', () => $('[data-rm-handoff-dialog]').close()); }
  const agentsBox = $('[data-rm-agents]');
  if (agentsBox) agentsBox.addEventListener('toggle', () => { if (agentsBox.open) loadAgents(); });
  const accessBox = $('[data-rm-access]');
  if (accessBox) accessBox.addEventListener('click', (e) => { const b = e.target.closest('[data-rm-access-toggle]'); if (b) toggleAccess(b); });
  // Back on the tab: read the room at once, not at the next 15-second poll (hidden tabs do not poll) (Robert, 7 Nov).
  document.addEventListener('visibilitychange', () => { if (!document.hidden && current && !signedOut) loadRoom(current); });
  poll = window.setInterval(() => { if (!document.hidden && current && !signedOut) { if (handoffOpen.has(current)) reportHandoffs(current); loadRoom(current); const a=$('[data-rm-agents]'); if (a && a.open && !a.contains(document.activeElement)) loadAgents(); } }, 15000);
}

export const _forTests = { stop: () => { window.clearInterval(poll); window.clearInterval(here); window.clearTimeout(fast); } };
