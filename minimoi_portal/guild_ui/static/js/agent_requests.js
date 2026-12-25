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
  let threadLink = null;
  let failures = 0;
  let status = null;
  let receiptBox, replyPanel, receiptKey;
  let cards, report, refreshPending = false;
  const cardPath = path.slice(0, -4) + 'card';
  const sendCard = (code, op, ticket = '', edit = '') => apiPost(cardPath, {code, op, ticket, edit});
  const button = (text, action) => {
    const node = el('button', {type:'button'}, text);
    node.onclick = action;
    return node;
  };
  function displayCards(ids) {
    if (!Array.isArray(ids) || live.off || !live.known || !ids.length) {
      cards?.remove();
      cards = null;
      return;
    }
    if (cards && cards.dataset.ids === JSON.stringify(ids)) return;
    cards?.remove();
    cards = el('section', {class:'mc-handoffs', 'aria-label':'Pending handoffs', 'data-ids':JSON.stringify(ids)});
    thread.after(cards);
    for (const code of ids) {
      const panel = el('article', {class:'mc-handoff'});
      cards.append(panel);
      const current = () => panel.isConnected && !live.off && live.known;
      const open = button('Review handoff', async () => {
        if (!current() || open.disabled) return;
        open.disabled = true;
        open.textContent = 'Opening…';
        const reply = await sendCard(code, 'preview');
        open.textContent = 'Review handoff';
        if (!current()) { open.disabled = false; return; }
        if (!reply.ok || !reply.body?.ticket || !reply.body.binding) {
          open.disabled = false;
          hint.textContent = 'Preview unavailable. Refresh to check the current card.';
          return;
        }
        const {ticket, binding:b, body} = reply.body;
        if (typeof b.text !== 'string' || !b.text.trim() || !Number.isFinite(b.expires) ||
            (b.document && (typeof body !== 'string' || !body || !b.document.source || !b.document.file))) {
          open.disabled = false;
          hint.textContent = 'Incomplete preview. Refresh to check the draft.';
          return;
        }
        const names = {'claude-code':'Claude Code', codex:'Codex', grok:'Grok'};
        const title = el('strong', {}, 'To Managed ' + (names[b.to] || b.to));
        const header = el('div', {class:'mc-handoff-header'});
        const meta = el('small', {}, [b.owner_edited ? 'Edited · '+b.purpose :
          (b.source_note || b.source_text) ? 'Your exact question' : b.purpose, code, b.env, 'From '+b.owner,
          'Expires '+new Date(b.expires*1000).toLocaleString()].join(' · '));
        if (b.choices) {
          const choose = el('div', {class:'mc-handoff-actions'});
          for (const item of b.choices) {
            choose.append(button(item.text, () => commit('select', String(item.id))));
          }
          panel.replaceChildren(title, meta, el('strong', {}, 'Which question should they answer?'), choose);
          // Selection makes a new draft. No render challenge is accepted on the chooser.
        }
        const preview = el('pre', {tabindex:0, 'aria-label':'Complete handoff preview'});
        let content = b.text;
        if (b.document) {
          const {source:s,file:f} = b.document;
          content += '\n\n' + [s.title, s.artifact_id, 'Revision '+s.revision, s.author, s.saved_at,
            'Source SHA-256 '+s.sha256, f.name+' · '+f.bytes+' bytes', 'Copy SHA-256 '+f.sha256,
            'A copy goes to the managed agent outside MC’s store. It cannot be recalled.', '', body].join('\n');
        }
        preview.textContent = content;
        const feedback = el('div', {role:'status'});
        const actions = el('div', {class:'mc-handoff-actions'});
        const send = button('Approve & Send', () => commit('approve'));
        send.className = 'mc-handoff-send';
        const edit = button('Edit', beginEdit);
        const cancel = button('Cancel', () => commit('cancel'));
        const close = button('Close', () => {
          open.disabled = false;
          panel.replaceChildren(summary);
          open.focus();
        });
        header.append(title, close);
        // A work card's text comes from the work record, so it is changed there (add a note), not edited here.
        const controls = b.parent || b.assignment ? [send, cancel] : [send, edit, cancel];
        let submitting = false;
        function review() {
          actions.replaceChildren(...controls);
          panel.replaceChildren(header, meta, preview, feedback, actions);
        }
        function beginEdit() {
          const field = el(b.document ? 'select' : 'input', {'aria-label':b.document ? 'Purpose' : 'Message'});
          if (b.document) {
            field.append(new Option('Read only','read'), new Option('Review','review'), new Option('Answer the question','answer'));
            field.value = b.purpose;
          } else {
            field.maxLength = 400;
            field.value = typeof b.source_text === 'string' ? b.source_text : b.text;
          }
          feedback.textContent = b.document ? 'Change the purpose. The document stays the same.' : 'Edit the message, then review the new draft.';
          const save = button('Update draft', () => {
            const value = field.value.trim();
            if (!value || value.length > 400) {
              feedback.textContent = 'Enter a message of 1 to 400 characters.';
              return;
            }
            void commit('edit', value);
          });
          actions.replaceChildren(save, button('Back', () => {
            feedback.textContent = '';
            review();
            edit.focus();
          }));
          preview.replaceWith(field);
          field.focus();
        }
        async function commit(op, value = '') {
          if (submitting || !current() || send.disabled) return;
          if (op === 'approve' && (!preview.isConnected || preview.textContent !== content ||
              Date.now() >= b.expires*1000)) {
            send.disabled = true;
            feedback.textContent = 'Preview changed or expired. Close and check the current draft.';
            return;
          }
          submitting = true;
          close.disabled = true;
          for (const control of actions.children) control.disabled = true;
          feedback.textContent = 'Checking handoff…';
          const result = await sendCard(code, op, ticket, value);
          if (live.off || !live.known) return;
          const state = result.ok && result.body?.state;
          report?.remove();
          report = el('div', {role:'status', class:'mc-handoff-result'},
            state === 'recorded' ? 'Recorded '+result.body.request_id+'. Awaiting pickup.' :
            state === 'cancelled' ? 'Handoff cancelled.' :
            state === 'replaced' ? 'Draft updated. Review the new handoff before sending.' :
            state === 'held' ? 'Handoff held. Check history before trying again.' :
            'Could not confirm the change. Check handoff history before retrying.');
          if (state === 'recorded') report.dataset.request = result.body.request_id;
          thread.after(report);
          const notice = report;
          if (['recorded','cancelled','replaced'].includes(state)) {
            setTimeout(() => notice.remove(), 4500);
          } else {
            notice.append(button('Dismiss', () => notice.remove()));
          }
          if (current()) displayCards(state === 'replaced' && result.body.code ? [result.body.code] : []);
          if (busy) refreshPending = true;
          else void sync();
        }
        if (b.choices) {
          panel.append(feedback, actions);
          actions.append(cancel, close);
          return;
        }
        send.disabled = edit.disabled = cancel.disabled = true;
        review();
        preview.focus({preventScroll:true});
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (!current() || !preview.isConnected || preview.textContent !== content) return;
        const ready = await sendCard(code, 'rendered', ticket);
        if (!current() || !preview.isConnected) return;
        if (!ready.ok || ready.body?.state !== 'ready') {
          feedback.textContent = 'Close and reopen this handoff to refresh the preview.';
          return;
        }
        send.disabled = edit.disabled = cancel.disabled = false;
      });
      const hint = el('small', {}, code+' · Awaiting your approval');
      const summary = el('div', {class:'mc-handoff-actions'});
      summary.append(hint, open);
      panel.append(summary);
    }
  }
  onChange(() => {
    if (live.off || !live.known) {
      displayCards([]);
      report?.remove();
      replyPanel?.remove();
    }
  });

  function draftReply(row) {
    replyPanel?.remove();
    const panel = el('section', {class:'mc-handoffs'});
    replyPanel = panel;
    const box = el('article', {class:'mc-handoff'});
    const field = el('input', {'aria-label':'Reply text', maxlength:800, autocomplete:'off'});
    const feedback = el('div', {role:'status'});
    const actions = el('div', {class:'mc-handoff-actions'});
    const close = button('Close', () => panel.remove());
    const submit = button('Prepare reply', async () => {
      if (!field.value.trim() || !panel.isConnected || live.off || submit.disabled) return;
      close.disabled = submit.disabled = true;
      const r = await apiPost(cardPath, {op:'reply', code:row.request_id, event:row.question_id, edit:field.value.trim()});
      if (!panel.isConnected || live.off || !live.known) return;
      if (!r.ok || r.body?.state !== 'proposed') {
        feedback.textContent = 'Could not prepare a reply. Check for another draft or a closed question.';
        close.disabled = submit.disabled = false;
        return;
      }
      panel.remove();
      displayCards([r.body.code]);
      if (busy) refreshPending = true;
      else void sync();
    });
    actions.append(submit, close);
    box.append(el('strong', {}, 'Reply to '+row.to), el('small', {}, row.request_id),
      el('pre', {}, row.question), field, feedback, actions);
    panel.append(box);
    receiptBox.open = false;
    thread.after(panel);
    field.focus();
  }

  // The work record: one current outcome for each piece of work, with its history beneath.
  let workBox, workKey;
  const node = (tag, attrs, ...children) => {                 // el() takes text only; this takes elements
    const made = el(tag, attrs);
    made.append(...children);
    return made;
  };
  function showThread(url) {                  // Spec 60: one link to this conversation's live thread
    if (!url || live.off) {
      threadLink?.remove();
      threadLink = null;
      return;
    }
    if (threadLink?.isConnected) return;
    threadLink = el('p', { 'data-work-thread': '' });
    threadLink.append(el('a', { href: url, target: '_blank', rel: 'noopener' }, 'Open the work thread'));
    thread.after(threadLink);
  }

  function showWork(work) {
    const items = work?.items;
    if (!Array.isArray(items) || !items.length || live.off) {
      workBox?.remove();
      workBox = workKey = null;
      return;
    }
    const key = JSON.stringify([items, work.earlier]);
    if (workKey === key) return;
    if (workBox && [...workBox.querySelectorAll('textarea')].some(t => t.value)) return;   // do not wipe what is being typed
    workKey = key;
    const box = el('section', {class:'mc-work', 'aria-label':'Work record'});
    Object.assign(box.style, { maxHeight: '40dvh', overflow: 'auto', overflowWrap: 'anywhere' });
    for (const item of items.slice().reverse()) {
      const article = el('article', {'data-work':item.ref});
      const say = el('div', {role:'status'});
      const act = async (op, code, extra = {}) => {
        say.textContent = 'Checking…';
        const reply = await apiPost(cardPath, {op, code, ...extra});
        if (!reply.ok) {
          say.textContent = reply.body?.message || reply.body?.error || 'Could not confirm. Check the record before retrying.';
          return;
        }
        say.textContent = '';
        for (const field of article.querySelectorAll('textarea')) field.value = '';
        workKey = null;
        if (reply.body?.code) displayCards([reply.body.code]);
        if (busy) refreshPending = true;
        else void sync();
      };
      const whole = text => {
        const block = el('pre', {}, text);
        Object.assign(block.style, { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' });
        return block;
      };
      const ask = (label, op, code, extra) => {
        const field = el('textarea', {'aria-label':label, placeholder:label, rows:'2', maxlength:'2000'});
        return node('div', {class:'mc-handoff-actions'}, field, button(label, () => {
          const text = field.value.trim();
          if (text) void act(op, code, {...extra, edit:text});
        }));
      };
      article.append(el('strong', {}, item.ref + ' · ' + item.outcome), el('p', {}, item.question));
      for (const added of item.additions) article.append(el('p', {}, 'Added: ' + added));
      for (const a of item.assignments) {
        const row = node('div', {}, el('p', {}, a.label + ': ' + a.state +
          (a.missing ? ' · answered before ' + a.missing + ' later addition(s)' : '')));
        if (a.answer) row.append(whole(a.answer));
        if (!item.settled && a.phase === 'verified') {
          row.append(button('Accept this answer', () => void act('work_accept', a.id, {seen:String(a.revision)})),
            ask('Return as incomplete', 'work_return', a.id, {seen:String(a.revision)}));
        }
        if (!item.settled && a.phase === 'offered') {
          row.append(button('Show approval card', () => void act('work_card', a.id)));
        }
        if (!item.settled && (a.phase === 'offered' || a.phase === 'queued')) {
          row.append(button('Withdraw', () => void act('work_withdraw', a.id, {seen:String(a.revision)})));
        }
        article.append(row);
      }
      if (!item.settled) {
        article.append(ask('Add a note to this work', 'work_note', item.id));
        const others = work.recipients.filter(r => !item.assignments.some(a => a.to === r.id && a.phase !== 'withdrawn'));
        if (others.length) {
          const choose = node('div', {class:'mc-handoff-actions'}, el('span', {}, 'Send this work to:'));
          for (const r of others) choose.append(button(r.label, () => void act('work_send', item.id, {to:r.id})));
          article.append(choose);
        }
      }
      const history = node('details', {}, el('summary', {}, 'History'));
      const list = el('ol', {});
      for (const h of item.history) {
        const li = el('li', {}, new Date(h.at).toLocaleString() + ' · ' + h.who + ' ' + h.what + (h.to ? ' (' + h.to + ')' : '') +
          (h.recorded ? ' · recorded ' + new Date(h.recorded).toLocaleString() : ''));
        if (h.answer) li.append(whole(h.answer));
        list.append(li);
      }
      history.append(list);
      article.append(say, history);
      box.append(article);
    }
    if (work.earlier?.length) {
      const older = node('details', {}, el('summary', {}, 'Earlier work (' + work.earlier.length + ')'));
      for (const e of work.earlier) older.append(el('p', {}, e.ref + ' · ' + e.outcome + ' · ' + e.question));
      box.append(older);
    }
    workBox?.remove();
    workBox = box;
    thread.after(workBox);
  }

  function showHandoffs(rows) {
    if (!Array.isArray(rows) || !rows.length || live.off) {
      receiptKey = null;
      replyPanel?.remove();
      if (receiptBox) receiptBox.hidden = true;
      return;
    }
    const key = JSON.stringify(rows);
    if (receiptKey === key) return;
    receiptKey = key;
    if (!receiptBox) {
      receiptBox = el('details', { 'data-handoff-receipts': '' });
      Object.assign(receiptBox.style, { maxHeight: '28dvh', overflow: 'auto', overflowWrap: 'anywhere' });
      thread.after(receiptBox);
    }
    receiptBox.hidden = false;
    const summary = document.createElement('summary');
    const last = rows[rows.length - 1];
    const questions = rows.filter(row => row.question_id);
    summary.textContent = 'Handoffs · ' + last.to + ' · ' + last.state +
      (questions.length ? ' · '+questions.length+' awaiting your reply' : '');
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
      if (row.question_id) {
        li.append(el('p', {}, row.question), button('Reply to '+row.to, () => draftReply(row)));
      }
      if (row.incomplete) {
        li.append(el('p', {}, 'The report only acknowledges the assignment. It can be prepared again from the stored words.'),
          button('Prepare the same assignment', async () => {
            const prepared = await apiPost(cardPath, {op:'recover', code:row.request_id, edit:''});
            if (!prepared.ok || prepared.body?.state !== 'proposed' || !prepared.body.code) return;
            displayCards([prepared.body.code]);
            if (busy) refreshPending = true;
            else void sync();
          }));
      }
      if (row.reply_id) li.append(el('small', {}, 'Reply request '+row.reply_id));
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
        showWork(r.body.work);
        showThread(r.body.thread_url);
        if (report?.dataset.request && r.body.custody?.some(row => row.request_id === report.dataset.request)) {
          report.remove();
        }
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
    if (refreshPending) { refreshPending = false; return sync(); }
    if (retry) {
      if (failures < RETRY_MS.length) timer = window.setTimeout(sync, RETRY_MS[failures++]);
      else say('Could not refresh agent replies. Reconnect or reload to try again.');
    } else if (outstanding > 0 && !document.hidden) {
      timer = window.setTimeout(sync, POLL_MS);
    }
  }

  window.addEventListener('online', () => { if (!timer && !busy) { failures = 0; sync(); } });     // connectivity came back after the retries ran out
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !timer && !busy) { failures = 0; sync(); } });
  onChange(() => { if (live.off) showWork(null);
    if (live.off) showHandoffs([]); if (!live.off && !busy) { failures = 0; sync(); } });     // back on the record: look now
  sync();                                                                      // always once at load, whatever the page believed was outstanding
  return { kick() { failures = 0; window.setTimeout(sync, 1200); } };         // a reply just arrived: it may have put a request to an agent
}
