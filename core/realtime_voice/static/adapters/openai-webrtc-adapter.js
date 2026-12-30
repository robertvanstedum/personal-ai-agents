/**
 * openai-webrtc-adapter.js — OpenAI Realtime API browser client (WebRTC).
 *
 * Approved architecture: browser connects to OpenAI directly via WebRTC
 * using an ephemeral client secret minted server-side. This adapter never
 * sees the long-lived OPENAI_API_KEY.
 *
 * API shape verified 2026-07-24 against
 * https://developers.openai.com/api/docs/guides/realtime-webrtc,
 * https://developers.openai.com/api/docs/guides/realtime-conversations.
 *
 * Implements the shared adapter contract (build spec Section 5):
 *   prepareSession(config) / connect(credentials) / start() / mute() /
 *   unmute() / end(reason)
 * and emits normalized events via the `on(eventName, handler)` method:
 *   connected, speech_started, speech_stopped, assistant_started,
 *   assistant_stopped, input_transcript, output_transcript, interrupted,
 *   usage, recoverable_error, fatal_error, closed
 */
// The owner's walk tests, 4 Dec 2026: a network change (home Wi-Fi to cellular) broke the call with nothing said, and the
// page went on as if it were live ("You seem completely gone"). A connection that fails, or stays disconnected this long,
// is reported as closed, so the controller ends the call visibly and what was said is kept.
const CONNECTION_GRACE_MS = 6000;

// #799, the owner's screen-sleep test (5 Dec 2026): the call stayed "connected" for 11 minutes while nothing was heard either
// way, and the page went on as if it were live. Three watches run while the call is open, sampled every HEALTH_EVERY_MS:
// - the line: nothing in on the connection for STALL_MS (no bytes, and no answer to the connection's own consent checks),
//   or no audio packets out. Silence is not a stall: a quiet owner's microphone still sends audio, and the far end still
//   sends its reports and answers its checks, so any length of nobody talking goes on (the controller's quiet check, not
//   this, decides when a long quiet ends a call);
// - the microphone: muted or ended by the phone (a locked screen, a phone call, Siri). It is asked for again when the page
//   is shown; still not back after MIC_LOST_MS (a minute, the owner's rule) the line is reported lost;
// - the call's audio: paused by the phone, played again when the page is shown.
// A lost line is reported like connection_lost, so the walk reconnects and the direct page ends visibly. Each change is
// also a "diagnostic" event (state, never content), which a host page may send to its server's log.
const HEALTH_EVERY_MS = 2000;
const STALL_MS = 15000;
const MIC_LOST_MS = 60000;
const MIC_RETRY_MS = 10000;

export class OpenAIWebRTCAdapter {
  constructor() {
    this._listeners = {};
    this._pc = null;
    this._dc = null;
    this._micStream = null;
    this._remoteAudioEl = null;
    this._muted = false;
    this._audible = new Set();       // responses whose audio the provider says is playing (output_audio_buffer.started)
    this._ended = new Set();         // responses whose response.done was seen (LV1: OpenAI may send a second one)
    this._played = new Set();        // responses whose playback end was reported: each once (LV1)
  }

  on(eventName, handler) {
    (this._listeners[eventName] ||= []).push(handler);
  }

  _emit(eventName, payload) {
    for (const handler of this._listeners[eventName] || []) handler(payload);
  }

  prepareSession(config) {
    // WebRTC's SDP offer/answer + data channel doesn't need a separate
    // "prepare" step the way a WebSocket session.update message does --
    // this adapter's config (voice/turn_detection/instructions) was
    // already applied server-side when the ephemeral credential was
    // minted (core/realtime_voice/providers/openai_realtime.py). Kept as
    // a no-op for contract symmetry with the xAI adapter.
    this._config = config;
  }

