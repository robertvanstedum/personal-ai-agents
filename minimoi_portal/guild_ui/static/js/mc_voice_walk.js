// The talking call. The shared controller owns the provider session. This page does not
// call the adapter, and it does not send a tool result itself.

// A leading category label is not part of the conversation. Decision and Task stay: the server holds those.
export function stripSpokenLabel(text) {
  return String(text || '').split(/(?<=[.!?])\s+/).map((part) => part.replace(
    /^(?!(?:decision|task)\s*:)(?:(?:recommendation|answer|summary|next step|status|note)\s*[:\-–—]\s*|[A-Za-z][\w'’]*(?:\s+[A-Za-z][\w'’]*){0,2}\s*:\s+)/i, '')).filter((part) => part.trim()).join(' ');
}

// The owner's walk tests, 4 Dec 2026: a dropped line (Wi-Fi to cellular, a dead spot) ended the call with nothing said.
// Now a call that ends without End being pressed keeps what was said (End is posted for it, so the next call's briefing
// has it), says it is reconnecting, waits for the network, and starts a new call in the same conversation; the new call
// says one short line and goes on. After MAX_REJOINS drops in one call it stops and says so.
const MAX_REJOINS = 3;
const ONLINE_WAIT_MS = 20000;
// #799: the call's line, microphone and audio changes (the adapter's diagnostics: state, never content) go to the server's
// log with this browser's name, so a field test can be read from the logs. At most DIAG_MAX for one walk, rejoins included.
const DIAG_MAX = 90;
const browserName = () => (typeof navigator !== 'undefined' ? String(navigator.userAgent || '').slice(0, 300) : '');
const BACK_LINE = 'Say one short sentence, then go on from where you were: the line dropped for a moment and you are back.';
const waitOnline = (ms) => new Promise((resolve) => {
  if (typeof navigator === 'undefined' || navigator.onLine !== false || typeof window === 'undefined') { resolve(); return; }
  const done = () => { window.removeEventListener('online', done); clearTimeout(timer); resolve(); };
  const timer = setTimeout(done, ms);
  window.addEventListener('online', done);
});

const VOICE_CHANGED = 'your voice setting changed in another tab. The menu has been refreshed; start again';

