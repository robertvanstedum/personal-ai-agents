// Which path Voice takes is the capabilities answer's: direct_voice present -> the direct path (mc_voice_direct.js, Spec 164
// v0.3, the provider speaking directly with MC's typed turn behind each consult); else managed_realtime present -> the managed
// path below; else today's chained relay (production MC voice until the direct path is admitted there; retired in Spec 165
// A6). A direct or managed path that was offered and failed says why; no other is tried.
// direct_records without direct_voice (Spec 165 §11.1 S1, S3: the direct path installed, not admitted): the thread alone
// (initThread: recovering and incomplete lines, and the summary card, so an earlier session's proposal can be decided). No
// live control is bound, nothing starts on the direct path, and Voice takes the managed path or the relay exactly as without it.
// Speaking with Master Craftsman (MC voice, v1). Off unless the server says so (data-mc-voice) AND the capabilities call answers.
//
// Chained, on the shared Confer controller: the microphone goes straight to the speech provider for TRANSCRIPTION only; each final transcript is submitted through the
// page's ordinary kept-note path (conversation.js submitVoiceUtterance), so Master Craftsman himself answers; then his kept reply is read aloud from the server's record.
// The controller's transcript is the owner's request, never a model's paraphrase. Nothing here stores audio or a provider transcript; the page keeps only what the note
// path keeps. On the record only: going Private, an unknown record mode, minimizing, or leaving the page ends the session first, including one still starting.
//
// What is and is not known up front: the capabilities call says the shared transport supports this provider, NOT that a key is configured. A missing or refused key shows
// as a plain failure when the session is started ("Voice could not start"); typing keeps working.
import { $, announce } from './dom.js';
import { paintVoiceButton } from './voice_button.js';
import { live, onChange } from './state.js';
import { recordMode } from './api.js';
import { submitVoiceUtterance, panelMode, mergeNotes } from './conversation.js';
import { stripSpokenLabel } from './mc_voice_walk.js';

// #607: a finished turn goes into the open thread as a plain line. Synchronous. Nothing here is awaited, and nothing
// here is posted: the voice must not wait on the writing.
function paintSpoken(role, text) {
  const clean = role === 'user' ? String(text || '').trim() : stripSpokenLabel(text);
  const thread = $('[data-mc-thread]');
  if (!thread || !clean) return;
  const li = document.createElement('li');
  li.className = 'msg msg-voice msg-note';
  li.setAttribute('data-live-spoken', '');
  const meta = document.createElement('p');
  meta.className = 'msg-meta';
  const label = document.createElement('span');
  label.className = 'msg-label';
  label.textContent = role === 'user' ? 'You:' : 'MC:';
  meta.append(label);
  const body = document.createElement('p');
  body.className = 'msg-text';
  body.textContent = clean;
  li.append(meta, body);
  thread.append(li);
  try { li.scrollIntoView({ block: 'nearest' }); } catch (_) { /* the line is already in the thread */ }
}

const WORDS = {
  private: 'Voice stopped: it is not built for Private yet. Typing in Private works as before.',
  record_unknown: 'Voice stopped: this tab does not know whether you are on the record.',
  minimized: 'Voice stopped: the chat was minimized.',
  limit: 'Voice stopped: the session reached its time limit.',
};
const STATUS_CLEAR_MS = 5000;        // #420: "Voice ended…" clears after about five seconds, or at the next send

// #567 (Robert, 13 Nov 2026): while MC works on what was said (8–28 s), one soft tone says it was heard. No words that are
// not MC's. The audio context is made on the Voice tap itself, since an iPhone plays sound only after a gesture.
let cueContext = null;
function primeCue() {
  try {
    const Context = window.AudioContext || window.webkitAudioContext;
    if (!Context) return;
    cueContext = cueContext || new Context();
    if (cueContext.state === 'suspended') cueContext.resume().catch(() => {});
  } catch (e) { cueContext = null; }         // no tone, and nothing else changes
}
function heardCue(ctx = cueContext) {
  if (!ctx) return false;
  try {
    const t = ctx.currentTime, tone = ctx.createOscillator(), level = ctx.createGain();
    tone.type = 'sine';
    tone.frequency.setValueAtTime(660, t);
    tone.frequency.exponentialRampToValueAtTime(880, t + 0.12);
    level.gain.setValueAtTime(0.0001, t);
    level.gain.exponentialRampToValueAtTime(0.06, t + 0.02);   // quiet: a cue, not an alert
    level.gain.exponentialRampToValueAtTime(0.0001, t + 0.25);
    tone.connect(level).connect(ctx.destination);
    tone.start(t);
    tone.stop(t + 0.27);
    return true;
  } catch (e) { return false; }
}