  async connect(credentials) {
    // credentials: {client_secret} from the bootstrap response; the secret is already bound to the model asked for.
    // isCurrent, from the controller: false once the call has ended. Asked after every wait below, so a start that was
    // ended releases the microphone and opens nothing.
    const current = () => !credentials.isCurrent || credentials.isCurrent();
    this._remoteAudioEl = document.createElement("audio");
    this._remoteAudioEl.autoplay = true;

    this._pc = new RTCPeerConnection();
    this._pc.addEventListener?.("connectionstatechange", () => this._watchConnection());
    this._pc.addEventListener?.("connectionstatechange", () => this._health());
    this._pc.addEventListener?.("iceconnectionstatechange", () => this._diag("ice", { state: this._pc?.iceConnectionState }));
    this._pc.ontrack = (event) => {
      this._remoteAudioEl.srcObject = event.streams[0];
      this.measure?.speaker(event.streams[0]);         // it only listens (realtime-measure.js); MC and CoS set none
      this._watchAudio();
      this._remoteAudioEl.addEventListener("playing", () => {
        this._emit("playback_started", {});
      }, { once: true });
    };

    try {
      this._micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      this._emit("fatal_error", { reason: "microphone_denied", detail: String(err) });
      return;
    }
    if (!current()) {
      for (const track of this._micStream.getTracks()) track.stop();
      return;
    }
    for (const track of this._micStream.getAudioTracks()) {
      this._pc.addTrack(track, this._micStream);
    }
    this._watchMic();
    this.measure?.microphone(this._micStream);

    this._dc = this._pc.createDataChannel("oai-events");
    this._dc.addEventListener("message", (event) => this._handleServerEvent(JSON.parse(event.data)));
    this._dc.addEventListener("open", () => this._emit("connected", { provider: "openai" }));

    const offer = await this._pc.createOffer();
    await this._pc.setLocalDescription(offer);
    if (!current()) return;

    let resp;
    try {
      // The ephemeral credential is already bound to the configured session
      // and model. The GA WebRTC contract accepts the SDP at this URL without
      // a model query parameter.
      if (credentials.exchangeSdp) {
        const answer = await credentials.exchangeSdp(offer.sdp);
        this._emit("session_identity", {session_id: answer.session_id});
        if (!current()) {
          this.end("stale_connection");
          return;
        }
        await this._pc.setRemoteDescription({type: "answer", sdp: answer.sdp});
        return;
      }
      resp = await fetch(
        "https://api.openai.com/v1/realtime/calls",
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${credentials.client_secret}`,
            "Content-Type": "application/sdp",
          },
          body: offer.sdp,
        }
      );
    } catch (err) {
      // The managed controller owns the fixed allowlisted admission message.
      // Do not erase that refusal with a generic transport fatal event first.
      if (credentials.exchangeSdp && err?.managedAdmissionRefused === true) throw err;
      this._emit("fatal_error", { reason: "network", detail: String(err) });
      return;
    }
    if (!current()) return;
    if (!resp.ok) {
      this._emit("fatal_error", { reason: "provider_rejected", detail: `HTTP ${resp.status}` });
      return;
    }
    const answerSdp = await resp.text();
    if (!current()) return;
    await this._pc.setRemoteDescription({ type: "answer", sdp: answerSdp });
  }

  start() {
    // The realtime session begins as soon as the data channel opens and
    // audio flows -- there is no separate "start" call for OpenAI's
    // WebRTC transport. Kept for adapter contract symmetry.
  }

  mute() {
    this._muted = true;
    for (const track of this._micStream?.getAudioTracks() || []) track.enabled = false;
  }

  unmute() {
    this._muted = false;
    for (const track of this._micStream?.getAudioTracks() || []) track.enabled = true;
  }

  stopCapture() {
    for (const track of this._micStream?.getAudioTracks() || []) track.stop();
    // Stop local capture/playback immediately, retaining the transport until
    // the server has attempted its single provider hangup.
    this._remoteAudioEl?.pause?.();
  }

  // A lost connection (failed, or disconnected past the grace) ends the transport and says so once. After end() the
  // connection reads "closed" and no state change is reported, so nothing here runs twice.
  _watchConnection() {
    const pc = this._pc;
    clearTimeout(this._lostTimer);
    this._lostTimer = null;
    if (!pc || this._lost) return;
    if (pc.connectionState === "failed") this._connectionLost();
    else if (pc.connectionState === "disconnected") {
      this._lostTimer = setTimeout(() => { if (this._pc === pc && pc.connectionState === "disconnected") this._connectionLost(); },
        CONNECTION_GRACE_MS);
    }
  }

  _connectionLost() {
    if (this._lost) return;
    this._lost = true;
    this.stopCapture();
    this._dc?.close();
    this._pc?.close();
    this._emit("closed", { reason: "connection_lost" });
  }

  // #799: the three watches (see HEALTH_EVERY_MS). They start when the connection first reads "connected" and stop by
  // themselves once the transport is closed or reported lost; nothing here closes anything except through _connectionLost.
  _diag(kind, detail = {}) {
    if (this._lost || this._pc?.connectionState === "closed") return;
    try { this._emit("diagnostic", { kind, ...detail, at: Date.now() }); } catch (_) { /* a host's sink never breaks the call */ }
  }

  _health() {
    const pc = this._pc;
    if (!pc) return;
    this._diag("connection", { state: pc.connectionState });
    if (pc.connectionState !== "connected" || this._healthTimer || typeof pc.getStats !== "function") return;
    const now = Date.now();
    this._line = { inBytes: -1, outPackets: -1, inAt: now, outAt: now, sampledAt: now, stalled: null };
    this._onVisible = () => {
      this._diag("visibility", { state: document.visibilityState });
      if (document.visibilityState === "visible") { this._recoverMic(); this._resumeAudio(); }
    };
    document.addEventListener?.("visibilitychange", this._onVisible);
    this._healthTimer = setInterval(() => this._sample(pc), HEALTH_EVERY_MS);
  }

  _stopHealth() {
    clearInterval(this._healthTimer);
    this._healthTimer = null;
    if (this._onVisible) document.removeEventListener?.("visibilitychange", this._onVisible);
    this._onVisible = null;
  }

  async _sample(pc) {
    if (this._pc !== pc || this._lost || pc.connectionState === "closed") { this._stopHealth(); return; }
    let inBytes = 0, outPackets = 0, transport = false;
    try {
      const report = await pc.getStats();
      report.forEach((r) => {
        if (r.type === "transport") { transport = true; inBytes += Number(r.bytesReceived) || 0; }
        if (r.type === "outbound-rtp" && (r.kind || r.mediaType) === "audio") outPackets += Number(r.packetsSent) || 0;
      });
      // The pair in use: its bytes where the browser gives no transport entry, and always its consent checks (the far
      // end answers every few seconds while the line is up, talking or not), so a quiet line never reads as dead.
      report.forEach((r) => {
        if (r.type !== "candidate-pair" || !(r.nominated || r.selected) || r.state !== "succeeded") return;
        if (!transport) inBytes += Number(r.bytesReceived) || 0;
        inBytes += (Number(r.responsesReceived) || 0) + (Number(r.requestsReceived) || 0);
      });
    } catch (_) { return; }
    if (this._pc !== pc || this._lost) return;
    const now = Date.now(), line = this._line;
    // A gap well past the sampling interval means the page was suspended (a locked phone): the counters are read afresh,
    // and the stall clock starts again from now rather than from before the gap.
    if (now - line.sampledAt > 3 * HEALTH_EVERY_MS) { line.inAt = now; line.outAt = now; }
    line.sampledAt = now;
    if (inBytes !== line.inBytes) { line.inBytes = inBytes; line.inAt = now; }
    if (outPackets !== line.outPackets) { line.outPackets = outPackets; line.outAt = now; }
    // While the phone holds the microphone, no audio goes out and that is the microphone's watch (a minute), not a stall.
    if (this._micDownSince) line.outAt = now;
    const stalled = now - line.inAt >= STALL_MS ? "in" : now - line.outAt >= STALL_MS ? "out" : null;
    if (stalled !== line.stalled) { line.stalled = stalled; if (stalled) this._diag("stall", { direction: stalled }); }
    if (stalled) { this._lose(`stall_${stalled}`); return; }
    const mic = this._micDownSince;
    if (mic && now - mic >= MIC_LOST_MS) { this._lose("microphone"); return; }
    if (typeof document !== "undefined" && document.visibilityState === "visible") {
      if (mic) this._recoverMic();
      if (this._remoteAudioEl?.paused && this._audioPausedByPhone) this._resumeAudio();
    }
  }

  _lose(why) {
    this._diag("lost", { why });
    this._stopHealth();
    this._connectionLost();
  }

  _watchMic() {
    for (const track of this._micStream?.getAudioTracks() || []) {
      if (track._watched799) continue;
      track._watched799 = true;
      const changed = (what) => {
        if (track !== this._micStream?.getAudioTracks()[0]) return;   // a replaced track's last word is not news
        this._diag("mic", { state: what });
        const down = track.muted || track.readyState === "ended";
        if (down && !this._micDownSince) this._micDownSince = Date.now();
        if (!down) this._micDownSince = null;
        if (down && typeof document !== "undefined" && document.visibilityState === "visible") this._recoverMic();
      };
      track.addEventListener?.("mute", () => changed("muted"));
      track.addEventListener?.("unmute", () => changed("unmuted"));
      track.addEventListener?.("ended", () => changed("ended"));
    }
  }

  // The phone took the microphone (WebKit mutes or ends a capture it interrupts, and may not give it back): ask for it
  // again and put the new track on the same sender, at most once every MIC_RETRY_MS. Mute (the page's) carries over.
  async _recoverMic() {
    const old = this._micStream?.getAudioTracks()[0];
    if (!old || !(old.muted || old.readyState === "ended") || this._lost || !this._pc) return;
    const now = Date.now();
    if (this._micTriedAt && now - this._micTriedAt < MIC_RETRY_MS) return;
    this._micTriedAt = now;
    const sender = this._pc.getSenders?.().find((s) => s.track === old || s.track?.kind === "audio");
    let stream = null;
    try {
      if (!sender || typeof sender.replaceTrack !== "function") throw new Error("no sender");
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const track = stream.getAudioTracks()[0];
      if (this._lost || !this._pc) { for (const t of stream.getTracks()) t.stop(); return; }
      track.enabled = !this._muted;
      await sender.replaceTrack(track);
      this._micStream = stream;
      try { old.stop(); } catch (_) { /* already ended */ }
      this._micDownSince = (track.muted || track.readyState === "ended") ? this._micDownSince : null;
      this._watchMic();
      this.measure?.microphone(stream);
      this._diag("mic", { state: "recovered" });
    } catch (err) {
      if (stream) for (const t of stream.getTracks()) t.stop();
      this._diag("mic", { state: "recover_failed", error: String(err?.name || err).slice(0, 60) });
    }
  }

  _watchAudio() {
    const el = this._remoteAudioEl;
    if (!el || el._watched799) return;
    el._watched799 = true;
    el.addEventListener?.("pause", () => {
      if (this._lost || this._pc?.connectionState === "closed") return;
      this._audioPausedByPhone = true;
      this._diag("audio", { state: "paused" });
    });
    el.addEventListener?.("playing", () => {
      if (!this._audioPausedByPhone) return;
      this._audioPausedByPhone = false;
      this._diag("audio", { state: "playing" });
    });
  }

  _resumeAudio() {
    const el = this._remoteAudioEl;
    if (!el || !el.paused || !this._audioPausedByPhone || this._lost) return;
    try {
      Promise.resolve(el.play?.()).catch((err) => this._diag("audio", { state: "resume_failed", error: String(err?.name || err).slice(0, 60) }));
    } catch (err) { this._diag("audio", { state: "resume_failed", error: String(err?.name || err).slice(0, 60) }); }
  }

  // Whether nothing of this call is left on this side: no live microphone track and a closed connection. A lesson starts
  // its next call only then.
  released() {
    const live = (this._micStream?.getTracks() || []).some((track) => track.readyState === "live");
    return !live && (!this._pc || this._pc.connectionState === "closed" || this._pc.signalingState === "closed");
  }

  end(reason) {
    this.stopCapture();
    this._dc?.close();
    this._pc?.close();
    this._emit("closed", { reason });
  }

  // A line for the model to see, with no response asked for. Only the direct page's typed-during-a-call note uses it.
  addContextItem(text) {
    this._dc?.send(JSON.stringify({
      type: "conversation.item.create",
      item: { type: "message", role: "system", content: [{ type: "input_text", text }] },
    }));
  }

  sendContinuationInstruction(text, tag, role) {
    // Text-only continuation (Section 9's idle re-engagement) -- per
    // OpenAI docs: conversation.item.create with input_text, then
    // response.create with output_modalities restricted appropriately.
    // role "system": the direct page's own lines (the controller's _instruct where the page creates every response; the
    // v3 live check, fault 1). Any other value, or none, is "user", the bytes as before (German and Portuguese).
    this._dc?.send(JSON.stringify({
      type: "conversation.item.create",
      item: { type: "message", role: role === "system" ? "system" : "user", content: [{ type: "input_text", text }] },
    }));
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

  // Spec 165 §5.1 as amended (C2 by construction): the page's own response for a committed item of his, tagged. Only a host
  // that creates every response calls it (the session's turn detection has create_response false); German never does.
  createResponse(tag) {
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

  // Spec 165 §5.1 (C2 by construction; review B S3): a function output that asks for no response, for a call that may not
  // act. Only a host that creates every response calls it; German never does.
  sendFunctionOutput(callId, output) {
    this._dc?.send(JSON.stringify(_functionOutput(callId, output)));
  }

  sendFunctionResult(callId, output, tag) {
    this._dc?.send(JSON.stringify({
      type: "conversation.item.create",
      item: {
        type: "function_call_output",
        call_id: callId,
        output: typeof output === "string" ? output : JSON.stringify(output),
      },
    }));
    this._dc?.send(JSON.stringify(_responseCreate(tag)));
  }

  _handleServerEvent(event) {
    switch (event.type) {
      case "input_audio_buffer.speech_started":
        // Spec 165 §5.1 (review W M1): the item this speech will be committed as, when the provider names it.
        this._emit("speech_started", { item_id: event.item_id || null });
        break;
      case "input_audio_buffer.speech_stopped":
        this._emit("speech_stopped", {});
        break;
      case "response.output_audio_transcript.delta":
        this._emit("output_transcript", {
          item_id: event.item_id, text: event.delta, is_delta: true, completed: false,
          provider_event_id: event.event_id,
        });
        break;
      case "response.output_audio_transcript.done":
        this._emit("output_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false, completed: true,
          provider_event_id: event.event_id,
        });
        break;
      case "conversation.item.input_audio_transcription.completed":
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.transcript, is_delta: false, completed: true,
          provider_event_id: event.event_id,
          ...(Array.isArray(event.logprobs) ? { logprobs: event.logprobs } : {}),
        });
        break;
      case "conversation.item.input_audio_transcription.delta":
        this._emit("input_transcript", {
          item_id: event.item_id, text: event.delta, is_delta: true, completed: false,
          provider_event_id: event.event_id,
        });
        break;
      case "conversation.item.input_audio_transcription.failed":
        this._emit("recoverable_error", {
          reason: "input_transcription_failed",
          detail: event.error?.message || event.error?.code || "Input transcription failed",
        });
        break;
      case "response.cancelled":
        this._emit("interrupted", {});
        break;
      // Spec 165 §5.3: response_started on response.created; playback_drained {response_id, outcome} when the provider says
      // that response's audio buffer stopped (outcome drained: played out) or was cleared (cleared: barge-in), or at
      // response.done when it had no audio (no_audio, or cancelled when the provider cancelled it) (v0.3, G3).
      // That output_audio_buffer.stopped means audible playback has drained in the browser is not verified against the
      // provider. Nothing listens unless a host passes onPlaybackDrained; German and Portuguese do not.
      case "response.created":
        this._emit("response_started", { response_id: event.response?.id || null, tag: event.response?.metadata?.minimoi_tag || null });
        break;
      // Spec 165 §5.1: the owner input item a response answers is the one committed before it starts.
      case "input_audio_buffer.committed":
        this._emit("input_item", { item_id: event.item_id || null });
        break;
      case "output_audio_buffer.started":
        this._audible.add(event.response_id || null);
        // The v3 fix round (review M2): the response's first audio, for a host that counts a question from it. Nothing
        // listens unless a host passes onAudioStarted to the controller; German and Portuguese do not.
        this._emit("audio_started", { response_id: event.response_id || null });
        break;
      case "output_audio_buffer.stopped":
      case "output_audio_buffer.cleared":
        for (const id of event.response_id ? [event.response_id] : [...this._audible]) {
          this._audible.delete(id);
          if (this._played.has(id)) continue;
          this._played.add(id);
          this._emit("playback_drained", { response_id: id, outcome: event.type === "output_audio_buffer.cleared" ? "cleared" : "drained" });
        }
        break;
      case "response.done":
        // Spec 165 §5.1 (C2 by construction): the response's end and how it ended, before its function calls are passed on.
        this._emit("response_done", { response_id: event.response?.id || null, status: event.response?.status || null });
        for (const item of event.response?.output || []) {
          if (item.type === "function_call") {
            this._emit("function_call", {
              call_id: item.call_id,
              name: item.name,
              arguments: item.arguments,
              response_id: event.response?.id || null,
            });
          }
        }
        // LV1 (live probes): a second response.done for a reply already done, cancelled (turn_detected), comes when he speaks
        // while its audio still plays: its playback was cut there (barged_in), unless its end was already reported.
        {
          const id = event.response?.id || null;
          if (!this._played.has(id) && this._ended.has(id) && event.response?.status === "cancelled") {
            this._played.add(id);
            this._emit("playback_drained", { response_id: id, outcome: "barged_in" });
          } else if (!this._played.has(id) && !this._ended.has(id) && !this._audible.has(id) && !_hasAudio(event.response)) {
            this._played.add(id);
            this._emit("playback_drained", { response_id: id, outcome: event.response?.status === "cancelled" ? "cancelled" : "no_audio" });
          }
          this._ended.add(id);
        }
        this._emit("assistant_stopped", { usage: event.response?.usage });
        if (event.response?.usage) this._emit("usage", event.response.usage);
        break;
      case "error":
        this._emit("recoverable_error", { detail: event.error });
        break;
      default:
        break;
    }
  }
}

// A host that tracks its responses (Spec 165 §5.1, §5.3; review FR N3, V R2-M1) tags each one it asks for in the response's
// metadata, and response.created reports the tag back. Untagged, the bytes are as before.
function _responseCreate(tag) {
  return tag ? { type: "response.create", response: { metadata: { minimoi_tag: tag } } } : { type: "response.create" };
}

// A function call's output item (the bytes sendFunctionResult has always sent first).
function _functionOutput(callId, output) {
  return { type: "conversation.item.create",
    item: { type: "function_call_output", call_id: callId, output: typeof output === "string" ? output : JSON.stringify(output) } };
}

// Whether a finished response carried audio (its output has an audio content part): its drain is then the provider's
// output_audio_buffer.stopped, not its end.
function _hasAudio(response) {
  return (response?.output || []).some((item) => (item?.content || []).some((part) => ["audio", "output_audio"].includes(part?.type)));
}
