// What the waiting-messages line and chips say (issue #346 P3; held-line wording: in-flight notes build spec,
// specs/in-flight-notes.md, section 3). Pure: no page, no network; tested in node.
// Each phrase claims only what the server's ledger view says. Waiting means not sent yet.
const ORD = ['next', '2nd', '3rd', '4th', '5th'];
export const place = (position) => (position === 1 ? 'next to send' : `${ORD[position - 1] || `${position}th`} in line`);

// A line sent while MC writes is his message, held, and answered when the reply ends with no action from him
// (in-flight notes build spec, section 3: "Not sent" read as if it had been ignored). The chip says what it waits for.
// "Not sent" stays for a line that will never go (notSentWords below): cancelled or expired.
export function chipWords(position, running) {
  if (!running) return `Held · ${place(position)}`;
  return position === 1 ? 'Held · MC answers this when the current reply ends'
    : `Held · ${place(position)} · answered after the current reply`;
}

// A platform command sent with Send now (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 3): it is held first, the
// reply is not stopped, and the platform carries it out when the reply ends.
export const firstWords = (running) => (running ? 'Held · this command runs first when the reply ends' : 'Held · this command runs next');

// When it paused, what is uncertain, and what Continue does (Dev, 11 Nov 2026: the earlier wording did not say).
const timeOf = (iso) => { const d = new Date(iso || ''); return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); };
export function pauseWords(pause, waiting) {
  const at = timeOf(pause.created_at);
  const head = `Paused${at ? ` at ${at}` : ''}: `;
  const what = pause.reason === 'unknown'
    ? "an earlier message didn't finish. It may have run, or may still be running."
    : "an earlier message didn't get an answer (it failed, or could not be sent as it was).";
  const next = waiting
    ? ` ${waiting === 1 ? '1 waiting message is' : `${waiting} waiting messages are`} held; Continue sends ${waiting === 1 ? 'it' : 'them'}.`
    : ' Continue lets new messages go through again.';
  // After a confirmed failure he may also send the failed message again. After an unknown outcome he may not.
  return head + what + next + (pause.reason === 'failed' ? ' Retry sends the failed message again first.' : '');
}

export function notSentWords(entry) {
  const reason = entry.outcome && entry.outcome.reason;
  if (entry.state === 'expired') return 'Not sent · it waited more than 24 hours';
  if (entry.state === 'cancelled' && reason === 'earlier_expired') return 'Not sent · cancelled because an earlier message expired';
  if (entry.state === 'cancelled' && reason === 'owner_stop_acknowledged') return 'Stopped · cancellation confirmed; no answer saved';
  if (entry.state === 'cancelled') return 'Not sent · cancelled';
  return null;
}

export function barWords(view, here) {
  const waiting = view.queued.length;
  if (view.pause) return pauseWords(view.pause, waiting);
  if (!waiting) return '';
  const elsewhere = view.queued.filter((e) => e.conversation_id !== here).length;
  const where = elsewhere ? ` (${elsewhere} in another conversation)` : '';
  const what = waiting === 1 ? '1 message waiting' : `${waiting} messages waiting`;
  return `${what}${where}`;
}

// Retry after a refusal that may pass (MC or a store not ready): 5 s, 15 s, 30 s, then every 60 s. Never a spin.
export const nextDelay = (prev) => (prev ? Math.min(60000, prev < 15000 ? 15000 : prev * 2) : 5000);
