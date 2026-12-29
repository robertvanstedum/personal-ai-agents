/* Canonical history owns messages; device state only keeps unsent drafts and request identities. */
(() => {
  const input = document.getElementById('send-input'), log = document.getElementById('chat-log');
  const state = document.getElementById('save-state');
  const hero = document.getElementById('cos-greeting');   // the greeting card, shown again whenever a chat is empty
  const greeting = () => { const h = new Date().getHours(); return h >= 5 && h < 12 ? 'Good morning' : h >= 12 && h < 18 ? 'Good afternoon' : 'Good evening'; };
  function greet() { for (const el of new Set([...document.querySelectorAll('[data-greeting]'), ...hero.querySelectorAll('[data-greeting]')])) { const text = greeting() + ', Robert.'; if (el.textContent !== text) el.textContent = text; } }
  greet(); setInterval(greet, 60000);   // a page left open across 12:00, 18:00 or 5:00 follows the clock
  hero.remove();   // it comes back after the first read, and only if the chat is empty
  const base = location.pathname.replace(/\/ui(?:\/[^/]*)?\/?$/, '') + '/ui/';
  const reviewLink = document.querySelector('[data-native-review-thread]');
  let voiceConversation = null, cid = null, conversation = null, before = null, next = null, busy = false, viewingEarlier = false, generation = 0, signature = '', reloadToken = 0;
  const stoppedTurns = new Set();
  const storage = (key, value) => { try { if (value !== undefined) sessionStorage.setItem(key, value); return sessionStorage.getItem(key); } catch (_) { return null; } };
  let device; try { device = localStorage.getItem('minimoi-device'); if (!device) { device = crypto.randomUUID(); localStorage.setItem('minimoi-device', device); } } catch (_) { device = 'browser'; }
  const draftKey = () => 'cos-draft:' + cid;
  const pendingKey = () => 'cos-pending:' + cid;
  const headers = () => ({'Content-Type':'application/json', ...cosWriteHeaders()});
  async function api(path, body) {
    const r = await fetch(base + path, {method: body === undefined ? 'GET' : 'POST', headers: headers(), cache: 'no-store', ...(body === undefined ? {} : {body:JSON.stringify(body)})});
    const data = await r.json(); if (!r.ok) throw new Error(data.error || 'Unavailable'); return data;
  }
  const pending = () => { try { return JSON.parse(storage(pendingKey()) || 'null'); } catch (_) { return null; } };
  function clearPending() { storage(pendingKey(), 'null'); }
  function persistDraft() { if (cid) {storage(draftKey(), input.value);storage(draftKey()+':files',JSON.stringify(attached));} }
  // Review 06: your turns on the right; CoS's on the left under its name and the time.
  const clock = iso => { const d = new Date(iso || ''); if (isNaN(d)) return ''; const t = d.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
    return d.toDateString() === new Date().toDateString() ? t : d.toLocaleDateString([], {day:'numeric', month:'short'}) + ', ' + t; };
  function row(label, text, id, at, plain = false) {
    const mine = label === 'You';
    const item = document.createElement('div'); item.className = 'msg ' + (mine ? 'msg-user' : 'msg-cos'); item.dataset.turn = id || ''; if (at) item.dataset.at = at;
    const who = document.createElement('div'); who.className = 'msg-label'; who.textContent = mine || plain ? label : 'Chief of Staff';
    const time = clock(at); if (time) who.dataset.time = time;
    const words = document.createElement('div'); words.className = 'msg-text'; words.textContent = text;
    if (!mine && !plain) window.MiniMoiMessageText?.render(words, text);
    item.append(who, words); return item;
  }
  function stopButton(conversationId, turnId, onStopped) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'btn-mini'; button.textContent = 'Stop';
    const shownAt = generation;
    const current = () => cid === conversationId && generation === shownAt && button.isConnected;
    button.onclick = async () => {
      if (!current() || button.disabled) return;
      button.disabled = true;
      try {
        const result = await api('history/conversations/' + encodeURIComponent(conversationId) + '/turns/' + encodeURIComponent(turnId) + '/stop', {});
        if (!current()) { refreshList(true); return; }
        if (result.stop_requested === true) { stoppedTurns.add(turnId); onStopped?.(); }
        button.textContent = result.stop_requested ? 'Stop requested' : 'Answer already saved';
        button.dataset.stopState = result.stop_requested ? 'requested' : 'saved';
        state.textContent = result.stop_requested ? 'Stop requested; already-started work may still finish.' : 'Saved';
        signature = ''; await reload();
      } catch (err) {
        if (!current()) return;
        button.disabled = false;
        state.textContent = /history_unavailable/i.test(String(err && err.message))
          ? 'Stop not confirmed: history is unavailable. You can try Stop again.'
          : 'Stop not confirmed. You can try Stop again.';
      }
    };
    return button;
  }
  function replyState(turn) {
    const stopped = turn.failure_code === 'owner_stop' || stoppedTurns.has(turn.turn_id);
    if (turn.reply_text && !stopped) return {kind: 'answer', text: turn.reply_text};
    if (stopped) return {kind: 'stop', text: turn.reply_text || 'Stop requested. No late answer will be saved. Already-started work may still finish and incur cost.'};
    if (turn.status === 'pending') return {kind: 'pending', text: 'Working on it'};
    if (turn.failure_code === 'interrupted') return {kind: 'interrupted', text: 'This reply was interrupted. Your message is saved.'};
    return {kind: 'failed', text: 'CoS could not complete this reply. Your message is saved.'};
  }
  function stopRequestedChip() {
    const label = document.createElement('button');
    label.type = 'button'; label.className = 'btn-mini'; label.disabled = true;
    label.textContent = 'Stop requested'; label.dataset.stopState = 'requested';
    return label;
  }
  async function reload(earlier = false) {
    const holdRun = window.cosTurnRunning && !stoppedTurns.size;
    if (!cid || busy || input.disabled || holdRun || (viewingEarlier && !earlier)) return;
    const selected = cid, epoch = generation, token = ++reloadToken;
    const d = await api('history/conversations/' + encodeURIComponent(cid) + '/turns?limit=50' + (earlier && before ? '&before_seq=' + before : ''));
    if (token !== reloadToken || selected !== cid || epoch !== generation || input.disabled) return;
    if (window.cosTurnRunning && !stoppedTurns.size) return;
    const sig = JSON.stringify(d); if (!earlier && sig === signature) return;
    signature = sig; before = d.next_before_seq; document.dispatchEvent(new CustomEvent('cos:turns-changed', {detail: {id: cid}}));
    const frag = document.createDocumentFragment();
    for (const turn of d.items) {
      // A turn that answers several held lines shows each as the message he sent (in-flight notes build spec, section 3).
      if (Array.isArray(turn.lines) && turn.lines.length > 1) for (const line of turn.lines) frag.append(row('You', line.text, turn.turn_id, turn.created_at));
      else frag.append(row('You', turn.user_text, turn.turn_id, turn.created_at));
      const view = replyState(turn);
      if (view.kind === 'answer') frag.append(row('CoS', view.text, turn.turn_id, turn.answered_at || turn.created_at));
      else {
        const reply = row('CoS', view.text, turn.turn_id, turn.created_at);
        if (view.kind === 'stop') reply.append(stopRequestedChip());
        else if (view.kind === 'pending' && turn.channel !== 'voice') reply.append(stopButton(cid, turn.turn_id));
        frag.append(reply);
      }
      const p = pending();
      if (p && turn.turn_id === 't-' + p.id.replaceAll('-', '')) { state.textContent = 'Saved'; if (turn.status !== 'pending') { if (input.value === JSON.parse(p.key)[0]) { input.value=''; persistDraft(); } const sentIds=new Set((p.files||[]).map(f=>f.file_id)); attached=attached.filter(f=>!sentIds.has(f.file_id));renderTray();window.MiniMoiNotices?.clear('cos-chat:' + cid + ':' + p.id);clearPending(); } }
    }
    if (!earlier) {
      const running = d.items.find(t => t.status === 'pending' && t.channel === 'web');
      window.cosHistory.pendingTyped = running ? {cid, id: running.turn_id} : null;
    }
    if (!earlier) window.cosHistory.pendingTurn = d.items.some(t => t.status === 'pending');   // a turn still running (perhaps from before a reload)
    for (const note of d.notes || []) {
      const review = note.note_id?.startsWith('consult:native-review-');
      frag.append(row(review ? 'Verified review' : 'CoS', note.text || note.body || 'Saved update',
        undefined, review ? note.created_at : undefined, review));
    }
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    if (earlier) { viewingEarlier = true; const h = log.scrollHeight; log.prepend(frag); log.scrollTop += log.scrollHeight - h; }
    else {
      // The greeting stays at the top of a chat that started empty in this view, so it scrolls away instead of vanishing
      // on the next refresh; a chat opened with turns already in it never shows it.
      const keepHero = hero.isConnected && hero.dataset.conversation === (cid || '');
      const live = [...log.querySelectorAll('[data-live-spoken], .msg-thinking')];
      log.replaceChildren(frag);
      if (keepHero) log.prepend(hero);
      else if (!d.items.length && !(d.notes || []).length) { greet(); hero.dataset.conversation = cid || ''; log.append(hero); }
      const have = new Set([...log.querySelectorAll('.msg-text')].map((n) => (n.textContent || '').trim()));
      for (const node of live) {
        if (node.classList?.contains('msg-thinking')) {
          if (node.dataset?.stopConfirmed || node.querySelector('[data-stop-state="requested"]')) log.append(node);
          continue;
        }
        const t = (node.querySelector('.msg-text')?.textContent || '').trim();
        if (t && !have.has(t)) { log.append(node); have.add(t); }
      }
      if (atBottom) log.scrollTop = log.scrollHeight;
    }
    document.getElementById('history-earlier').hidden = !before;
    document.dispatchEvent(new CustomEvent('cos:chat-rendered', {detail: {id: cid}}));
  }
  async function releaseVoice() {
    const pending=[]; let deadline;
    document.dispatchEvent(new CustomEvent('minimoi:companion-opening',{detail:{waitUntil:p=>pending.push(Promise.resolve(p))}}));
    try { await Promise.race([Promise.all(pending),new Promise((_,reject)=>{deadline=setTimeout(()=>reject(new Error('Voice termination pending')),8000);})]); }
    finally { clearTimeout(deadline); }
  }
  let selecting = false;
  async function select(id, doc, opts = {}) {
    const internal = opts.internal === true, keepDevice = opts.keepDevice === true;
    if (!internal && !window.cosHistory.ready) throw new Error("Wait for the conversation to open.");
    if (selecting) throw new Error('Wait for the conversation to open.');
    if (input.disabled || window.cosTurnRunning || uploading) throw new Error('Wait for the current message or upload.');
    const wasReady = window.cosHistory.ready;
    window.cosHistory.ready = false;
    selecting = true; window.cosVoiceSelecting = true;
    document.getElementById('btn-voice').disabled = true;
    try {
    if (cid && cid !== id) await releaseVoice();
    persistDraft(); const typedFrom = input.value;
    if (!keepDevice) await api('history/selection', {device, conversation_id:id});
    storage('cos-window-selection', id);
    // Words typed while the chat opens are meant for the chat being opened, never the old chat's draft.
    const late = cid !== id && input.value !== typedFrom && input.value.startsWith(typedFrom) ? input.value.slice(typedFrom.length) : '';
    if (cid !== id) log.replaceChildren(); // Never show the old transcript under a new chat title.
    cid = id; conversation = doc; document.dispatchEvent(new CustomEvent('cos:conversation', {detail: {id}})); generation++; signature = ''; before = null; viewingEarlier = false;
    input.value = storage(draftKey()) || '';
    const recover=pending();
    let draftFiles=[]; try {draftFiles=JSON.parse(storage(draftKey()+':files')||'[]');}catch(_){}
    attached=recover?.files || (Array.isArray(draftFiles)?draftFiles:[]);
    if(recover && !input.value) input.value=recover.text || '';
    if(late.trim() && !input.value) input.value=late.trimStart();
    renderTray(); persistDraft();
    state.textContent = pending() ? 'Checking…' : 'Saved';
    window.cosHistory.conversationId = cid; showTitle(doc); markCurrent();
    if (reviewLink) {
      const allowed = !doc?.private && !doc?.read_only && cid === reviewLink.dataset.nativeReviewThread;
      reviewLink.hidden = !allowed;
      if (allowed) reviewLink.href = '/app/cos/native-reviews/' + encodeURIComponent(cid);
      else reviewLink.removeAttribute('href');
    }
    // Direct voice binds its transport and records to this selected, non-private conversation.
    document.body.dataset.historyPrivate = String(Boolean(doc?.private));
    const voice = document.getElementById('btn-voice'); window.cosVoiceConversationId = cid === voiceConversation ? 'owner' : cid;
    window.cosVoiceConversationAllowed = !doc?.private && !doc?.read_only;
    voice.disabled = !window.cosVoiceConversationAllowed;
    if (!window.cosVoiceConversationAllowed) { voice.title = 'Voice is unavailable in a private or read-only conversation.'; document.getElementById('voice-status').textContent = 'Voice is unavailable in a private or read-only conversation.'; }
    try { await reload(); }
    catch (error) { state.textContent = 'This conversation could not be loaded. Your messages remain saved.'; throw error; }
    document.dispatchEvent(new CustomEvent('cos:conversation-selected'));
    log.scrollTop = Number(storage('cos-scroll:' + cid) || log.scrollHeight);
    } finally {
      selecting = false; window.cosVoiceSelecting = false;
      window.cosHistory.ready = wasReady;
      document.dispatchEvent(new CustomEvent('cos:conversation-selected'));
    }
  }
  async function list(more = false) {
    const d = await api('history/conversations?limit=50' + (more && next ? '&cursor=' + encodeURIComponent(next) : ''));
    const el = document.getElementById('history-list'); if (!more) el.replaceChildren();
    for (const c of d.items) { const b = document.createElement('button'); b.type='button'; b.className='history-row'; b.textContent=(c.title || 'Conversation') + (c.private ? ' · Private' : ''); b.onclick=async()=>{try { await select(c.conversation_id,c); activateTab('confer',true); document.getElementById('history-sheet').close(); } catch (_) { state.textContent='Could not open that conversation.'; }}; el.append(b); }
    next=d.next; document.getElementById('history-more').hidden=!next;
  }
  window.cosHistory = {ready:false, device, conversationId:null, persistDraft, stopButton,
    restoreQueueDraft(id, text, files) {
      const key = 'cos-draft:' + id;
      try {
        // Queue submission cleared this editor. Never replace a newer draft or attachment.
        const previous = sessionStorage.getItem(key);
        const attachments = JSON.parse(sessionStorage.getItem(key + ':files') || '[]');
        if ((previous || '').trim() || !Array.isArray(attachments) || attachments.length) return false;
        sessionStorage.setItem(key, text);
        sessionStorage.setItem(key + ':files', JSON.stringify(files));
        return true;
      } catch (_) { return false; }
    },
    requestId(text, files) { const previous=pending(), key=JSON.stringify([text, files.map(f=>f.file_id)]); if(previous && previous.key!==key){state.textContent='Checking the previous message before sending another.';return null;} const id=previous?.id || crypto.randomUUID(); storage(pendingKey(),JSON.stringify({id,key,text,files})); state.textContent='Checking…'; return id; },
    confirm(h, operation) { const receipt = operation && ((['note_save','reminder_set'].includes(operation.type) && ['saved','deduplicated'].includes(operation.status) && operation.operation_id) || (operation.type==='session_reset' && operation.status==='reset')); if (h?.failure_code === 'owner_stop') {clearPending();state.textContent='Stop requested; already-started work may still finish.';} else if (h?.saved || receipt) {clearPending();state.textContent='Saved';} else state.textContent='Save not confirmed'; refreshList(); },
    adopt(id, text, files) { const previous=pending(); if(previous && previous.id!==id){state.textContent='Checking the previous message before sending another.';return null;} storage(pendingKey(),JSON.stringify({id,key:JSON.stringify([text, files.map(f=>f.file_id)]),text,files})); state.textContent='Checking…'; return id; },
    uncertain(h) { if(h?.refused){clearPending();state.textContent='Not saved';}else state.textContent='Checking…'; }
  };
  log.addEventListener('scroll',()=>{if(cid)storage('cos-scroll:' + cid,String(log.scrollTop));});
  input.addEventListener('input',persistDraft); window.addEventListener('pagehide',persistDraft);
  for(const b of document.querySelectorAll('[data-close-sheet]')) b.onclick=()=>b.closest('dialog').close();
  document.getElementById('history-open').onclick=()=>{document.getElementById('history-sheet').showModal();list().catch(()=>state.textContent='History is unavailable.');};
  document.getElementById('history-more').onclick=()=>list(true).catch(()=>state.textContent='Could not load more history.');
  document.getElementById('history-earlier').onclick=()=>{if(viewingEarlier){viewingEarlier=false;signature='';document.getElementById('history-earlier').textContent='Earlier messages';reload().catch(()=>state.textContent='Could not load messages.');}else{reload(true).then(()=>{document.getElementById('history-earlier').hidden=false;document.getElementById('history-earlier').textContent='Return to latest';}).catch(()=>state.textContent='Could not load earlier messages.');}};
  let creatingConversation = false;
  // New chat and the Private lock (#510) start a conversation the same way; only the private flag, set once at creation, differs.
  async function startConversation(isPrivate){
    if(creatingConversation || selecting || !window.cosHistory.ready)return;
    if(input.disabled||window.cosTurnRunning||uploading){state.textContent='Wait for the current message or upload.';return;}
    creatingConversation=true; window.cosHistory.ready=false;
    const controls=[...document.querySelectorAll('[data-new-conversation],[data-cos-private],[data-private-exit]')];controls.forEach(b=>b.disabled=true);
    try{const typedFrom=input.value;const c=await api('history/conversations',isPrivate?{title:'New conversation',private:true}:{title:'New conversation'});const late=input.value!==typedFrom&&input.value.startsWith(typedFrom)?input.value.slice(typedFrom.length):'';input.value=typedFrom;await select(c.conversation_id,c,{internal:true});if(late.trim()&&!input.value){input.value=late.trimStart();persistDraft();}closeDrawer();refreshList();document.getElementById('history-sheet').close();if(!document.getElementById('tab-confer').classList.contains('active'))document.querySelector('.tab-btn[data-tab="confer"]').click();input.focus();}
    catch(_){state.textContent=isPrivate?'Could not start a private conversation.':'Could not create a conversation.';}
    finally{creatingConversation=false;window.cosHistory.ready=true;controls.forEach(b=>b.disabled=false);}
  }
  document.querySelectorAll('[data-new-conversation]').forEach(button => { button.onclick=()=>startConversation(false); });
  document.getElementById('mc-page').href=location.origin + '/guild-next/guild/build';
  document.getElementById('existing-rooms').href=location.origin + '/guild-next/guild/rooms';
  // ── Private (#510), as the Guildhall's 🔒: the lock in ••• goes Private (a new private chat) or, in one, back on the record
  // (a new chat); the chip above the box says so while the chat showing is private, with its own Exit. A conversation's flag
  // never changes after creation, so nothing here switches the chat that is showing.
  const lock = document.querySelector('[data-cos-private]'), privateChip = document.querySelector('[data-private-chip]');
  const isPrivateNow = () => document.body.dataset.historyPrivate === 'true';
  function paintPrivate() {
    const on = isPrivateNow();
    if (privateChip) privateChip.hidden = !on;
    if (!lock) return;
    lock.setAttribute('aria-pressed', String(on));
    lock.setAttribute('aria-label', on ? 'Exit Private' : 'Go Private');
    lock.title = on ? 'Exit Private: go back on the record (starts a new chat)' : 'Go Private: a new chat that CoS answers and keeps, but nothing from it goes to MC or to memory';
    const words = lock.querySelector('.cos-lock-text'); if (words) words.textContent = on ? 'Exit Private' : 'Private';      // the one word on both twins' menus (#661)
  }
  if (lock) lock.addEventListener('click', () => startConversation(!isPrivateNow()));
  const exitPrivate = document.querySelector('[data-private-exit]');
  if (exitPrivate) exitPrivate.addEventListener('click', () => startConversation(false));
  document.addEventListener('cos:conversation-selected', paintPrivate); paintPrivate();
  document.getElementById('both-open').onclick=async()=>{
    const frame=document.getElementById('mc-both'), button=document.getElementById('both-open'), open=frame.hidden;
    button.disabled=true;
    try {
      if(open) await releaseVoice();
      else { try {frame.contentDocument?.dispatchEvent(new frame.contentWindow.CustomEvent('guild:mic-claim',{detail:{who:'companion-closed'}}));} catch(_){} }
      frame.hidden=!open;document.body.classList.toggle('both-open',open);button.setAttribute('aria-pressed',String(open));
      if(open&&!frame.src)frame.src=location.origin + '/guild-next/guild/companion/cos';
    } catch(_) {state.textContent='Voice has not confirmed it ended. Finish it before opening MC.';}
    finally {button.disabled=false;}
  };
  document.addEventListener('keydown',e=>{if(e.ctrlKey && e.code==='Backquote'){e.preventDefault();document.getElementById('both-open').click();}});
  const files=document.getElementById('cos-files'); document.getElementById('files-sheet-content').append(files); files.open=true;
  document.getElementById('files-open').onclick=()=>{document.getElementById('files-sheet').showModal();loadCosFiles();};
  document.getElementById('popout').onclick=()=>window.open(location.href, '_blank', 'popup,width=1000,height=850');

  // ── Review 06: the conversation list, the slim header, ⋯, and the phone bar. Presentation only: rows select with the
  // same calls as the History sheet; every control below hands its click to the control that already owned it. ──
  const body = document.body, wide = matchMedia('(min-width: 900px)');
  const rows = document.querySelector('[data-conv-list]'), filter = document.querySelector('[data-list-filter]');
  const moreRows = document.querySelector('[data-conv-list-more]'), scrim = document.querySelector('.cos-scrim');
  const local = (key, value) => { try { if (value !== undefined) localStorage.setItem(key, value); return localStorage.getItem(key); } catch (_) { return null; } };
  let conversations = [], listNext = null, listing = null;
  const titleOf = c => { const t = String(c?.title || '').trim(); return !t || t === 'New conversation' ? 'New chat' : t; };
  function showTitle(doc) {
    const text = titleOf(doc) + (doc?.private ? ' · Private' : '');
    for (const el of document.querySelectorAll('[data-conv-title],[data-conv-title-short]')) el.textContent = text;
  }
  // A row's time and its group, the same rule as MC's and Guildhall's lists (chat-sidebar.js, Robert's zone, 12 Nov 2026).
  const when = iso => window.MiniMoiChatSidebar.when(iso);
  const groupOf = iso => window.MiniMoiChatSidebar.group(iso);
  function markCurrent() {
    let found = false;
    for (const b of rows.querySelectorAll('[data-conversation-id]')) { const on = b.dataset.conversationId === cid; found ||= on; b.setAttribute('aria-current', String(on)); }
    if (cid && !found && !filter.value.trim() && !listing && !conversations.some(c => c.conversation_id === cid)) refreshList();   // a chat the list hasn't seen yet
  }
  function paintList() {
    const q = filter.value.trim().toLowerCase(); let group = null; rows.replaceChildren();
    const shown = conversations.filter(c => !q || titleOf(c).toLowerCase().includes(q));
    for (const c of shown) {
      const g = groupOf(c.last_activity_at || c.created_at);
      if (g !== group) { group = g; const h = document.createElement('div'); h.className = 'cos-list-group'; h.textContent = g; rows.append(h); }
      const b = document.createElement('button'); b.type = 'button'; b.className = 'cos-list-row'; b.dataset.conversationId = c.conversation_id;
      const t = document.createElement('span'); t.className = 't'; t.textContent = titleOf(c) + (c.private ? ' · Private' : '');
      const at = when(c.last_activity_at || c.created_at);
      const w = document.createElement('time'); w.className = 'w'; w.textContent = at.label; w.title = at.full; w.dateTime = c.last_activity_at || c.created_at || '';
      const meta = document.createElement('span');
      meta.append(w);
      const label = window.MiniMoiChatSidebar?.activityLabel?.(c.pending_count, c.queued_count);
      if (label) {
        const activity = document.createElement('span');
        activity.dataset.chatActivity = '';
        activity.textContent = label;
        meta.append(activity);
      }
      b.append(t, meta); b.title = t.textContent;
      b.onclick = async () => { try { await select(c.conversation_id, c); activateTab('confer',true); closeDrawer(); } catch (_) { state.textContent = 'Could not open that conversation.'; } };
      rows.append(b);
    }
    if (!shown.length) { const p = document.createElement('p'); p.className = 'cos-list-empty'; p.textContent = q ? 'No chat matches.' : 'No chats yet.'; rows.append(p); }
    moreRows.hidden = !listNext || Boolean(q);
    markCurrent();
  }
  async function loadList(more = false) {
    const d = await api('history/conversations?limit=50' + (more && listNext ? '&cursor=' + encodeURIComponent(listNext) : ''));
    conversations = more ? conversations.concat(d.items) : d.items; listNext = d.next;
    const selected = conversations.find(c => c.conversation_id === cid);
    if (selected) { conversation = selected; showTitle(selected); }
    paintList();
  }
  let listInvalidated = false;
  function refreshList(afterCompletion = false) {
    if (listing) {
      if (afterCompletion === true) listInvalidated = true;
      return listing;
    }
    listing = loadList().catch(() => {}).finally(() => {
      listing = null;
      if (listInvalidated) { listInvalidated = false; return refreshList(); }
    });
    return listing;
  }
  filter.addEventListener('input', paintList);
  moreRows.onclick = () => loadList(true).catch(() => { state.textContent = 'Could not load more conversations.'; });
  // ‹ folds the list to the rail (remembered on this device); ☰ unfolds it, or opens it over the chat when there's no room.
  const sidebar = window.MiniMoiChatSidebar.mount({
    key: 'cos-list-folded', panel: document.querySelector('.cos-list'), rail: document.querySelector('.cos-rail'),
    open: '[data-list-open]', search: '[data-list-search]', fold: '[data-list-fold]', filter,
    scrim, onOpen: refreshList,
    drawer: () => !wide.matches || body.classList.contains('show-cos-board') || body.classList.contains('show-cos-flight'),
    render: ({collapsed, drawerOpen}) => {
      body.dataset.list = collapsed ? 'folded' : 'open';
      if (drawerOpen) body.dataset.drawer = 'open'; else delete body.dataset.drawer;
    }
  });
  function closeDrawer() { sidebar.closeDrawer(); }
  document.querySelectorAll('[data-new-conversation], .tab-btn[data-tab], #cos-home, #cos-resume').forEach(b => b.addEventListener('click', closeDrawer));
  // ⋯ holds History, Side by side and its own window; a choice closes it.
  const moreMenu = document.querySelector('[data-conv-more]');
  moreMenu.querySelector('[data-conv-menu]').addEventListener('click', e => { if (e.target.closest('button')) moreMenu.open = false; });
  document.addEventListener('click', e => { if (moreMenu.open && !moreMenu.contains(e.target)) moreMenu.open = false; });
  document.addEventListener('keydown', e => { if (e.key !== 'Escape') return; if (moreMenu.open) { moreMenu.open = false; moreMenu.querySelector('summary').focus(); } closeDrawer(); });
  // ••• beside ＋: settings for this chat. A choice of Dictate closes it; clicking outside or Escape closes it too.
  const options = document.querySelector('[data-cos-options]');
  if (options) {
    // The notifications row stays open after its buttons, as on Master Craftsman's menu: it says what happened (#787).
    options.querySelector('.cos-options-body').addEventListener('click', e => { if (e.target.closest('button') && !e.target.closest('[data-push-control]')) options.open = false; });
    document.addEventListener('click', e => { if (options.open && !options.contains(e.target)) options.open = false; });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && options.open) { options.open = false; options.querySelector('summary').focus(); } });
  }
  // Files shows only when CoS has files to give; its count follows the list in the Files sheet.
  const filesButton = document.getElementById('files-open'), fileList = document.getElementById('cos-files-list');
  // A list that could not be loaded shows the button with a question mark, as Master Craftsman's panel does (issue 971): it used to hide the button, so a failure looked like "no files".
  const countFiles = () => { const n = fileList.querySelectorAll('a').length, failed = fileList.dataset.failed === '1'; filesButton.hidden = !n && !failed; document.querySelector('[data-files-count]').textContent = failed ? '?' : n ? String(n) : ''; };
  new MutationObserver(countFiles).observe(fileList, {childList:true, subtree:true}); countFiles();
  if (typeof loadCosFiles === 'function') loadCosFiles();
  // MC's face, from the portal's own pictures (like the MC ↗ link itself).
  const face = document.querySelector('[data-mc-face]');
  if (face) { face.onerror = () => document.getElementById('mc-page').classList.add('no-face'); face.src = location.origin + '/static/guild/guild-mc-portrait.jpg'; }
  // On a phone the composer rides the visual viewport, above the keyboard.
  const phoneWidth = matchMedia('(max-width: 639px)');
  if (window.visualViewport) {
    const fit = () => { const root = document.documentElement.style;
      if (phoneWidth.matches) { root.setProperty('--app-h', Math.round(visualViewport.height) + 'px'); if (visualViewport.offsetTop) window.scrollTo(0, 0); }
      else root.removeProperty('--app-h'); };
    visualViewport.addEventListener('resize', fit); visualViewport.addEventListener('scroll', fit); phoneWidth.addEventListener('change', fit); fit();
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshList(); });
  document.addEventListener('cos:voice-ended', () => refreshList());
  refreshList();
  // A link to one conversation (/app/cos/?c=<id>: a phone notification's tap, #787) opens it: it becomes this device's
  // selection first, then this window's. The ?c= leaves the address bar. A reload of this window keeps that chat even
  // when another window on the same device selected a different one. An unknown or malformed id changes nothing.
  function authoritative(doc, id) {
    return Boolean(doc && doc.conversation_id === id && typeof doc.private === 'boolean' && typeof doc.read_only === 'boolean');
  }
  async function conversationForWindow(windowId, selected) {
    // GET selection and list rows carry private/read_only. GET turns does not; readable
    // turns are not authority to enable voice. No product GET-by-id.
    if (authoritative(selected && selected.conversation, windowId) && selected.conversation_id === windowId)
      return selected.conversation;
    await refreshList();
    let found = conversations.find(c => c.conversation_id === windowId);
    let guard = 0;
    while (!found && listNext && guard++ < 32) {
      const prev = listNext;
      await loadList(true);
      found = conversations.find(c => c.conversation_id === windowId);
      if (listNext === prev) break;
    }
    if (authoritative(found, windowId)) return found;
    throw new Error('missing_authority');
  }
  async function openLinked(){
    let url; try { url = new URL(location.href); } catch (_) { return; }
    const wanted = url.searchParams.get('c'); if (wanted === null) return;
    url.searchParams.delete('c'); try { history.replaceState(history.state, '', url.pathname + url.search + url.hash); } catch (_) {}
    if (!/^cosc-[0-9a-f]{12,32}$|^cos-before-1-2$/.test(wanted)) return;
    try { await api('history/selection', {device, conversation_id:wanted}); storage('cos-window-selection', wanted); }
    catch (_) { state.textContent = 'That conversation could not be opened.'; const err = new Error('linked_unavailable'); err.linked = true; throw err; }
  }
  (async()=>{try{await openLinked();const d=await api('history/selection?device='+encodeURIComponent(device)); voiceConversation=d.voice_conversation_id; let id=d.conversation_id, doc=d.conversation, keepDevice=false; const windowId=storage('cos-window-selection'); if(windowId){ try { doc = await conversationForWindow(windowId, d); id = windowId; keepDevice = true; } catch(_) { state.textContent='That conversation could not be opened.'; return; } } if(!id){ state.textContent='History is unavailable. Nothing will be sent until it returns.'; return; } await select(id,doc,{internal:true, keepDevice});window.cosHistory.ready=true;document.dispatchEvent(new CustomEvent('cos:history-ready'));}catch(err){ if(err && err.linked) return; const windowId=storage('cos-window-selection'); if(windowId){ try { const doc=await conversationForWindow(windowId,{}); await select(windowId,doc,{internal:true, keepDevice:true}); window.cosHistory.ready=true; document.dispatchEvent(new CustomEvent('cos:history-ready')); return; } catch(_) { state.textContent='That conversation could not be opened.'; return; } } state.textContent='History is unavailable. Nothing will be sent until it returns.';}})();
  document.addEventListener('cos:turn-completed', event => {
    const id = event.detail?.id;
    if (id && conversations.some(c => c.conversation_id === id && (c.pending_count || c.queued_count))) refreshList(true);
    if (!id || id === cid) reload().catch(() => {});
  });
  setInterval(()=>{if(!document.hidden)reload().catch(()=>{state.textContent='History could not be refreshed.';});},5000);
})();
// ── One voice at a time beside MC (FF-04, #526). With MC open in #mc-both both pages have a microphone. MC's pane posts a
// claim when its Voice or Dictate starts: CoS's voice and dictation end here (cos:companion-mic-claim, handled by the
// Confer script). CoS's voice or dictation starting calls window.cosClaimMic, which posts a claim into the pane: MC's
// Voice and Dictate end there. Only the pane's own window at this page's origin is heard, a claim goes only to this
// origin, and it carries nothing but its type. A pane never loaded is not told (it has no microphone open).
(() => {
  const CLAIM = 'minimoi:mic-claim', origin = location.origin, frame = document.getElementById('mc-both');
  if (!frame || !origin || origin === 'null') return;
  window.addEventListener('message', (e) => {
    if (e.origin !== origin || !e.source || e.source !== frame.contentWindow) return;
    if (!e.data || typeof e.data !== 'object' || e.data.type !== CLAIM) return;
    document.dispatchEvent(new CustomEvent('cos:companion-mic-claim'));
  });
  window.cosClaimMic = () => {
    if (!frame.getAttribute('src')) return;
    try { frame.contentWindow?.postMessage({ type: CLAIM }, origin); } catch (_) { /* the pane is going away: nothing to stop */ }
  };
})();
