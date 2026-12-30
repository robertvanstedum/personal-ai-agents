```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       HANDOFF_CODEX_TO_CLAUDE_CODE_PARTNER_VOICE_AND_MEIN_DEUTSCH_v1.1_2026-12-30.md (v1.1), partner voice and Mein Deutsch
Purpose:      Five voice defects found by reading the code are fixed the same way on Mein Deutsch, Meu Português, Master Craftsman and Chief of Staff, so a call ends when it is ended and the page says what happened
Departs:      Nothing
Supersedes:   None
Status:       built, tested on stand-ins only, not run against a provider · Claude Code · 30 December 2026
```

# Voice: five defects

All five were real. Line numbers are those before the change (commit `85411f231`). "Controller" is
`core/realtime_voice/static/realtime-voice-controller.js`; the adapters are beside it in `adapters/`.

| # | Defect | Evidence |
| --- | --- | --- |
| 1 | Grok could be opened with `?model=unknown` | `providers/xai_voice.py` 96-102 returned the model the token answer named, or "unknown"; `xai-websocket-adapter.js` 69 put it in the address |
| 2 | End while connecting could leave a call or the microphone open | controller 1096 and 375: only the direct call stopped a start in flight. German, Portuguese and Master Craftsman's walk did not |
| 3 | "Reconnecting" never reconnected | controller 1134-1161: the first error set the state and nothing else; the second ended the call |
| 4 | Grok: a reply spoken over could be heard again | `xai-websocket-adapter.js` 252-261, 353-386: only sound already queued was stopped |
| 5 | A stale Voice choice gave a general sentence | `bootstrap.py` 240-242 answers 409; `startRefusal` in `direct-voice-session.js` had no words for it |

## What changed

**1. Two model names.** The server returns `requested_model`, always a real id, and `served_model`, which is what the provider
named or "unknown". The browser connects with the first. The log and the session's result keep the second. The single
`model` field is gone from conversation sessions. OpenAI has the same two fields; its secret is already bound to the model.

**2. End works at every point.** Every End now cancels the start in progress. The adapters check for it after each wait. Late
reports from a transport are dropped after the end, so a call is finalized once. Two related faults were fixed:

- Closing a Grok connection that was still opening reported an error, and the call was finalized twice.
- Master Craftsman's walk, ended while it was starting, went on behind a page that showed it as ended.

The two language pages also end the call when the page is left.

**3. A provider error ends the call.** The "reconnecting" state is removed. The transport and microphone are released, what was
said is kept, and the page says why. The clean end was chosen because the shared controller had no reconnect to
share: its flag only counted errors. Master Craftsman's walk already starts a new call when one drops, after the old one is
closed. It now does so after the first provider error, so its "Line dropped. Reconnecting…" is true.

One case does not end the call: OpenAI could not transcribe one utterance. A cough must not end a lesson. The language pages
say the last words were not taken down. Notices that a healthy session also gets still change nothing.

**4. Nothing of an interrupted reply is played.** The adapter remembers which replies were spoken over and drops their later
sound. It sends Grok no cancel event: nothing in this repository shows that Grok's protocol has one. The file's header said it
did, and is corrected.

**5. The stale choice is named.** The refusal's code is now `voice_changed`. It needs its own code because other refusals also
answer 409, such as Private. The page says "Your voice setting changed in another tab. The menu has been refreshed; start
again." The shared menu reads the saved choice again, for both partners.

New cache key for the changed files: `20261230-voice1`.

## What to check on staging

Use short calls. "Both" means once with OpenAI and once with Grok.

| Check | Mein Deutsch | Meu Português | Master Craftsman | Chief of Staff |
| --- | --- | --- | --- | --- |
| Start a Grok call. In the browser's network list the address has `model=grok-voice-latest` | yes | yes | direct call only | yes |
| The server log line `outcome=started` names a model or "unknown" | yes | yes | direct call only | yes |
| Press End while the browser asks for the microphone, then allow it. The microphone light goes off and the page stays ended | both | both | both; walk: OpenAI | both |
| Press End just after Start. No voice is heard later | both | both | both; walk: OpenAI | both |
| Talk over a long Grok reply. It stops, no more of it is heard, and the next reply is | yes | yes | direct call only | yes |
| Open two tabs. Change Voice in one and start a call in the other. The sentence above appears, the menu shows the new Voice, and the next start works | no saved Voice | no saved Voice | direct call only | yes |

On the direct calls, End while connecting waits for the connection, for at most 15 seconds, as before.

A provider error is hard to cause on purpose. If one happens, expect:

- **Mein Deutsch:** "Fehler beim Anbieter: … Das Gespräch wurde beendet und wird nicht neu verbunden.", then the transcript line.
- **Meu Português:** "Erro do provedor: … A conversa foi encerrada e não será reconectada.", then the transcript line.
- **Master Craftsman and Chief of Staff, direct call:** "The voice provider reported a problem.", then the usual ended line.
- **Master Craftsman, walk:** "Line dropped. Reconnecting…", then a new call in the same conversation.

## Not verified

- Nothing has run against OpenAI or Grok, on a real browser, or on a phone.
- Whether Grok refuses or accepts `model=unknown` is not known. The address was wrong either way.
- Whether Grok stops generating when spoken over is not known. If it does not, the unheard rest may still be billed. If a noise
  is taken for speech, the rest of that reply is not heard.
- If End falls while OpenAI is answering the connection request, OpenAI may already have created a session. The browser has
  closed its side and cannot end that session itself.
- How often OpenAI and Grok report errors in calls that would have gone on is not known. Such a call now ends at the first one.

## Tests

`tests/realtime_voice/test_voice_defects.mjs` and `.py` cover all five on the real controller, adapters, session module and
menu, with a stand-in browser. The walk's cases are in `tests/mc_voice_direct_host.mjs` and
`tests/realtime_voice/test_walk_rejoin.mjs`.
