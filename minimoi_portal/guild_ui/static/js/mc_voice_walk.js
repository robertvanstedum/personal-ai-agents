// The talking call. The shared controller owns the provider session. This page does not
// call the adapter, and it does not send a tool result itself.

// A leading category label is not part of the conversation. Decision and Task stay: the server holds those.
export function stripSpokenLabel(text) {
  return String(text || '').split(/(?<=[.!?])\s+/).map((part) => part.replace(
    /^(?!(?:decision|task)\s*:)(?:(?:recommendation|answer|summary|next step|status|note)\s*[:\-–—]\s*|[A-Za-z][\w'’]*(?:\s+[A-Za-z][\w'’]*){0,2}\s*:\s+)/i, '')).filter((part) => part.trim()).join(' ');
}

export async function startMcWalk({ api, headers, current, say, setPhase, saved, conversationId, paint }) {
  const { RealtimeVoiceController } = await import(`${api}/mc/voice/static/realtime-voice-controller.js`);
  const turns = [];
  let sessionId = null;
  const chatId = typeof conversationId === 'function' ? conversationId() : (conversationId || '');
  let holdId = null;
  let active = true;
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
    onSessionInfo(info) { sessionId = info?.voice_session_id || sessionId; ready(); },
    onFatalError(info) {
      const detail = info?.detail || 'could not start';
      failed(new Error(detail));
      if (current()) say(detail);
    },
    onStateChange(state) {
      if (current() && state === 'active') { unlockComposer(); setPhase('listening'); say('Listening…'); }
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
    return post('tool', { name: call?.name, query }).then((body) => {
      const shown = typeof body?.text === 'string' ? body.text.slice(0, 1500) : '';
      if (shown) { try { paint?.('mc', stripSpokenLabel(shown)); } catch (_) { /* the call carries on */ } }
      return JSON.stringify(body || {});
    });
  };
  const controller = new RealtimeVoiceController(hooks);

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

  const starting = controller.startSession({ provider: 'openai', conversation_id: chatId || undefined });
  await Promise.race([
    started,
    starting.then(() => { if (!sessionId) throw new Error('could not start'); }),
  ]);
  return { stop };
}