// One voice at a time beside CoS (FF-04, #526). When this page is MC's pane inside the CoS page (#mc-both), the
// microphone hand-off (guild:mic-claim) crosses the frame both ways: MC Voice or Dictate starting here tells the parent,
// which ends CoS's voice and dictation; CoS voice or dictation starting there posts a claim in, which ends both here as
// guild:mic-claim does. Only a same-origin parent is told or heard (targetOrigin and event.origin are this page's own
// origin, event.source the parent window), and the message carries nothing but its type. Not framed: nothing happens.
// Installed by every guild page (main.js always calls initMcVoice), so Dictate takes part even where MC Voice is off.
const MIC_CLAIM_MESSAGE = 'minimoi:mic-claim';
function relayMicClaimAcrossFrame(win = window, doc = document) {
  const host = win.parent, origin = win.location?.origin;
  if (!host || host === win || !origin || origin === 'null' || win.__minimoiMicRelay) return false;
  win.__minimoiMicRelay = true;
  doc.addEventListener('guild:mic-claim', (e) => {
    const who = e.detail?.who;
    if (who !== 'voice' && who !== 'dictation') return;          // a claim from the host itself, or the pane closing, stays here
    try { host.postMessage({ type: MIC_CLAIM_MESSAGE }, origin); } catch (_) { /* the host went away: nothing to tell */ }
  });
  win.addEventListener('message', (e) => {
    if (e.source !== host || e.origin !== origin || !e.data || typeof e.data !== 'object' || e.data.type !== MIC_CLAIM_MESSAGE) return;
    doc.dispatchEvent(new CustomEvent('guild:mic-claim', { detail: { who: 'host' } }));   // MC Voice and Dictate yield, as to each other
  });
  return true;
}

