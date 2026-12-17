// The thread page: reads what is new every 1.5 s (10 s while the tab is hidden) and adds the owner's notes.
const api = document.body.dataset.api;
const $ = id => document.getElementById(id);
let after = 0;
let names = {};
let pending = null;                       // the note being sent keeps its id until the server confirms it
let shownTo = 0;                          // the last number on screen
let toldTo = 0;                           // the last number reported as shown
let timer = null;
let busy = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

let lastSaid = null;

function line(m) {
  const li = el('li', m.kind === 'system' ? 'system' : (m.author === 'owner' ? 'owner' : ''));
  if (m.kind === 'system') {
    li.textContent = m.body.replace(/^(\S+)/, who => names[who] || who);
    return li;
  }
  const meta = el('div', 'meta');
  meta.append(`#${m.no} `, el('span', 'who', names[m.author] || m.author));
  const what = { proposal: 'proposes', decision: 'decided', approval: 'decided', result: 'reports', request: 'asked for this', note: 'added', ask: `asks ${names[m.target] || m.target}`, answer: `answered #${m.reply_no}` };
  meta.append(` ${what[m.kind] || m.kind} · ${new Date(m.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`);
  // An ask usually repeats the owner's words just above it: say so once instead of printing them twice.
  if (m.kind === 'ask' && m.body === lastSaid) li.append(meta);
  else li.append(meta, el('p', 'body', m.body));
  if (m.kind === 'request' || m.kind === 'note') lastSaid = m.body;
  return li;
}

function show(view) {
  $('presence').textContent = [...view.presence, ...(view.programs || [])].map(p => `${p.name}: ${p.state}`).join(' · ');
  $('empty').hidden = Boolean(view.thread);
  $('add').hidden = !view.thread || view.thread.state === 'concluded';
  $('stop').hidden = !view.thread || view.thread.state !== 'open';
  $('resume').hidden = !view.thread || view.thread.state !== 'stopped';
  if (!view.thread) return;
  names = view.names;
  $('title').textContent = `${view.thread.ref} · ${view.thread.title}`;
  const atEnd = window.innerHeight + window.scrollY >= document.body.scrollHeight - 80;
  for (const m of view.messages) {
    if (m.no <= after) continue;
    $('messages').append(line(m));
    after = m.no;
  }
  shownTo = after;
  $('reached').textContent = view.cursors.filter(c => c.participant !== 'mc' && c.participant !== 'owner' && c.through)
    .map(c => `${names[c.participant] || c.participant} has received up to #${c.through}`).join(' · ');
  report();
  $('waiting').replaceChildren(...view.waiting.map(w => el('li', '', `#${w.no} to ${w.name}: ${w.state}`)));
  proposals(view);
  outcome(view);
  if (atEnd && view.messages.length) window.scrollTo(0, document.body.scrollHeight);
}

const STATES = {
  proposed: 'Not approved yet.',
  approved: 'Approved. The merge runner will carry it out once.',
  expired: 'Your yes lapsed after 24 hours.',
  withdrawn: 'Your yes was taken back by Stop.',
  running: 'Being carried out now.',
  done: 'Done.',
  failed: 'Not done. See the thread for why.',
  held: 'Unknown whether it happened. It will not be tried again: check the pull request.',
  declined: 'You declined it.',
};
let drawn = '';                              // redraw only on change, so a button keeps its focus

