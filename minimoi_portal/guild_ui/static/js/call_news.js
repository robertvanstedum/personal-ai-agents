// A note that just appeared in the chat. He can see it: the note is enough.
// The open call says the same words only while the page is hidden. No call is open: nothing is said.

export const SPOKEN_MAX = 1500;

export function plainNews(text) {
  const flat = String(text || '').replace(/\*\*/g, '').replace(/`/g, '').replace(/^#+\s*/gm, '').replace(/\s+/g, ' ').trim();
  if (!flat) return '';
  if (flat.length <= SPOKEN_MAX) return flat;
  return `${flat.slice(0, SPOKEN_MAX).trimEnd()} The rest is in the chat.`;
}

// The instruction the open call is given. It names the words, so the partner does not shorten them.
export function newsInstruction(say) {
  return `Say exactly these words, then stop. Add nothing: ${say}`;
}

export function spokenNews(note) {
  if (!note || typeof note !== 'object') return null;
  const key = typeof note.request_id === 'string' && note.request_id
    ? note.request_id
    : (note.id == null ? '' : String(note.id));
  const say = plainNews(note.text);
  if (!key || !say) return null;
  return { key, say, instruction: newsInstruction(say) };
}

// He can see the chat: the note is enough. The call says it only while the page is hidden.
export function sayOnCall(note, page) {
  if (!page || page.hidden !== true) return null;
  return spokenNews(note);
}
