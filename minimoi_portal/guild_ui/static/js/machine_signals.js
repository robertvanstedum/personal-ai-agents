const lab = document.querySelector('#ms-lab');
const el = name => lab.querySelector('#ms-' + name);
const say = (key, value) => { el(key).textContent = value; };
let current, busy = false;

function row(parent, label, detail) {
  const line = document.createElement('div');
  line.className = 'ms-row';
  const head = document.createElement('b');
  head.textContent = label;
  const body = document.createElement('span');
  body.textContent = detail;
  line.append(head, body);
  el(parent).append(line);
}

function trail() {
  el('trail').replaceChildren();
  const id = el('filter').value;
  for (const r of current.trail) {
    if (id && String(r.case) !== id) continue;
    row('trail', [r.at, r.case && '#' + r.case, r.label].filter(Boolean).join(' · '), r.detail);
  }
}

function draw(data) {
  current = data;
  const c = data.cases.at(-1);
  const guided = data.scenario === 'guild';
  const active = c && ['Acknowledged', 'Unacknowledged'].includes(c.status);
  el('view').hidden = !c;
  if (!c) return;
  say('identity', c.machine + '  /  CASE ' + c.case + '  /  OCCURRENCE ' + c.occ);
  say('state', c.status);
  say('owner', (c.acknowledged_by ? 'Acknowledged by ' + c.acknowledged_by : 'Candidate ' + c.candidate)
      + ' · ' + c.repeats + ' repeats' + (c.fleeting ? ' · Fleeting' : '') + (c.exhausted ? ' · Escalation exhausted' : ''));
  say('clock', data.clock);
  el('controls').hidden = !guided;
  const due = data.timers.filter(t => t.status === 'pending' && t.case === c.case)
    .map(t => ({step1:'Lee',step2:'Ruiz',standing:'Maintenance check',close_check:'Automatic close',summary:'Summary'}[t.kind] + ' at ' + t.due));
  const hint = c.status === 'Unacknowledged' ? 'Acknowledge as a recipient, or advance time to see escalation.'
    : active ? 'Clear the fault or leave it active for a maintenance check.'
    : c.status === 'Closed' ? 'Report another fault to open a new case.' : 'Report the fault again before closure to reopen this case.';
  say('hint', [hint, ...due].join(' · '));
  for (const b of lab.querySelectorAll('[data-op]')) {
    b.hidden = ({ack:c.status !== 'Unacknowledged', clear:!active, raise:active, repeat:!active,
      complete:!data.work_orders.some(w => w.status === 'Open')})[b.dataset.op] || false;
  }
  say('count', '(' + data.provider.length + ')');
  el('messages').replaceChildren();
  for (const m of data.provider) row('messages', m.recipient + ' · ' + m.channel, m.body);
  if (!data.provider.length) say('messages','No messages submitted.');
  el('orders').replaceChildren();
  for (const i of data.intents.filter(i => i.status === 'Held')) row('orders', 'Case ' + i.case, i.recipient + ' · ' + i.purpose + ' held by message limit');
  for (const w of data.work_orders) row('orders', 'Order ' + w.id + ' · ' + w.status, [w.title, w.reason, w.completed_by, w.note].filter(Boolean).join(' · '));
  el('other').hidden = !el('orders').childElementCount;
  el('filter').replaceChildren(new Option('All cases', ''));
  for (const item of data.cases) el('filter').add(new Option('Case ' + item.case + ' · ' + item.machine, String(item.case)));
  trail();
}

async function send(action) {
  if (busy) return;
  busy = true;
  const buttons = lab.querySelectorAll('button,select');
  buttons.forEach(b => b.disabled = true);
  say('notice', action ? 'Running the lab…' : 'Loading the current run…');
  try {
    const options = action ? {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':lab.dataset.token,'X-Record-Mode':'on_record'},
      body:JSON.stringify({action, actor:el('actor').value, version:current?.version || ''})} : {};
    const res = await fetch(lab.dataset.endpoint, {cache:'no-store', ...options});
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(typeof data.error === 'string' ? data.error : 'Refresh the page and sign in again.');
    if (action === 'start') el('actor').value = 'Dana';
    draw(data);
    say('notice', data.notice || (data.scenario === 'guild' ? 'Guided case · Realistic timing' : 'Start a guided case to take control, or run an example to inspect the result.'));
  } catch (err) {
    say('notice', err instanceof SyntaxError ? 'Refresh the page and sign in again.' : err.message);
  } finally {
    busy = false;
    buttons.forEach(b => b.disabled = false);
  }
}

lab.addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b) return;
  const op = b.hasAttribute('data-example') ? el('example').value : b.dataset.op;
  if ((op === 'start' || op?.startsWith('s') && op.includes('_')) && current?.scenario === 'guild'
      && !window.confirm('Replace this guided run? Its case trail will be cleared.')) return;
  send(op);
});
el('filter').addEventListener('change', trail);
send();
