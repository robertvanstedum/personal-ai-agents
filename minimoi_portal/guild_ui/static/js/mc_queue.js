// Partner startup (specs/partner-startup-p2.md). The server alone authorizes dispatch.
// Waiting messages (issue #346 P3). While the turn ledger is on, a kept message is queued on the server
// (POST /mc/turns with queue: true) and sent later, strictly in the owner's order, one at a time. This module
// reads the server's view (GET /mc/turns/ledger), shows what waits (a chip on each waiting message with Cancel,
// and one line above the composer), shows a pause with its Continue, and sends the head when nothing is running.
// The server decides everything: two tabs may both try, and the server lets only one send. Words claim only what
// the server's view says: waiting means not sent yet; nothing here says a waiting message changes the current answer.
import { $, el, announce } from './dom.js';
import { apiGet, apiPost } from './api.js';
import { live, onChange } from './state.js';

import { chipWords, firstWords, notSentWords, barWords, nextDelay } from './mc_queue_words.js';

const MAY_PASS = ['unavailable', 'mc_unavailable', 'mc_turns_off', 'stream_off', 'stream_unsupported', 'ledger_unavailable', 'network'];
const OTHER_SENDER = ['busy', 'not_next', 'not_queued'];
// This tab may not send (Private, record mode unknown) or cannot (signed out): stop, and start again only when that changes.
const may = () => live.known && !live.off;
const QUEUE_ROUNDS = 6;          // at most five wait, so six rounds empty the queue
// A saved partial is also a context receipt. Keep its note ID in the thread for
// readback, but present the interruption once, on the owner's original message.
export function foldSendNow(thread, requestId, partial, warning) {
  if (!requestId || !partial || partial.dataset.authorKind !== 'platform'
      || !/^mc-partial-[0-9a-f]{64}$/.test(partial.dataset.noteRequest || '')) return false;
  const owner = thread.querySelector(`[data-author-kind="owner"][data-note-request="${CSS.escape(requestId)}"]`);
  const body = partial.querySelector('.msg-text');
  if (!owner || !body) return false;
  let details = owner.querySelector('[data-send-now-details]');
  if (!details) {
    const empty = body.textContent.replace(/\s+/g, ' ').trim() ===
      'Stopped · incomplete reply. No completion or action is implied. (No reply text was shown.)';
    details = el('details', {class: 'small', 'data-send-now-details': partial.dataset.note});
    details.append(el('summary', {}, empty ? 'Interrupted by Send now' : 'Interrupted by Send now · partial reply'));
    if (!empty) details.append(el('p', {}, body.textContent));
    details.append(el('p', {'data-stop-detail': ''}, 'Cancellation confirmed. No final answer was saved. Earlier actions may still run and usage may still be billed.'));
    owner.append(details);
  }
  if (details.dataset.sendNowDetails !== partial.dataset.note) return false;
  if (warning) details.querySelector('[data-stop-detail]').textContent = warning;
  partial.hidden = true;
  thread.querySelector(`[data-interrupted-request="${CSS.escape(requestId)}"][data-interrupted-state="cancelled"]`)?.remove();
  owner.querySelector('[data-not-sent="cancelled"]')?.remove();
  return true;
}

