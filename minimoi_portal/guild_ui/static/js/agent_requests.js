// Requests MC put to Claude Code or Codex, in the conversation that asked for them (MC front door, slice 1).
//
// The server keeps what the agents report in a file ledger and turns each receipt ("picked up"), question and report into ONE ordinary note in this
// conversation (agent-authored, labelled, not a verification). The page only asks the server to keep the new ones and shows them. While a request
// is still open it asks every few seconds; when none is open it stops, so an idle page makes no calls. A request that is not picked up stays open
// and nothing is claimed about it. Nothing here runs unless the server says agent requests are on (page.agent_requests.enabled).

import { announce, el } from './dom.js';
import { apiPost } from './api.js';
import { sayOnCall } from './call_news.js';
import { live, onChange } from './state.js';

const POLL_MS = 5000;
const TIMEOUT_MS = 20000;
const RETRY_MS = [3000, 6000, 12000, 30000, 60000];     // after a failed look: bounded backoff, then it rests until the page is shown again, a reply arrives or it is reloaded

export function initAgentRequests({ page, thread, noteLine, follow }) {
  const ar = page && page.agent_requests;
  if (!ar || !ar.enabled || !page.conversation || !thread) return { kick() {} };
  const path = `/conversations/${encodeURIComponent(page.conversation.id)}/agent-requests/sync`;
  let timer = null;
  let busy = false;
  let failures = 0;
  let status = null;
  let receiptBox;
  let cards, rendered;
  const cardPath = path.slice(0, -4) + 'card';
  const sendCard = (code, op, ticket = '', edit = '') => apiPost(cardPath, {code, op, ticket, edit});
  function clearCards() {
    rendered = null;
    if (cards) cards.replaceChildren();
  }
  function displayCards(ids) {
    if (!Array.isArray(ids) || live.off) return;
    if (!ids.length) { clearCards(); return; }
    if (!cards) {
      cards = document.createElement('section');
      cards.setAttribute('aria-live', 'polite');
      thread.after(cards);
    }
    if (rendered && ids.includes(rendered.code)) return;
    clearCards();
    for (const code of ids) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Handoff ' + code + ' · Review before sending';
      button.onclick = async () => {
        if (live.off) return;
        const reply = await sendCard(code, 'preview');
        if (!reply.ok || live.off) { button.textContent = 'Preview unavailable. Refresh or request a new card.'; return; }
        const {ticket, binding: b, body} = reply.body;
        const panel = document.createElement('dialog');
        const heading = document.createElement('h3');
        const names = {'claude-code':'Claude Code', codex:'Codex', grok:'Grok'};
        heading.textContent = code + ' · ' + b.purpose + ' → Managed ' + names[b.to] + ' (' + b.to + ')';
        const preview = document.createElement('pre');
        preview.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;max-width:min(72ch,78vw);max-height:50vh;overflow:auto';
        let content = 'From ' + b.owner + ' · ' + b.env + '\n\n' + b.text;
        if (b.document) {
          const {source:s,file:f} = b.document;
          content += '\n\n' + [s.title, s.artifact_id, 'Revision '+s.revision, s.author, s.saved_at,
            'Source SHA-256 '+s.sha256, f.name+' · '+f.bytes+' bytes', 'Copy SHA-256 '+f.sha256,
            'A copy goes to the managed agent outside MC’s store. It cannot be recalled.', '', body].join('\n');
        }
        preview.textContent = content;
        const line = document.createElement('p');
        line.textContent = 'Expires ' + new Date(b.expires*1000).toLocaleString() + ' · yes ' + code + ' / no ' + code + ' / edit ' + code + ': ' + (body ? 'read or review' : 'new words');
        const form = document.createElement('form');
        const field = document.createElement('input');
        field.setAttribute('aria-label', 'Handoff command');
        field.autocomplete = 'off';
        const submit = document.createElement('button');
        submit.disabled = true;
        submit.textContent = 'Confirm command';
        const close = document.createElement('button');
        close.type = 'button';
        close.textContent = 'Close';
        close.onclick = () => panel.close();
        form.append(field, submit, close);
        panel.append(heading, preview, line, form);
        panel.onclose = () => { panel.remove(); rendered = null; };
        cards.append(panel);
        rendered = {code};
        panel.showModal();
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (!panel.open || !panel.isConnected || preview.textContent !== content || live.off) return;
        const ready = await sendCard(code, 'rendered', ticket);
        if (!ready.ok) { line.textContent = 'Reopen this card to refresh it.'; return; }
        submit.disabled = false;
        field.focus();
        form.onsubmit = async event => {
          event.preventDefault();
          if (submit.disabled || live.off) return;
          const text = field.value.trim();
          const op = text === 'yes '+code ? 'approve' : text === 'no '+code ? 'cancel'
            : text.startsWith('edit '+code+': ') ? 'edit' : '';
          if (!op) { field.select(); return; }
          submit.disabled = true;
          const response = await sendCard(code, op, ticket, op === 'edit' ? text.slice(text.indexOf(':')+1).trim() : '');
          panel.close();
          const report = document.createElement('p');
          report.textContent = response.ok ? (response.body.state === 'recorded'
            ? 'Recorded '+response.body.request_id+'. Awaiting pickup.' : 'Handoff '+response.body.state)
            : 'Could not confirm. Check history before any retry.';
          cards.before(report);
          void sync();
        };
      };
      cards.append(button);
    }
  }
  onChange(() => { if (live.off) clearCards(); });

  function showHandoffs(rows) {
    if (!Array.isArray(rows) || !rows.length || live.off) {
      if (receiptBox) receiptBox.hidden = true;
      return;
    }
    if (!receiptBox) {
      receiptBox = el('details', { 'data-handoff-receipts': '' });
      Object.assign(receiptBox.style, { maxHeight: '28dvh', overflow: 'auto', overflowWrap: 'anywhere' });
      thread.after(receiptBox);
    }
    receiptBox.hidden = false;
    const summary = document.createElement('summary');
    const last = rows[rows.length - 1];
    summary.textContent = 'Handoffs · ' + last.to + ' · ' + last.state;
    const list = document.createElement('ol');
    for (const row of rows.slice().reverse()) {
      const li = document.createElement('li');
      li.textContent = [row.request_id, row.to, row.state, 'Recorded ' + row.recorded,
        row.pickup ? 'Pickup ' + row.pickup : 'No pickup receipt',
        row.returned ? 'Reported ' + row.returned : ''].filter(Boolean).join(' · ');
      if (row.instruction) {
        const message = document.createElement('p');
        message.textContent = row.instruction + ' · ' + (row.attachment ? 'Attached ' + row.attachment : 'No text attachment');
        li.append(message);
      }
      if (row.copy_sha256) {
        const proof = document.createElement('p');
        proof.style.overflowWrap = 'anywhere';
        proof.textContent = 'Copy SHA-256 ' + row.copy_sha256 + ' · ' +
          (row.relay_ack ? 'Relay acknowledged the verified copy.' : 'Awaiting relay verification.') +
          ' Only the agent can report what it read.';
        li.append(proof);
      }
      if (row.returned) {
        const link = document.createElement('a');
        link.href = page.urls.api + '/conversations/' + encodeURIComponent(page.conversation.id)
          + '/agent-requests/' + encodeURIComponent(row.request_id) + '/report';
        link.textContent = 'Open the whole report';
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        li.append(link);
      }
      list.append(li);
    }
    const help = document.createElement('small');
    help.textContent = 'Recent requests in this conversation. A listener does not prove pickup. A report still needs review. Check pending work before resending.';
    receiptBox.replaceChildren(summary, list, help);
  }
  const say = (text) => {                                      // a quiet local line, never saved and never a claim about an agent
    if (!text) { if (status) status.hidden = true; return; }
    if (!status) { status = el('p', { class: 'mc-blocker', 'data-ar-status': '', role: 'status' }); thread.after(status); }
    status.textContent = text;
    status.hidden = false;
  };

  const at = (li) => { const t = li.querySelector('[data-iso]'); const ms = t ? Date.parse(t.getAttribute('data-iso')) : NaN; return Number.isNaN(ms) ? null : ms; };
  function place(li, createdAt) {
    const ms = Date.parse(createdAt);
    const next = Number.isNaN(ms) ? null : Array.from(thread.children).find((c) => c !== li && at(c) !== null && at(c) > ms);
    if (next) thread.insertBefore(li, next); else thread.append(li);
  }

  // One guarded look: keep the receipts and reports that arrived while nobody was looking (the tab was closed, the host was asleep). It runs once when the page opens even when
  // nothing is outstanding (a request can have finished while the page was closed), polls only while something is still open, and retries a failed look on a bounded backoff.
  // A recoverable failure is one that can pass by itself: the network, a server restart or error, an answer that could not be read, a throttle. A refusal that will
  // not change by asking again (signed out, not allowed, Private, not knowing the mode) is not retried; Private and unknown mode resume when the mode changes.
  const usable = (b) => !!b && Array.isArray(b.notes) && Number.isFinite(b.outstanding) && b.outstanding >= 0
    && (b.unkept === undefined || (Number.isInteger(b.unkept) && b.unkept >= 0))
    && b.notes.every((n) => n && typeof n === 'object' && (Number.isInteger(n.id) || (typeof n.id === 'string' && n.id)) && typeof n.text === 'string' && typeof n.created_at === 'string');
  const recoverable = (r) => r.status === 0 || r.status >= 500 || r.status === 408 || r.status === 429 || (r.body && r.body.error === 'unreadable');
  async function sync() {
    if (busy) return;
    busy = true;
    window.clearTimeout(timer);
    timer = null;
    let outstanding = 0;
    let retry = false;
    const abort = new AbortController();                      // a look that never settles is cut off (the fetch itself), so one request is in flight at a time
    const cutoff = window.setTimeout(() => abort.abort(), TIMEOUT_MS);
    try {
      const r = await apiPost(path, {}, abort.signal);
      if (r.offline) {
        // Private, or this tab does not know its mode: nothing is sent. It looks again when the mode changes (below).
      } else if (r.ok && usable(r.body)) {
        outstanding = r.body.outstanding;
        showHandoffs(r.body.custody);
        displayCards(r.body.preview_cards);
        let added = false;
        for (const note of r.body.notes) {
          if (thread.querySelector(`[data-note="${note.id}"]`)) continue;
          place(noteLine(note), note.created_at);
          announce(`${note.author_label}: ${String(note.text).split('\n')[0].slice(0, 120)}`);
          const news = sayOnCall(note, document);
          if (news) document.dispatchEvent(new CustomEvent('guild:call-news', { detail: news }));
          added = true;
        }
        if (added) {
          follow();
          document.dispatchEvent(new CustomEvent('guild:work-ended', { detail: { requests: true } }));   // MC may speak up about a report (break 51)
        }
        if (r.body.unkept > 0) {
          retry = true;
          say('An agent update is kept in the request ledger but could not yet be added here. Retrying.');
        } else {
          failures = 0;                                        // only a fully applied look starts the count again
          say('');
        }
      } else if (r.ok || recoverable(r)) {
        retry = true;                                          // a 200 that is not the expected answer (not JSON, wrong shape) is a failed look, not "nothing outstanding"
      }
    } catch (e) {
      retry = true;                                           // an unexpected payload or a rendering error: the lock below is still released
    } finally {
      window.clearTimeout(cutoff);
      busy = false;
    }
    if (retry) {
      if (failures < RETRY_MS.length) timer = window.setTimeout(sync, RETRY_MS[failures++]);
      else say('Could not refresh agent replies. Reconnect or reload to try again.');
    } else if (outstanding > 0 && !document.hidden) {
      timer = window.setTimeout(sync, POLL_MS);
    }
  }

  window.addEventListener('online', () => { if (!timer && !busy) { failures = 0; sync(); } });     // connectivity came back after the retries ran out
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !timer && !busy) { failures = 0; sync(); } });
  onChange(() => { if (live.off) showHandoffs([]); if (!live.off && !busy) { failures = 0; sync(); } });     // back on the record: look now
  sync();                                                                      // always once at load, whatever the page believed was outstanding
  return { kick() { failures = 0; window.setTimeout(sync, 1200); } };         // a reply just arrived: it may have put a request to an agent
}