function proposals(view) {
  const effects = view.effects || [];
  const lookups = view.lookups || [];
  const open = view.thread.state === 'open';
  const state = JSON.stringify([effects, lookups, open, view.runner]);
  if (state === drawn) return;
  drawn = state;
  $('proposals').hidden = !effects.length && !lookups.length;
  $('proposals').querySelector('ul').replaceChildren(...effects.map(e => {
    const li = el('li');
    if (e.kind !== 'merge') return yours(li, e);
    const link = el('a', '', `${e.repo}#${e.number}`);
    link.href = e.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const what = el('p', 'body');
    what.append('Merge ', link, ` into ${e.branch}`);
    const commit = el('a', '', e.commit);
    commit.href = e.commit_url;
    commit.target = '_blank';
    commit.rel = 'noopener noreferrer';
    const exact = el('p', 'meta commit');
    exact.append('commit ', commit);
    li.append(what, exact, el('p', 'meta', `proposed by ${e.by}`), el('p', 'meta', STATES[e.state] || e.state));
    if (['proposed', 'approved', 'expired', 'withdrawn'].includes(e.state)) {
      const why = e.releases ? 'This would merge into main, which releases to production. Do that yourself.'
        : !open ? 'Resume the thread to approve.'
        : !view.runner ? 'Nothing can carry this out yet: the merge runner is not connected.' : '';
      const buttons = el('p', 'controls');
      if (e.state !== 'approved') {
        const yes = el('button', '', 'Approve for 24 hours');
        yes.type = 'button';
        yes.disabled = Boolean(why);
        yes.addEventListener('click', () => decide(e, true, yes));
        buttons.append(yes);
      }
      const no = el('button', '', e.state === 'approved' ? 'Take back' : 'Decline');
      no.type = 'button';
      no.addEventListener('click', () => decide(e, false, no));
      buttons.append(no);
      li.append(buttons);
      if (why && e.state !== 'approved') li.append(el('p', 'meta', why));
    }
    return li;
  }), ...lookups.map(x => {
    const li = el('li');
    const link = el('a', '', `${x.repo}#${x.number}`);
    link.href = x.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const what = el('p', 'body');
    what.append('Merge ', link);
    li.append(what, el('p', 'meta', `proposed by ${x.by}`), el('p', 'meta', x.failed ? `Not proposed: ${x.failed}`
      : view.runner ? 'Looking up the commit. Nothing to approve yet.'
        : 'Waiting for the merge runner to look up the commit. It is not connected.'));
    return li;
  }));
}

let shownOutcome = '';
let offered = null;                          // the number of the conclusion on offer, as shown

function outcome(view) {
  const o = view.outcome || {};
  const state = JSON.stringify([o, view.thread.state]);
  if (state === shownOutcome) return;
  shownOutcome = state;
  const done = view.thread.state === 'concluded';
  offered = o.proposed ? o.proposed.no : null;
  $('outcome').hidden = false;
  $('outcome-said').textContent = done ? (o.decision ? o.decision.body : 'Concluded.') : o.proposed ? o.proposed.body : 'Not concluded yet.';
  let meta = '';
  if (done && o.decision && o.decision.rests_on) meta = `Rests on ${o.decision.rests_on.map(n => `#${n}`).join(', ')}.`;
  else if (!done && o.proposed) meta = `Proposed by ${names[o.proposed.by] || o.proposed.by}. It changes nothing until you confirm.`;
  $('outcome-meta').textContent = meta;
  $('confirm').hidden = done || !o.proposed;
  $('not-yet').hidden = done || !o.proposed;
  $('own').hidden = done;
  $('again').hidden = !done;
}

const settlements = {};                      // a repeat of an unconfirmed press keeps its id

async function settle(kind, body, button) {
  const press = `${kind}:${JSON.stringify(body)}`;
  settlements[press] = settlements[press] || crypto.randomUUID();
  button.disabled = true;
  try {
    const r = await fetch(document.body.dataset[kind], {
      method: 'POST', headers: headers(), body: JSON.stringify({ id: settlements[press], ...body }),
    });
    const said = await r.json().catch(() => ({}));
    delete settlements[press];
    $('concluded').textContent = r.ok ? '' : said.message || 'Not recorded.';
    if (r.ok) { $('words').value = ''; $('reason').value = ''; }
  } catch {
    $('concluded').textContent = 'I could not confirm that. Press again.';
  } finally {
    button.disabled = false;
    shownOutcome = '';
    look();
  }
}

$('confirm').addEventListener('click', () => settle('conclude', { no: offered, yes: true }, $('confirm')));
$('not-yet').addEventListener('click', () => settle('conclude', { no: offered, yes: false }, $('not-yet')));
$('conclude').addEventListener('click', () => {
  const words = $('words').value.trim();
  if (words) settle('conclude', { no: null, yes: true, words }, $('conclude'));
});
$('reopen').addEventListener('click', () => {
  const reason = $('reason').value.trim();
  if (reason) settle('reopen', { reason }, $('reopen'));
});