export function initQueue({ page, thread, dispatch, follow, readBack = async () => true, onView = () => {},
                            onRetry = () => {} }) {
  const bar = $('[data-mc-queue-bar]');
  const text = $('[data-mc-queue-text]');
  const cont = $('[data-mc-queue-continue]');
  // Retry is offered only after a confirmed failure. After an unknown outcome the platform never sends the message
  // again itself (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 6).
  const retry = $('[data-mc-queue-retry]');
  let pumping = false;
  let streaming = null;

  // An acknowledgement proves the head is in flight. Other lines may still be waiting.
  // Only adjust the display. The pump and recovery always use the complete server snapshot.
  function displayed(v) {
    return streaming ? { ...v, queued: v.queued.filter(e => e.id !== streaming.id ||
      e.note_request_id !== streaming.note || e.conversation_id !== streaming.chat) } : v;
  }
  let timer = null;
  let delay = 0;
  let view = null;
  let needsReadback = false;
  const here = () => (page.conversation ? page.conversation.id : undefined);
  const noteRow = (requestId) => thread.querySelector(`[data-note-request="${CSS.escape(requestId)}"]`);

  function later(ms) {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => pump(), ms);
  }

  function chipFor(row) {
    let chip = row.querySelector('[data-queued-chip]');
    if (!chip) {
      chip = el('p', { class: 'mc-queued small', 'data-queued-chip': '' });
      chip.append(el('span', { 'data-queued-text': '' }));
      const cancel = el('button', { type: 'button', class: 'btn-mini', 'data-queued-cancel': '' }, 'Cancel');
      cancel.addEventListener('click', () => cancelEntry(Number(chip.dataset.ledgerId), cancel));
      chip.append(' ', cancel);
      if (page.mc_send_now) {
        const now = el('button', { type: 'button', class: 'btn-mini', 'data-queued-now': '' }, 'Send now');
        now.addEventListener('click', async () => {
          if (!may() || now.disabled) return;
          now.disabled = true;
          const r = await apiPost(`/mc/turns/queue/${chip.dataset.ledgerId}/now`, {});
          announce(r.body?.message || 'Priority not confirmed. Check the queue.');
          now.disabled = false;
          await read();
          pump();
        });
        chip.append(' ', now);
      }
      row.append(chip);
    }
    return chip;
  }

  function showActivity(snapshot) {
    const labels = window.MiniMoiChatSidebar?.activityByConversation?.(
      snapshot?.running_chats ?? (snapshot?.running ? [snapshot.running] : []), snapshot?.queued || []);
    if (!labels) return;
    for (const row of document.querySelectorAll('[data-conv-list] [data-conv]')) {
      const meta = row.querySelector('.fh-meta');
      if (!meta) continue;
      const label = labels.get(row.dataset.conv);
      let badge = meta.querySelector('[data-chat-activity]');
      if (!label) { badge?.remove(); continue; }
      if (!badge) {
        badge = el('span', { 'data-chat-activity': '' });
        meta.append(badge);
      }
      if (badge.textContent !== label) badge.textContent = label;
    }
  }

  function render(v) {
    view = v;
    onView(v);
    v = displayed(v);
    showActivity(v);
    const live = new Set();
    for (const e of v.queued) {
      const row = noteRow(e.note_request_id);
      if (!row) continue;
      live.add(row);
      const chip = chipFor(row);
      chip.dataset.ledgerId = String(e.id);
      const now = chip.querySelector('[data-queued-now]');
      if (now) now.hidden = Boolean(e.outcome?.send_now || e.outcome?.first);
      // A platform command sent with Send now runs first when the reply ends; the reply is not stopped for it.
      chip.querySelector('[data-queued-text]').textContent = e.outcome?.first ? firstWords(Boolean(v.running))
        : (e.outcome?.send_now ? 'Priority · ' : '') + chipWords(e.position, Boolean(v.running));
    }
    for (const chip of thread.querySelectorAll('[data-queued-chip]')) if (!live.has(chip.closest('li'))) chip.remove();
    for (const e of v.recent || []) {
      const words = notSentWords(e);
      const row = words && noteRow(e.note_request_id);
      if (row && !row.querySelector('[data-not-sent], [data-send-now-details]')) row.append(el('p', { class: 'mc-queued small', 'data-not-sent': e.state }, words));
    }
    const line = barWords(v, here()) || (v.running?.conversation_id === here() && !thread.querySelector('[data-live-turn]') && !thread.querySelector(`[data-interrupted-request="${CSS.escape(v.running.note_request_id || '')}"]`)
      ? 'An earlier reply is still running. Its saved answer will appear here.' : '');
    if (bar) {
      bar.hidden = !line;
      bar.dataset.state = v.pause ? 'paused' : v.queued.length ? 'waiting' : 'idle';
      text.textContent = line;
      cont.hidden = !v.pause;
      cont.dataset.ledgerId = v.pause ? String(v.pause.ledger_id) : '';
      if (retry) { retry.hidden = !(v.pause && v.pause.reason === 'failed'); retry.dataset.ledgerId = cont.dataset.ledgerId; }
    }
  }

  // Restore interruption order even after reload. Never manufacture a missing receipt or answer.
  function orderInterruptions(v) {
    if (!page.mc_send_now) return;
    for (const entry of v.recent || []) {
      if (!entry.previous_partial || entry.conversation_id !== here()) continue;
      const owner = noteRow(entry.outcome.previous_note);
      const partial = noteRow(entry.previous_partial);
      const correction = noteRow(entry.note_request_id);
      if (!owner || !partial || !correction || partial.dataset.authorKind !== 'platform') continue;
      const prior = v.recent.find(e => e.id === entry.outcome.previous_id && e.conversation_id === here()
        && e.note_request_id === entry.outcome.previous_note);
      if (prior?.state === 'cancelled' && prior.outcome?.reason === 'owner_stop_acknowledged') {
        foldSendNow(thread, prior.note_request_id, partial);
      }
      if (owner.nextElementSibling !== partial) owner.after(partial);
      if (partial.nextElementSibling !== correction) partial.after(correction);
      const replyId = entry.outcome.reply_note_id;
      const reply = Number.isSafeInteger(replyId) && thread.querySelector(`[data-note="${replyId}"]`);
      if (reply && correction.nextElementSibling !== reply) correction.after(reply);
      if (v.running?.id === entry.id) {
        const liveReply = thread.querySelector('[data-live-turn]');
        if (liveReply && correction.nextElementSibling !== liveReply) correction.after(liveReply);
      }
    }
  }

  // A saved Send now receipt can outlive the ten-entry ledger window. Rebuild
  // its link from send_now.key, never from adjacency, words or a timestamp.
  async function foldHistory(v) {
    if (!page.mc_send_now || !globalThis.crypto?.subtle || v.pause) return;
    const receipts = new Map();
    for (const n of thread.querySelectorAll('[data-author-kind="platform"][data-note-request^="mc-partial-"]:not([hidden])')) {
      receipts.set(n.dataset.noteRequest, n);
    }
    if (!receipts.size) return;
    for (const owner of thread.querySelectorAll('[data-author-kind="owner"][data-note-request]')) {
      const id = owner.dataset.noteRequest;
      if (v.running?.note_request_id === id || v.recent?.some(e => e.note_request_id === id)) continue;
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(id));
      const key = 'mc-partial-' + Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
      const receipt = receipts.get(key);
      if (receipt && thread.contains(receipt) && thread.contains(owner)) {
        foldSendNow(thread, id, receipt, 'The earlier reply was interrupted. Check any actions separately. Usage may still be billed.');
        receipts.delete(key);
        if (!receipts.size) break;
      }
    }
  }

  let authGeneration = 0;
  async function read(justQueued) {
    const generation = authGeneration;
    const chat = here();
    const r = await apiGet(chat ? `/mc/turns/ledger?conversation_id=${encodeURIComponent(chat)}` : '/mc/turns/ledger');
    if (generation !== authGeneration) return { signedOut: true };
    if (r.status === 401) {
      // Invalidate overlapping reads without reporting an empty ledger to recovery.
      authGeneration++;
      view = null;
      needsReadback = false;
      showActivity(null);
      for (const chip of thread.querySelectorAll('[data-queued-chip]')) chip.remove();
      if (bar) {
        bar.hidden = true;
        delete bar.dataset.state;
        text.textContent = '';
        cont.hidden = true;
        cont.dataset.ledgerId = '';
        if (retry) { retry.hidden = true; retry.dataset.ledgerId = ''; }
      }
      return { signedOut: true };
    }
    if (!r.ok || !Array.isArray(r.body?.queued)) return null;
    if (Array.isArray(r.body.running_chats)) {
      // Each tab follows its own reply. The sidebar still sees all chats.
      r.body.running = r.body.running_chats.find(e => e.conversation_id === here()) ?? null;
    }
    render(r.body);
    // The sender already holds this saved note. Only defer recovery for its exact, ready,
    // solitary head. The ordinary pump reads back after dispatch, including a lost race.
    const head = r.body.queued[0];
    if (!pumping && !needsReadback && !r.body.pause && !r.body.running && r.body.queued.length === 1
        && justQueued?.status === 'queued' && !justQueued.paused && Number.isSafeInteger(head.id) && head.id === justQueued.ledger_id
        && head.request_id && head.request_id === justQueued.request_id && head.note_request_id
        && head.note_request_id === justQueued.note_request_id && chat && chat === here()
        && head.conversation_id === chat && !head.outcome?.send_now && !head.outcome?.first
        && !headWaits(r.body) && may()) {
      needsReadback = true;
      return r.body;
    }
    const saved = await readBack();
    if (generation !== authGeneration) return { signedOut: true };
    needsReadback = !saved;
    orderInterruptions(r.body);
    void foldHistory(r.body).catch(() => {});
    return r.body;
  }

  // Held lines answered together (specs/in-flight-notes.md, section 5): with the head, the page offers the held lines
  // that follow it in the same conversation. The server decides which of them the turn takes: only conversation, in
  // order, and none while the switch for this lead is off. A line it does not take stays held and is sent next.
  // Send the head while nothing runs and nothing is paused; after each turn, look again. One loop per tab, and it never
  // spins: every path ends in a bounded wait or a stop. A stop lasts until something changes (record mode, the tab
  // shown again, a new message, Continue or Cancel).
  // ``seen``: a view the caller has read this moment. When it says the head can go, it is not read a second time first:
  // each read also looks through the saved notes, and the message waited for both. The server still decides.
  const headWaits = (v) => (Array.isArray(v.running_chats) ? v.ready_id !== v.queued[0].id : Boolean(v.running));
  async function pump(seen) {
    if (pumping) return;
    pumping = true;
    window.clearTimeout(timer);
    try {
      for (let rounds = 0; rounds < QUEUE_ROUNDS; rounds += 1) {
        if (!may()) return;
        // Backgrounding a phone must not strand messages the owner already
        // queued. Only read-only recovery sleeps when the hidden tab is idle.
        if (document.hidden && view && !view.queued.length) return;
        const usable = rounds === 0 && seen && !seen.signedOut && !seen.pause && seen.queued.length && !headWaits(seen);
        const v = usable ? seen : await read();
        if (!v) { delay = nextDelay(delay); later(Math.max(delay, 30000)); return; }   // the view could not be read: look again later
        if (v.signedOut || v.pause) {
          delay = 0;
          if (v.running_chats?.length) later(2000);
          return;
        }
        if (!v.queued.length) {
          if (v.running || v.running_chats?.length) later(2000);
          else if (needsReadback) { delay = nextDelay(delay); later(delay); }
          else delay = 0;
          return;
        }
        if (!may()) return;                                              // Private or record mode unknown: nothing is sent from this tab
        if (headWaits(v)) {
          later(5000);
          return;
        }
        const rest = [];
        for (const e of v.queued.slice(1, 5)) {
          if (e.conversation_id !== v.queued[0].conversation_id || e.outcome?.send_now || e.outcome?.first) break;
          rest.push(e.id);
        }
        const going = dispatch(v.queued[0], here(), rest);
        // Soon after it goes, read what the server took: a line now part of this turn loses its "Held" chip.
        if (rest.length) window.setTimeout(() => { void read(); }, 1500);
        let out;
        try { out = await going; } finally { streaming = null; }
        const error = out ? out.error : 'unreadable';
        if (!error) { delay = 0; continue; }                             // it went; send the next one
        if (MAY_PASS.includes(error)) { delay = nextDelay(delay); later(delay); await read(); return; }
        if (OTHER_SENDER.includes(error)) { later(3000); return; }
        await read();                                                    // anything else (refused for good, which pauses; or not sendable here): show it and stop
        return;
      }
      later(5000);
    } finally {
      pumping = false;
    }
  }

  async function cancelEntry(ledgerId, button) {
    if (!Number.isInteger(ledgerId) || ledgerId <= 0) return;
    button.disabled = true;
    const r = await apiPost(`/mc/turns/queue/${ledgerId}/cancel`, {});
    announce(r.ok ? 'Cancelled · that message will not be sent.' : (r.body && r.body.message) || 'It could not be cancelled.');
    await read();
    button.disabled = false;
    pump();
  }

  if (cont) cont.addEventListener('click', async () => {
    const ledgerId = Number(cont.dataset.ledgerId);
    if (!Number.isInteger(ledgerId) || ledgerId <= 0) return;
    cont.disabled = true;
    const r = await apiPost('/mc/turns/continue', { ledger_id: ledgerId });
    cont.disabled = false;
    announce(r.ok ? 'Continuing. The earlier message’s outcome is unchanged.' : (r.body && r.body.message) || 'Continue did not go through.');
    pump();
  });
  if (retry) retry.addEventListener('click', async () => {
    const ledgerId = Number(retry.dataset.ledgerId);
    if (!Number.isInteger(ledgerId) || ledgerId <= 0) return;
    retry.disabled = true;
    const r = await apiPost('/mc/turns/continue', { ledger_id: ledgerId, retry: true });
    retry.disabled = false;
    announce(r.ok ? 'Retrying the failed message first.' : (r.body && r.body.message) || 'Retry did not go through.');
    await read();
    if (r.ok) {                                                        // the same entry waits again: this window may send it once more
      const again = ((view && view.queued) || []).find(e => e.id === ledgerId);
      if (again) onRetry(again.note_request_id);
    }
    pump();
  });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') pump(); });
  let wasAllowed = may();
  onChange(() => { const now = may(); if (now && !wasAllowed) pump(); wasAllowed = now; });     // back on the record: carry on
  pump();                                                              // on load: what waits, any pause, and send the head if idle
  return {
    queued(body) {                                                     // the server recorded a waiting message (202)
      if (!view) view = { queued: [], recent: [], running: null, pause: null };
      if (follow) follow();
      announce(body.paused ? 'Kept and waiting · sending is paused.' : body.message || 'Kept and waiting to send.');
      read(body).then(v => { if (!v?.signedOut) pump(v); });                                       // shown at once, even while an earlier answer is still arriving
    },
    // Only a server stream receipt can retire a waiting label. Never claim or settle a turn here.
    acknowledged(id, note, chat) {
      if (!pumping || !view || chat !== here() || !note || !Number.isSafeInteger(id)) return;
      streaming = { id, note, chat };
      const visible = displayed(view);
      if (visible.queued.length === view.queued.length) return;
      showActivity(visible);
      if (!bar) return;
      const line = barWords(visible, chat);
      bar.hidden = !line;
      bar.dataset.state = visible.pause ? 'paused' : visible.queued.length ? 'waiting' : 'idle';
      text.textContent = line;
    },
    pump,
    get view() { return view; },
  };
}