export function initMcVoice(page) {
  relayMicClaimAcrossFrame();
  const button = $('[data-mc-voice-btn]');
  const status = $('[data-mc-voice-status]');
  if (!button || !status || document.body.dataset.mcVoice !== 'true') return;
  const api = page.urls.api;
  const exportLink = $('[data-mc-voice-export]');
  const paintExport = () => {
    if (!exportLink) return;
    const allowed = live.known && !live.off && Boolean(page.conversation?.id);
    exportLink.hidden = !allowed;
    if (allowed) exportLink.setAttribute('href', `${api}/conversations/${encodeURIComponent(page.conversation.id)}/voice-transcript`);
    else exportLink.removeAttribute?.('href');
  };
  paintExport();
  onChange(paintExport);

  // `session` numbers the attempt: stop() moves it on, and every callback of an older attempt (a late transcript, error, state change or answer) is then ignored.
  let controller = null, starting = false, session = 0, provider = null, showingError = false, managed = null, direct = null, walk = false, directMod = null, sessionMod = null, directSession = null, directThread = null, transcriptEnding = null, endedAttempt = null, restartBlocked = false, ending = null, transcriptPaint = null, transcriptReveal = null, transcriptCancel = null, transcriptEpoch = 0;
  let quietCheck = null;                     // #799: the server's quiet-check times for the walk, or none

  let visualState = 'idle', pressed = false;
  const draw = () => {
    if (typeof paintVoiceButton === 'function') {
      paintVoiceButton(button, {state: ending ? 'ending' : showingError ? 'error' : pressed ? visualState : 'idle', active: pressed});
    } else {
      // Older hosts/test nodes without the progressive icon helper keep labels.
      button.textContent = pressed ? 'Stop voice' : ending ? 'Ending voice…' : 'Voice';
    }
  };
  const setPhase = state => { visualState = state; draw(); };
  let clearing = null;
  const say = (text, { loud = false, error = false, transient = false } = {}) => {
    showingError = error; status.textContent = text; status.hidden = !text; draw(); if (loud && text) announce(text);
    if (window.MiniMoiNotices) {
      if (error && text) { window.MiniMoiNotices.show('mc-voice', text, { title: 'Voice needs attention' }); status.textContent = ''; status.hidden = true; }
      else window.MiniMoiNotices.clear('mc-voice');
    }
    if (clearing) window.clearTimeout?.(clearing);
    clearing = null;
    // An ended line is a passing note (#420); an error stays until the next action.
    if (transient && text && typeof window.setTimeout === 'function') clearing = window.setTimeout(() => { if (status.textContent === text && !showingError) say(''); }, STATUS_CLEAR_MS);
  };
  const paint = (on) => { pressed=on;button.setAttribute('aria-pressed', String(on));draw();button.disabled=restartBlocked||Boolean(ending); };
  const headers = () => ({ 'Content-Type':'application/json', 'X-CSRF-Token': page.csrf_token, 'X-Record-Mode': recordMode() });
  // Walk sessions already consume the typed event in mc_voice_walk. Other realtime
  // calls receive context only, without a response request, cancellation or action.
  document.addEventListener('guild:walk-note', ({ detail }) => {
    if (!detail?.sendNow || detail.conversationId !== page.conversation?.id || !controller) return;
    const line = 'Owner typed this correction for the next natural pause. No action or approval: ' + JSON.stringify(detail.text);
    if (directSession) directSession.context?.(line);
    else controller.ownerContext?.(line);
  });
  const busy = () => Boolean(controller || starting || ending);
  // A note the chat just showed, while this direct call is open. The walk listens for the same event itself.
  document.addEventListener('guild:call-news', (event) => {
    const key = event.detail?.key;
    const instruction = event.detail?.instruction;
    if (key && instruction) directSession?.news?.(key, instruction);
  });

  // The Voice choice is the shared ⋯ menu's (core/founders_ui/static/partner-menu.js): the owner's, kept by MiniMoi for
  // every device (#659), and the server binds a call to it. Here it is only read at start and held while a call is live.
  async function available() {
    try {
      const r = await fetch(`${api}/mc/voice/capabilities`, { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
      const body = await r.json().catch(() => ({}));
      walk = body.voice_path === 'realtime';                              // the walk: OpenAI only (owner, 26 Nov: "keep the walk")
      quietCheck = body.quiet_check && typeof body.quiet_check === 'object' ? body.quiet_check : null;   // #799
      direct = !walk && body.direct_voice && typeof body.direct_voice === 'object' && (body.direct_voice.providers || []).length ? body.direct_voice : null;
      paintWalkNote();
      const records = !direct && body.direct_records && typeof body.direct_records === 'object' ? body.direct_records : null;
      if (r.ok && body.ok && records) initThread(records);              // installed, not admitted: the thread only
      if (!r.ok || !body.ok || !((body.providers || []).length || direct)) return null;
      managed=body.managed_realtime || null;
      if (managed) $('[data-mc-managed-settings]').hidden=false;      // the managed path's Transcript choice only
      if (direct) { initDirect(); const first = direct.providers[0]; return first.label || first.provider; }
      return body.providers[0].label || body.providers[0].provider || 'the speech provider';
    } catch (e) { return null; }
  }

  // Ends the attempt in every state: still loading the code, still asking the provider, connected, or working on a turn.
  function stop(reason, { quiet = false } = {}) {
    const privateStop=['private','record_unknown','minimized','pagehide'].includes(reason);
    if(privateStop){transcriptEpoch++;transcriptCancel?.();transcriptCancel=null;transcriptReveal=null;transcriptPaint=null;transcriptEnding=null;const box=$('[data-mc-voice-transcript]');if(box)box.hidden=true;const text=$('[data-mc-voice-transcript-text]');if(text)text.textContent='';}
    if(ending)return ending;
    endedAttempt=session;
    transcriptEnding=['user_ended','limit'].includes(reason)?session:null;
    const stoppedSession=++session,c=controller;
    controller=null;starting=false;
    let result;
    try{result=c?.stop(reason);}catch(_){restartBlocked=true;say('Voice termination could not be verified. Do not retry yet; typing still works.',{loud:true,error:true});}
    const finish=()=>{
      if(session!==stoppedSession)return;
      transcriptEnding=null;
      if(['user_ended','limit'].includes(reason))transcriptReveal?.();
      for(const selector of ['[data-partner-voice]','[data-mc-voice-transcript-choice]']){const node=$(selector);if(node){node.disabled=false;if(node.dataset)delete node.dataset.callLive;}}
      paint(false);
      if(!quiet&&!showingError)say(WORDS[reason]||(direct?DIRECT_ENDED:'Voice ended. Agent work already accepted may still finish.'),{loud:Boolean(WORDS[reason]),transient:!WORDS[reason]});
    };
    if(result&&typeof result.then==='function'){
      const pending=Promise.resolve(result).catch(()=>{
        if(session!==stoppedSession)return;
        restartBlocked=true;say('Voice termination could not be verified. Do not retry yet; typing still works.',{loud:true,error:true});
      }).finally(()=>{if(ending===pending)ending=null;finish();});
      ending=pending;
      paint(false);
      if(!quiet&&!showingError)say('Ending voice… microphone stopped; waiting for termination confirmation.');
      return pending;
    }
    finish();
  }

  async function start() {
    if (busy() || restartBlocked) return;
    if (!live.known) { say(WORDS.record_unknown, { loud: true, error: true }); return; }
    if (live.off) { say('Voice is not built for Private yet. Go back on the record to use it; typing in Private works as before.', { loud: true, error: true }); return; }
    document.dispatchEvent(new CustomEvent('guild:mic-claim', { detail: { who: 'voice' } }));        // dictation yields the microphone
    starting = true;
    const mine = ++session;
    endedAttempt=null;
    const current = () => mine === session;
    setPhase('connecting');
    paint(true);
    if (!direct && !managed && !walk) primeCue();    // on the tap, before any await (the chained path's tone)
    if (walk) { await startWalk(mine, current); return; }
    if (direct) {await startDirect(mine,current);return;}
    if (managed) {await startManaged(mine,current);return;}
    // Neither offered (production today: MINIMOI_MC_VOICE=1, direct not installed or not admitted, managed off): today's chained
    // relay, exactly as on main, until the direct path is admitted there (Spec 165 §9, §11). Never reached once direct or
    // managed is offered.
    say(`Connecting… Your speech is sent to ${provider} to be turned into text, and Master Craftsman's replies are read aloud by the same service.`);
    try {
      const { ConferVoiceController } = await import(`${api}/mc/voice/static/realtime-confer-controller.js`);
      if (!current()) return;                        // stopped while the code loaded
      class McVoiceController extends ConferVoiceController {
        // The shared controller would POST the transcript to a turn URL and play a server speech URL. Here the transcript goes through the page's own note path and
        // the kept reply is read from the record, so only the submit step is replaced; the session, transcription, duplicate-item and stale-generation handling are the controller's.
        async _submitTurn(text, requestId) {
          if (!this._active || !current()) return;       // a queued utterance of a stopped attempt is dropped, not sent
          this._onUserTurn(text);
          this._onStateChange('thinking');
          heardCue();                                    // one soft tone: heard, MC is working
          const result = await submitVoiceUtterance(text, requestId);
          if (!this._active || !current()) return;       // stopped, minimized, Private, or a new attempt since: nothing is spoken
          if (!result.ok) {
            this._onStateChange('listening');
            this._onError({ reason: result.reason, detail: result.message });
            return;
          }
          const c = page.conversation ? `?c=${encodeURIComponent(page.conversation.id)}` : '';
          await this._play(`${api}/mc/voice/speech/${encodeURIComponent(result.note_request_id)}${c}`);
        }

      }
      const guarded = (fn) => (...args) => { if (current()) fn(...args); };     // nothing from an older attempt repaints the page
      const c = new McVoiceController({
        capabilitiesUrl: `${api}/mc/voice/capabilities`,
        bootstrapUrl: `${api}/mc/voice/bootstrap`,
        turnUrl: null,
        conversationId: page.conversation ? page.conversation.id : 'owner',
        requestHeaders: headers,
        onStateChange: guarded((state, info) => {
          if (state === 'listening') { setPhase('listening'); if (!showingError) say('Listening… say your message; I will send it when you pause.'); }   // a problem stays on screen until the next turn
          else if (state === 'thinking') {setPhase('working');say('Working on it…');}
          else if (state === 'speaking') {setPhase('speaking');say('Speaking…');}
          else if (state === 'reconnecting') {setPhase('connecting');say('Reconnecting…');}
          else if (state === 'interrupted') {setPhase('listening');say('Listening…');}
          else if (state === 'stopped' && info && info.reason === 'duration_limit') stop('limit');
        }),
        onProvisionalTranscript: guarded((text) => { if (text) say(`Hearing: ${text}`); }),
        onWarning: guarded(() => say('This call will close itself after an hour.', { loud: true })),
        onError: guarded((e) => {
          say((e && (e.detail || e.reason)) ? `Voice: ${e.detail || e.reason}` : 'Voice could not continue.', { loud: true, error: true });
          if (e && ['start_failed', 'microphone_denied', 'reconnect_failed'].includes(e.reason)) stop('failed', { quiet: true });
        }),
      });
      controller = c;
      await c.start('openai');
    } catch (e) {
      if (current()) { stop('failed', { quiet: true }); say(`Voice could not start${e && e.message ? `: ${e.message}` : ''}. Typing still works.`, { loud: true, error: true }); }
    } finally {
      if (current()) starting = false;
    }
  }

  // The direct path (UI_CONTRACT_chunk_B.md). Its files are loaded only now that the capabilities answer offered it: the
  // Guild's thread (mc_voice_direct.js) and the shared session module (Spec 165 §4.3), served beside the controller.
  const DIRECT_ENDED = 'Voice ended. What was said is in the conversation.';
  // The walk (production's MC voice, OpenAI only). The shared menu's Voice still sets typed MC's model; for a call it is
  // never taken as a promise: with Grok chosen, the menu and the call both say the call stays on OpenAI.
  const WALK_OPENAI = 'MC voice calls stay on OpenAI.';
  function paintWalkNote() {
    const note = $('[data-mc-walk-note]');
    if (note) note.hidden = !(walk && $('[data-partner-voice]')?.value === 'xai');
  }
  document.addEventListener('partner:voice', paintWalkNote);
  $('[data-partner-voice]')?.addEventListener?.('change', paintWalkNote);
  // #578: after a talking call, its whole transcript, tucked (closed) under the composer, with a download from the server.
  function showWalkTranscript({ turns, url }) {
    const box = $('[data-mc-voice-transcript]'), text = $('[data-mc-voice-transcript-text]');
    if (!box || !text) return;
    const summary = box.querySelector('summary');
    if (summary) summary.textContent = `Voice call transcript · ${turns.length} turns · saved`;
    text.textContent = turns.map((t) => `${t.role === 'user' ? 'You' : 'MC'}: ${t.text}`).join('\n\n');
    box.hidden = false;
    box.open = false;
    // Its own link inside the box: the options menu's export link is hidden on this path and repainted per conversation.
    const link = box.querySelector('[data-mc-voice-call-download]');
    if (link && url) { link.setAttribute('href', url); link.hidden = false; }
  }
  async function startWalk(mine, current) {
    const notice = $('[data-mc-voice-notice]');
    const grok = $('[data-partner-voice]')?.value === 'xai';
    if (notice) { notice.textContent = grok ? WALK_OPENAI : ''; notice.hidden = !grok; }
    say(grok ? WALK_OPENAI : 'Connecting…');
    try {
      const { startMcWalk } = await import('./mc_voice_walk.js');
      if (!current()) return;
      const call = await startMcWalk({
        api, headers, current,
        say: (text) => { if (current()) say(text); },
        setPhase: (phase) => { if (current()) setPhase(phase); },
        saved: showWalkTranscript,
        conversationId: () => page.conversation?.id,
        voiceRevision: $('[data-partner-voice]')?.dataset?.voiceRevision,
        paint: (role, text) => { if (current()) paintSpoken(role, text); },
        onLost: () => { if (current()) stop('connection_lost', { quiet: true }); },   // 4 Dec: gave up reconnecting
        quiet: quietCheck,                                                         // #799: asks after a long quiet, then ends
      });
      if (!current()) { call.stop('user_ended'); return; }        // ended while it was starting: nothing stays open
      controller = call;
    } catch (e) {
      if (current()) { stop('failed', { quiet: true }); say(`Voice could not start${e && e.message ? `: ${e.message}` : ''}. Typing still works.`, { loud: true, error: true }); }
    } finally {
      if (current()) starting = false;
    }
  }

  const loadDirect = () => directMod ? Promise.resolve(directMod) : import('./mc_voice_direct.js').then((m) => (directMod = m));
  const loadSession = () => sessionMod ? Promise.resolve(sessionMod) : import(`${api}/mc/voice/static/direct-voice-session.js`).then((m) => (sessionMod = m));
  const liveBar = () => $('[data-mc-voice-live]');
  async function revealDirect() {
    const cid = page.conversation?.id;
    if (!cid || !directThread) return;
    try {
      const r = await fetch(`${api}/notes?limit=200&conversation=${encodeURIComponent(cid)}`, { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
      const body = await r.json().catch(() => ({}));
      if (!r.ok || page.conversation?.id !== cid) return;
      mergeNotes(body.notes || []);
      directThread.paint(body.voice_sessions, body.notes);
    } catch (e) { /* the thread shows it on the next load */ }
  }
  // The thread on the direct path's records (`meta`: direct_voice when admitted, direct_records when only installed): its
  // recovering and incomplete lines and the summary card (Confirm, Edit, Decline), posting through the session module's
  // jsonPost. It binds no live control and starts nothing; initDirect adds those.
  async function initThread(meta) {
    try {
      const [mod, voice] = await Promise.all([loadDirect(), loadSession()]);
      directThread = mod.voiceThread({ doc: document, direct: meta, thread: () => $('[data-mc-thread]'), mine: () => directSession?.sessionId() || null,
        post: voice.jsonPost((...a) => fetch(...a), headers), conversationId: () => page.conversation?.id, reveal: revealDirect });
      directThread.paint(page.floor?.notes?.voice_sessions, page.floor?.notes?.recent);
    } catch (e) { /* admitted: Voice says so when it is pressed; installed only: the server-rendered thread stays as it is */ }
    // The thread's voice lines follow the conversation, not only this tab's own End (UI review #7): repainted from every notes
    // read the page already makes, and read afresh when the tab comes back into view.
    document.addEventListener('guild:notes-read', (e) => {
      const read = e.detail || {};
      if (!directThread || !page.conversation?.id || read.conversationId !== page.conversation.id) return;
      mergeNotes((read.notes || []).filter((note) => note && note.voice));
      directThread.paint(read.voice_sessions, read.notes);
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) revealDirect(); });
  }
  async function initDirect() {
    const choice = $('[data-mc-voice-transcript-choice]');
    if (choice?.parentElement) choice.parentElement.hidden = true;          // the checkbox is unused: spoken lines stay in the transcript box
    await initThread(direct);
    $('[data-mc-voice-end]')?.addEventListener?.('click', () => { if (directSession?.proposing()) directSession.sumUp(); else if (busy()) stop('user_ended'); });
    $('[data-mc-voice-check]')?.addEventListener?.('click', () => directSession?.check());
    $('[data-mc-voice-sumup]')?.addEventListener?.('click', () => directSession?.sumUp());
    $('[data-mc-voice-keep]')?.addEventListener?.('click', () => directSession?.keepTalking());
  }
  async function startDirect(mine,current) {
    const selector=$('[data-partner-voice]');
    if(selector){selector.disabled=true;selector.dataset.callLive='true';}
    const spokenBox=$('[data-mc-voice-transcript]'),spokenText=$('[data-mc-voice-transcript-text]');
    if(spokenText)spokenText.textContent='';
    if(spokenBox)spokenBox.hidden=true;
    say('Connecting voice…');
    let handle=null,mineSession=null;
    const mineNow=()=>controller===handle&&handle!==null;
    const ui={
      say:(text,o)=>{if(current()||endedAttempt===mine)say(text,o);},
      phase:(state)=>{if(current())setPhase(state);},
      live:(on)=>{const bar=liveBar();if(bar)bar.hidden=!on||!current();if(!on){const p=$('[data-mc-voice-propose]');if(p)p.hidden=true;}},
      elapsed:(text)=>{const n=$('[data-mc-voice-elapsed]');if(n)n.textContent=text;},
      notice:(text)=>{const n=$('[data-mc-voice-notice]');if(n){n.textContent=text||'';n.hidden=!text;}},
      // #607: each finished turn is a plain line in the thread. The status line still replaces itself. The draw is synchronous.
      spoken:(text)=>{ if(current()) paintSpoken('mc', text); },
      heard:(text)=>{ if(current()) paintSpoken('user', text); },
      propose:(on)=>{const p=$('[data-mc-voice-propose]');if(p)p.hidden=!on||!current();if(on&&current())announce('Shall I sum up?');},
      checking:(on)=>{const b=$('[data-mc-voice-check]');if(b)b.disabled=Boolean(on);},
      // The session ended by itself (a refusal, the provider, the summary, the time limit): the button is ready again.
      ended:(words,{error=false}={})=>{
        if(directSession===mineSession)directSession=null;
        if(mineNow()){controller=null;starting=false;endedAttempt=mine;paint(false);setPhase('idle');if(selector){selector.disabled=false;delete selector.dataset.callLive;}}
        if(words&&(current()||endedAttempt===mine))say(words,{loud:error,error,transient:!error});
      },
    };
    try {
      const voice=await loadSession();
      if(!current())return;
      const s=voice.directVoice({page,direct,ui,headers,fetch:(...a)=>fetch(...a),reveal:revealDirect,
        loadController:()=>import(`${api}/mc/voice/static/realtime-voice-controller.js`),
        setTimeout:(fn,ms)=>window.setTimeout(fn,ms),clearTimeout:(t)=>window.clearTimeout(t),
        setInterval:(fn,ms)=>window.setInterval(fn,ms),clearInterval:(t)=>window.clearInterval(t)});
      handle={stop:reason=>s.end(reason)};
      controller=handle;directSession=mineSession=s;
      await s.start(selector?.value||direct.default_provider,selector?.dataset?.voiceRevision);
    } catch (_) {if(current()){stop('failed',{quiet:true});say('Voice unavailable: the voice page could not load. Typing still works.',{loud:true,error:true});}}
    finally {if(current())starting=false;if(!busy()&&selector){selector.disabled=false;delete selector.dataset.callLive;}}
  }

  async function startManaged(mine,current) {
    const cid=page.conversation?.id;
    if (!cid) {stop('failed',{quiet:true});say('Open a saved conversation before using voice.',{error:true});return;}
    const selector=$('[data-partner-voice]'),choice=$('[data-mc-voice-transcript-choice]');
    transcriptCancel?.();
    const displayEpoch=++transcriptEpoch;
    let latestTurns=[],afterEnd=false,savedText='',savedRead=null;
    const displayAllowed=()=>transcriptEpoch===displayEpoch&&(current()||endedAttempt===mine)&&!live.off&&live.known&&page.conversation?.id===cid;
    const paintTranscript=()=>{
      if(!displayAllowed())return;
      const shown=afterEnd||Boolean(choice?.checked),box=$('[data-mc-voice-transcript]');
      $('[data-mc-voice-transcript-text]').textContent=afterEnd?(savedText||'Loading saved voice transcript…'):shown?latestTurns.map(t=>`${t.speaker==='user'?'You':'Voice'}: ${t.text}${t.completed?'':' [in progress / partial]'}`).join('\n\n'):'';
      box.hidden=!shown||(!afterEnd&&latestTurns.length===0);
    };
    const revealSaved=()=>{
      if(!displayAllowed())return;
      afterEnd=true;$('[data-mc-voice-transcript]').open=true;paintTranscript();
      if(savedRead)return savedRead;
      const aborter=new AbortController();transcriptCancel=()=>aborter.abort();
      let timeout;
      savedRead=(async()=>{
        try{
          const request=(async()=>{
            const response=await fetch(`${api}/conversations/${encodeURIComponent(cid)}/voice-transcript`,
              {credentials:'same-origin',cache:'no-store',redirect:'error',headers:{Accept:'text/plain'},signal:aborter.signal});
            if(!response.ok||!/^text\/plain(?:;|$)/i.test(response.headers.get('content-type')||''))throw new Error('saved_transcript_unavailable');
            return response.text();
          })();
          // Bound both network and body reads even when cancellation stalls.
          // A late response cannot paint after the timeout has won.
          const text=await Promise.race([request,new Promise((_,reject)=>{
            timeout=setTimeout(()=>{aborter.abort();reject(new Error('saved_transcript_timeout'));},5000);
          })]);
          // This fixed owner-authorized export is server-bounded to1MiB. Never
          // paint HTML, error bodies or the browser buffer as a saved receipt.
          if(!text||text.length>1100000)throw new Error('saved_transcript_bound');
          if(displayAllowed()){savedText=text;paintTranscript();}
        }catch(_){
          if(displayAllowed()){savedText='Saved voice transcript is unavailable here. The download link can be checked later; no complete transcript is verified.';paintTranscript();}
        }finally{clearTimeout(timeout);}
      })();
      return savedRead;
    };
    transcriptPaint=paintTranscript;transcriptReveal=revealSaved;
    let terminal=false,failed=false;
    if(selector)selector.disabled=true;choice.disabled=false;
    $('[data-mc-voice-transcript]').hidden=true;$('[data-mc-voice-transcript-text]').textContent='';
    say('Connecting voice…');
    try {
      const {RealtimeVoiceController}=await import(`${api}/mc/voice/static/realtime-voice-controller.js`);
      if (!current()) return;
      const c=new RealtimeVoiceController({managedBootstrap:{sessionUrl:managed.session_url},openingInstruction:null,
        requestHeaders:headers,includeTranscriptAfterEnd:true,
        onStateChange:state=>{
          if(!current())return;
          if(state==='active'&&!terminal&&!failed){setPhase('listening');say('Listening…');}
          if(state==='ending'&&!failed)setPhase('ending');
          if(state==='ended'){
            terminal=true;endedAttempt=mine;controller=null;starting=false;paint(false);
            if(selector)selector.disabled=false;choice.disabled=false;
            revealSaved();
            // #420 on every MC voice path (UI review #5): the ended line clears after about five seconds or at the next send.
            if(!showingError)say('Voice ended. Agent work already accepted may still finish.',{transient:true});
          }
        },
        onInputState:phase=>{
          if(!current()||terminal||failed||showingError)return;
          const text={consulting:'Working on that…',speaking:'Speaking…',speech_started:'Listening…',
            speech_stopped:'Understanding your speech…',understood:'Preparing a reply…'}[phase];
          if(text){setPhase(phase==='speech_started'?'listening':phase==='speaking'?'speaking':'working');say(text);}
        },
        onWarning:()=>{if(current()&&!terminal&&!failed)say('Voice will stop in about two minutes.',{loud:true});},
        onStop:()=>{if(current())stop('limit');},
        onFatalError:error=>{
          if(!(current()||endedAttempt===mine))return;
          failed=true;
          if(['voice_session_unresolved','agent_action_unresolved'].includes(error?.reason)){
            restartBlocked=true;button.disabled=true;
            const message=error.reason==='voice_session_unresolved'
              ? 'An earlier voice session has not been confirmed ended. Its status needs verification before voice can start. Typing still works.'
              : 'An earlier agent action needs verification before voice can start. Typing still works.';
            say(message,{loud:true,error:true});
          }else if(error?.reason==='transcript_retention_failed'){
            say('Voice ended, but part of the conversation could not be saved. The visible transcript may help; saved history is incomplete.',{loud:true,error:true});
          }else if(error?.reason==='termination_uncertain'){
            restartBlocked=true;button.disabled=true;
            say('Voice stopped on this page, but provider termination is unconfirmed. Do not retry yet; typing still works.',{loud:true,error:true});
          }else if(!restartBlocked){
            say('Voice stopped. Any agent action already accepted may still finish; check its record. Typing still works.',{loud:true,error:true});
          }
        },
        onTranscriptUpdate:turns=>{
          if(!current()||!displayAllowed())return;
          latestTurns=turns;
          paintTranscript();
        },
        onFinalize:result=>{
          if (!(current()||transcriptEnding===mine||endedAttempt===mine)||!displayAllowed())return;
          latestTurns=result.turns||[];
          paintTranscript();
        }});
      controller={stop:reason=>c.endSession(reason), ownerContext:line=>c.addContext?.(line)};
      // The managed path is OpenAI only (the controller refuses any other provider before a request): it never reads the
      // shared Voice, which may say Grok, so the server's own refusal (an unresolved earlier session or action) still shows.
      await c.startSession({provider:'openai',conversation_id:cid});
    } catch (_) {if(current()){stop('failed',{quiet:true});say(restartBlocked?'The earlier voice session needs verification before another can start. Typing still works.':'Voice could not start. No new session was confirmed; typing still works.',{loud:true,error:true});}}
    finally {if(current())starting=false;if(!busy()){if(selector)selector.disabled=false;choice.disabled=false;}}
  }

  $('[data-mc-voice-transcript-choice]')?.addEventListener?.('change',()=>{
    if($('[data-mc-voice-transcript-choice]').checked)$('[data-mc-voice-transcript]').open=true;
    transcriptPaint?.();
  });
  button.addEventListener('click', () => { if (busy()) stop('user_ended'); else start(); });
  // #420: the next send clears the voice status line, an ended note or an error alike (an error stays until an action).
  $('[data-mc-composer]')?.addEventListener?.('submit', () => { if (!busy() && (status.textContent || showingError)) say(''); });
  document.addEventListener('guild:mic-claim', (e) => { if (e.detail?.who !== 'voice' && busy()) stop('user_ended', { quiet: true }); });
  onChange(() => { if (live.off || !live.known) {transcriptEpoch++;transcriptCancel?.();transcriptCancel=null;transcriptReveal=null;transcriptPaint=null;if(busy())stop(live.off?'private':'record_unknown');const box=$('[data-mc-voice-transcript]');if(box)box.hidden=true;const text=$('[data-mc-voice-transcript-text]');if(text)text.textContent='';} });
  new MutationObserver(() => { if (busy() && panelMode() === 'pill') stop('minimized'); }).observe(document.body, { attributes: true, attributeFilter: ['data-mc-mode'] });
  // A direct session already ending (End pressed, its last post or End unanswered) is told too: it sends End again with
  // keepalive, since stop() returns the ending in progress (UI review #1).
  window.addEventListener('pagehide', () => { directSession?.end('pagehide'); if (busy()) stop('pagehide', { quiet: true }); });

  available().then((label) => { if (label) { provider = label; button.hidden = false; } });
}