export async function startMcWalk({ api, headers, current, say, setPhase, saved, conversationId, paint, onLost, quiet = null, voiceRevision = null }) {
  const { RealtimeVoiceController } = await import(`${api}/mc/voice/static/realtime-voice-controller.js`);
  const turns = [];
  let sessionId = null;
  const chatId = typeof conversationId === 'function' ? conversationId() : (conversationId || '');
  let holdId = null;
  let active = true;
  let rejoins = 0;
  let rejoined = false;
  let speaking = '';                         // the voice the server minted this call with, not what the menu shows
  let diagSent = 0;
  let toolsOut = 0;                          // #799: a lookup still running is not quiet
  const diagnose = (diag) => {
    if (!sessionId || diagSent >= DIAG_MAX) return;
    diagSent += 1;
    post('client', { ...diag, session: sessionId, ua: browserName() }).catch(() => {});
  };
  const post = (path, body) => {
    const data = JSON.stringify(body);
    // keepalive lets End finish when the tab is closing; browsers cap such a body at 64 KiB, so a long call goes plainly.
    return fetch(`${api}/mc/voice/walk/${path}`, {
      method: 'POST', credentials: 'same-origin', headers: headers(), body: data, keepalive: data.length < 60000,
    }).then((r) => r.json().catch(() => ({})));
  };

  let ready;
  let failed;
  const started = new Promise((resolve, reject) => { ready = resolve; failed = reject; });
  const hooks = {
    bootstrapUrl: `${api}/mc/voice/bootstrap`,
    requestHeaders: headers,
    onSessionInfo(info) {
      const id = info?.voice_session_id;
      // Ended while a reconnect was still starting: the session the server had just opened is ended there too.
      if (!active) { if (id) post('end', { session: id, turns: [], conversation: chatId }).catch(() => {}); return; }
      sessionId = id || sessionId;
      ready();
    },
    onCredential(info) {
      const name = typeof info?.voice === 'string' ? info.voice : '';
      speaking = name ? `Speaking as ${name[0].toUpperCase()}${name.slice(1)}. ` : '';
    },
    onDiagnostic: (diag) => diagnose(diag),
    // #799 (the owner's design, 5 Dec 2026): after a long quiet MC asks whether he is still there; with no word after
    // that the walk stops (no reconnect), says so, and keeps what was said. The times are the server's.
    quietCheck: quiet ? { askAfterMs: Number(quiet.ask_seconds) * 1000, endAfterMs: Number(quiet.end_seconds) * 1000 } : null,
    quietBusy: () => (toolsOut > 0 ? 'lookup' : false),
    onQuiet: (stage) => {
      diagnose({ kind: 'client', state: `quiet_${stage}` });
      if (stage !== 'ending' || !active) return;
      stop('quiet');
      say('Voice stopped: no answer for a while. What was said is kept; typing still works.');   // before the page lets go
      try { onLost?.(); } catch (_) { /* the page tidies up on its own (quietly: this line stays) */ }
    },
    onFatalError(info) {
      // This page showed an older voice name or delivery: the shared menu reads the saved one again, and nothing was started.
      const stale = info?.reason === 'bootstrap_rejected' && info.detail === 'voice_changed';
      if (stale) document.dispatchEvent(new CustomEvent('partner:settings-stale'));
      const detail = stale ? VOICE_CHANGED : info?.detail || 'could not start';
      failed(new Error(detail));
      if (current()) say(detail);
    },
    onStateChange(state) {
      if (current() && state === 'active') {
        unlockComposer(); setPhase('listening'); say(rejoined ? 'Back. Listening…' : `${speaking}Listening…`);
        diagnose({ kind: 'client', state: rejoined ? 'rejoined' : 'live', visibility: typeof document !== 'undefined' ? document.visibilityState : '' });
        if (rejoined) { rejoined = false; try { controller.speak(BACK_LINE); } catch (_) { /* the call goes on */ } }
      }
      if (state === 'ended' && active) dropped();          // ended without End: the line dropped
    },
    onUserTurn(text) {
      if (!active || !sessionId || !text) return;
      turns.push({ role: 'user', text });
      checkpoint();
      try { paint?.('user', text); } catch (_) { /* the line is also in the call file at End */ }
      post('utterance', { session: sessionId, text, hold: holdId, conversation: chatId }).then((body) => {
        if (!active || !body?.speak || !body?.say) return;
        controller.speak(`Say only: ${body.say}`);
      });
    },
    onAssistantTurn(text) {
      if (!active || !sessionId || !text) return;
      turns.push({ role: 'mc', text });
      checkpoint();
      try { paint?.('mc', stripSpokenLabel(text)); } catch (_) { /* the line is also in the call file at End */ }
      post('hold', { session: sessionId, sentence: text }).then((body) => { holdId = body?.hold || null; });
    },
    onWarning() {
      if (current()) say('This call will close itself after an hour.');
      controller.speak('Say one short sentence, then go on with the conversation: this call will close itself after an hour.');
    },
    onStop() { stop('duration_limit'); },
  };
  // The shared controller runs the tool and sends its result; this page only answers the read through the server.
  // tests/realtime_voice/test_no_copy.py names this file, and only this hook, as an allowed host (#578 S1).
  hooks.onFunctionCall = (call) => {
    let query = '';
    try { query = JSON.parse(call?.arguments || '{}').query || ''; } catch (_) { query = ''; }
    toolsOut += 1;
    return post('tool', { name: call?.name, query }).finally(() => { toolsOut -= 1; }).then((body) => {
      const shown = typeof body?.text === 'string' ? body.text.slice(0, 1500) : '';
      if (shown) { try { paint?.('mc', stripSpokenLabel(shown)); } catch (_) { /* the call carries on */ } }
      return JSON.stringify(body || {});
    });
  };
  let controller = new RealtimeVoiceController(hooks);

  function unlockComposer() {
    // The call does not take the composer's lock. If a page hid it, it is shown.
    const form = document.querySelector('[data-mc-composer]');
    const input = document.querySelector('[data-mc-input]');
    if (form) form.hidden = false;
    if (input) { input.disabled = false; input.readOnly = false; }
  }

  const saidNews = new Set();
  function onCallNews(event) {
    if (!active || !sessionId) return;
    const key = event.detail?.key;
    const instruction = event.detail?.instruction;
    if (!key || !instruction || saidNews.has(key)) return;
    saidNews.add(key);
    controller.speak(instruction);
  }
  document.addEventListener('guild:call-news', onCallNews);

  function onWalkNote(event) {
    if (!active || !sessionId) return;
    const kind = event.detail?.kind;
    const text = event.detail?.text || '';
    post('note', { session: sessionId, kind, text }).then((body) => {
      if (!active || body?.ended || !body?.note) return;
      try { controller.addContext(body.note); } catch (_) { /* the session is still open */ }
    });
  }
  document.addEventListener('guild:walk-note', onWalkNote);

  try {
    const lock = navigator.wakeLock?.request ? await navigator.wakeLock.request('screen') : null;
    controller._wakeLock = lock;
  } catch (_) { /* a locked phone may still drop the mic; test 13 is the evidence */ }

  function checkpoint() {
    if (!sessionId) return;
    post('checkpoint', { session: sessionId, turns: turns.slice(), conversation: chatId }).catch(() => {});
  }

  // The line dropped: keep what was said, then reconnect in the same conversation, or stop and say so.
  async function dropped() {
    const id = sessionId, said = turns.slice();
    sessionId = null; holdId = null; turns.length = 0;
    const kept = id ? post('end', { session: id, turns: said, conversation: chatId }).catch(() => {}) : Promise.resolve();
    if (!active || !current()) return;
    if (rejoins >= MAX_REJOINS) {
      active = false;
      say('The line keeps dropping. What was said is kept; start again when the signal is better.');
      try { onLost?.(); } catch (_) { /* the page tidies up on its own */ }
      return;
    }
    rejoins += 1;
    say('Line dropped. Reconnecting…');
    await Promise.race([kept, new Promise((r) => setTimeout(r, 4000))]);   // the next call's briefing reads what was kept
    await waitOnline(ONLINE_WAIT_MS);
    if (!active || !current()) return;
    rejoined = true;
    controller = new RealtimeVoiceController(hooks);
    try { await controller.startSession({ provider: 'openai', conversation_id: chatId || undefined }); } catch (_) { /* below */ }
    if (active && !sessionId) {
      active = false;
      say('Voice could not reconnect. What was said is kept; start again when the signal is better.');
      try { onLost?.(); } catch (_) { /* the page tidies up on its own */ }
    }
  }

  function stop(reason) {
    if (!active) return;
    active = false;
    document.removeEventListener('guild:walk-note', onWalkNote);
    document.removeEventListener('guild:call-news', onCallNews);
    try { controller._wakeLock?.release?.(); } catch (_) { /* already released */ }
    controller.endSession?.(reason);
    if (!sessionId) return;
    // #578: the server keeps the whole call as one file; the page then offers it (read here, download from the server).
    const id = sessionId, said = turns.slice();
    post('end', { session: id, turns: said, conversation: chatId }).then((body) => {
      if (body?.written && typeof saved === 'function') saved({ turns: said, url: `${api}/mc/voice/walk/transcript/${encodeURIComponent(id)}` });
    }).catch(() => { /* the call ended; nothing more to offer */ });
  }

  // A reconnect (dropped) sends no revision: he may have changed the voice since, and the walk must go on.
  const starting = controller.startSession({ provider: 'openai', conversation_id: chatId || undefined,
    ...(/^\d+$/.test(String(voiceRevision ?? '')) ? { voice_revision: Number(voiceRevision) } : {}) });
  await Promise.race([
    started,
    starting.then(() => { if (!sessionId) throw new Error('could not start'); }),
  ]);
  return { stop };
}