// Money and outside publishing: nothing here does either, so the buttons only record what the owner did.
function yours(li, e) {
  const what = el('p', 'body', `${e.kind === 'spend' ? 'Spend money' : 'Publish outside'}: ${e.what}`);
  const said = e.state === 'done' ? 'You did this.' : STATES[e.state] || e.state;
  li.append(what, el('p', 'meta', `proposed by ${e.by}`), el('p', 'meta', e.state === 'proposed' ? 'Nothing here can do this. Do it yourself if you want it.' : said));
  if (e.state === 'proposed') {
    const buttons = el('p', 'controls');
    for (const [label, yes] of [['I did this', true], ['Decline', false]]) {
      const button = el('button', '', label);
      button.type = 'button';
      button.addEventListener('click', () => decide(e, yes, button));
      buttons.append(button);
    }
    li.append(buttons);
  }
  return li;
}

const decisions = {};                        // a repeat of an unconfirmed press keeps its id

async function decide(effect, yes, button) {
  const press = `${effect.no}:${yes}`;
  decisions[press] = decisions[press] || crypto.randomUUID();
  button.disabled = true;
  try {
    const r = await fetch(document.body.dataset.decide, {
      method: 'POST', headers: headers(),
      body: JSON.stringify({ id: decisions[press], no: effect.no, digest: effect.digest, yes }),
    });
    const said = await r.json().catch(() => ({}));
    delete decisions[press];
    $('decided').textContent = r.ok ? '' : said.message || 'Not recorded.';
  } catch {
    $('decided').textContent = 'I could not confirm that. Press again.';
  }
  drawn = '';
  look();
}

function headers() {
  return { 'Content-Type': 'application/json', 'X-CSRF-Token': document.body.dataset.csrf, 'X-Record-Mode': 'on_record' };
}

async function report() {
  if (document.hidden || shownTo <= toldTo) return;
  const through = shownTo;
  toldTo = through;
  try {
    const r = await fetch(document.body.dataset.seen, { method: 'POST', headers: headers(), body: JSON.stringify({ through }) });
    if (!r.ok) toldTo = 0;
  } catch { toldTo = 0; }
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
      headers: headers(),
    });
    if (r.ok) { pending = null; $('text').value = ''; $('status').textContent = ''; look(); }
    else $('status').textContent = (await r.json().catch(() => ({}))).message || 'Not added.';
  } catch {
    $('status').textContent = 'I could not confirm it was added. Press again; it will not be added twice.';
  } finally {
    button.disabled = false;
  }
});

const commands = {};                        // a repeat of an unconfirmed press keeps its id

async function control(kind) {
  const button = $(kind);
  commands[kind] = commands[kind] || crypto.randomUUID();
  button.disabled = true;
  try {
    const r = await fetch(document.body.dataset[kind], { method: 'POST', headers: headers(), body: JSON.stringify({ id: commands[kind] }) });
    const said = await r.json().catch(() => ({}));
    if (!r.ok) { $('held').textContent = said.message || 'Not done.'; return; }
    delete commands.stop;                 // a confirmed press either way: the next one is a new command
    delete commands.resume;
    const parts = [];
    if (kind === 'stop' && said.state !== 'stopped') parts.push('Not stopped. Press Stop again.');
    else if (kind === 'stop') {
      parts.push('Stopped.');
      if (said.held.length) parts.push(`Not collected yet, so held: ${said.held.join(', ')}.`);
      if (said.running.length) parts.push(`Already with ${said.running.join(', ')}; it can't be recalled.`);
    }
    $('held').textContent = parts.join(' ');
    look();
  } catch {
    $('held').textContent = 'I could not confirm that. Press again.';
  } finally {
    button.disabled = false;
  }
}

$('stop').addEventListener('click', () => control('stop'));
$('resume').addEventListener('click', () => control('resume'));
document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); });
look();
