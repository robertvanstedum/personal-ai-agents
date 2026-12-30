```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       HANDOFF_CODEX_TO_CLAUDE_CODE_PARTNER_VOICE_AND_MEIN_DEUTSCH_v1.1_2026-12-30.md (v1.1), realtime model switching and response times on Mein Deutsch and Meu Português
Purpose:      A learner picks the exact realtime model of a spoken lesson, moves to another and back without losing the lesson, and gets one review; and the owner can compare models on response time measured the same way for both providers
Departs:      From "a session is one call": a lesson may now be several calls, one after another
Supersedes:   None
Status:       built, tested on stand-ins only, not run against a provider or on a phone · Claude Code · 30 December 2026
```

# Realtime lessons: choose, switch and compare the model

**Intent.** The page let the learner choose a provider, never saw which model that meant, and ended the lesson to change
it. It has worked when a lesson goes from model A to B and back to A, the page names the model that is really connected,
one review covers everything that was said, and a comparison gives times that mean the same for both providers.

A realtime call is bound to its model when it starts. **A switch is therefore always a new call.** The page says so.

## For the learner

| | Mein Deutsch | Meu Português |
| --- | --- | --- |
| Choose the model | **Modell** | **Modelo** |
| Move to it during the lesson | **Am Ende dieses Beitrags wechseln** | **Trocar no fim desta fala** |
| Change your mind while it waits | **Wechsel abbrechen** | **Cancelar troca** |
| After a switch that did not work | **Mit … fortsetzen** | **Continuar com …** |
| Compare models | **Modelle vergleichen: ohne Auswertung und ohne Eintrag im Verlauf** | **Comparar modelos: sem análise e sem registro no histórico** |

- Each choice names provider and exact model, for example "OpenAI Realtime · gpt-realtime-2.1". This browser remembers it.
- Choosing during a lesson changes nothing yet. The button appears, and one press is enough. The switch happens once
  nobody is speaking. The line below always says which model is active now, and names a new one as active only when it is
  connected.
- The transcript goes on, the tutor is told the last turns, and at the end there is one card and one **Analysieren** or
  **Analisar**.
- If the new model does not start, nothing is lost. The page says what happened and offers the last model that worked.
  Any other can be chosen too, or the lesson ended.
- The time limit (a warning at 20 minutes, the end at 30) is for the whole lesson.
- In a comparison every model starts the exercise from the beginning. There is no transcript, review, history entry or
  practice round, and nothing already on the page is cleared. After each model the page shows its times and asks, if you
  like, for 1 to 5 on naturalness and on response speed.

## What is built

| Part | Where |
| --- | --- |
| The list of models, and the host's additions | `core/realtime_voice/capabilities.py` |
| The start takes `model` and `prior_turns`, both checked before anything is minted | `core/realtime_voice/bootstrap.py`, `prompt_builder.py`, `providers/` |
| One lesson over several calls | `core/realtime_voice/static/realtime-lesson.js` |
| The select, the buttons, the numbers on the page | `core/realtime_voice/static/realtime-lesson-view.js`, and each page's own words |
| Measuring in the browser | `core/realtime_voice/static/realtime-measure.js` |
| Checking and keeping the numbers | `core/realtime_voice/measurements.py` |
| The report | `scripts/voice/realtime_comparison_report.py` |

Master Craftsman and Chief of Staff share the controller and adapters and pass none of the new options. Their start
ignores both new fields, they measure nothing, and their pages change only in the cache key (`20261230-lesson1`).

## The settings

- `VOICE_REALTIME_MODELS_EXTRA`: more models for one host, as `provider:model-id:Label`, comma separated. The code holds
  only the two ids this repository has used, `gpt-realtime-2.1` and `grok-voice-latest`. **Add an id only after checking it
  against the provider's current list and price.** An entry of the wrong shape is ignored and named in the log by position.
  An id that does not exist passes this check and fails at the start, where the page says so.
- `VOICE_REALTIME_MEASURE`: `compare` (the default) reads sound levels in comparison runs only, and keeps start times and
  counts for lessons. `all` reads levels in lessons too. `off` measures nothing and offers no comparison.

Both are read by the German and Portuguese servers from their environment, so a change needs a restart of those two.

## The sequence of a switch

German, A to B and back to A, as built. Portuguese is the same code.

```mermaid
sequenceDiagram
    participant L as Learner
    participant P as Page and RealtimeLesson
    participant A as Call 1, model A
    participant S as German server
    participant B as Call 2, model B
    L->>P: Start, model A
    P->>S: bootstrap {model A}
    S-->>P: credential, requested_model, served_model
    P->>A: connect
    A-->>P: active, page shows "Aktiv: A"
    L->>P: choose B, press "Am Ende dieses Beitrags wechseln"
    Note over P,A: wait: nobody speaks, no reply is owed, the last words are transcribed
    P->>A: end (model_switch)
    A-->>P: turns of call 1, kept in the lesson
    P->>A: released? microphone stopped, connection closed
    A-->>P: yes (after 8 s without it: stop and say so)
    P->>S: bootstrap {model B, prior_turns}
    S-->>P: credential
    P->>B: connect, "go on, do not greet"
    B-->>P: active, page shows "Aktiv: B"
    Note over L,B: back to A: the same steps, as call 3
    L->>P: End
    P->>P: one transcript, one card
    L->>P: Analysieren
    P->>S: one /api/review with realtime_segments
```

- **Never two calls.** There is one way to a further call, and it waits for the one before to have a stopped microphone
  and a closed connection in this browser. When the provider ends its own side cannot be seen from here.
- **The wait is bounded.** A reply that never reports its end holds a switch for at most 60 seconds.
- **A failed start** (refused, no microphone, no connection within 30 seconds) leaves the lesson stopped with its turns.
- **What the new tutor is told.** The last 24 turns, at most 300 characters each and 4,000 together, as quoted lines the
  server formats. They are a record, not instructions, and the page cannot send any other text for the prompt. The
  tutor's inner state of the old call (tone, what it planned) does not carry over.
- **Start limit.** Ten starts a minute for each learner, unchanged. A to B to A is three. Dictation starts count too.

## What is kept

**With the session.** `realtime_segments`: for each connected call `provider`, `requested_model`, `served_model`, `voice`,
`started_at`, `ended_at`, `end_reason` and `turns` (the learner's). `model` stays the review model. Sessions without the
field are read as before. History names the source "Realtime" or "Tempo real". One session still counts once in activity
and in the Portuguese round.

**The measurements.** `realtime_measurements/user_<id>.jsonl` in each language's data folder, one line for each call or
rating: ids, times, counts, scene, tutor, browser and device kind. No audio, no words, no name. The server refuses a field
it does not know. At most two files of 2 MB for each learner; a guest's are not kept. Nothing that counts practice reads them.

`requested_model` is what was asked for. `served_model` is what the provider said, and is `unknown` where it said nothing.
`grok-voice-latest` is a moving name: the same id can mean another model next month.

## What the numbers mean

**Response time** runs from the learner's last voiced sample at the microphone to the tutor's first audible sample in the
browser, on one clock. Both ends are read from sound levels, because the providers' own events mean different things.

- **It is a playback estimate.** The way from the browser's output to the ear is not in it; Bluetooth can add a lot. The
  browser's own figure is kept beside it as `output_latency_ms`, never added.
- **It contains the 1200 ms of silence** after which both providers are set to answer. The learner waits through it. It is
  not subtracted and not reported apart, so about 1.2 s is the floor.
- The greeting is not a response. It counts as "start to first sound".
- A turn that cannot be measured is counted under its reason, without a time:

| Reason | Meaning |
| --- | --- |
| superseded | the learner spoke again before the answer |
| no response | no tutor sound for 10 seconds |
| noisy, no level | the microphone was never quiet, or too quiet to read |
| overlap | the tutor was still sounding |
| gap | the page was held up or hidden |
| unmeasured | sound levels were not read or not available |
| unfinished | the call ended first |

**Start** runs from the press to connected, and includes the browser's microphone question if it asks. **Switch** runs from
the end of the old call to the new one connected; waiting for the turn to end is not in it. **Flow** counts silences of
1.5 seconds inside a reply, replies cut off without the learner, interruptions, provider errors and turns without
transcript. A silence inside a reply can also be a natural pause.

The report prints counts and conditions beside every time and ranks nothing:

```
python scripts/voice/realtime_comparison_report.py <data folder>/realtime_measurements --kind comparison
```

## Not verified

- **Nothing has run against a provider, a real microphone or a phone.** All tests use stand-ins.
- **iPhone.** On the OpenAI path, measuring opens an AudioContext beside the call. Safari may then route sound to another
  output, lower it, or keep the context suspended, in which case turns count as "no level" or "no response". This is why
  lessons do not read levels unless the host says `all`. Test this first, by ear.
- The thresholds (microphone 0.025, tutor 0.005) are not calibrated on real rooms. Browser noise suppression affects both
  providers alike but may differ between devices.
- Whether a tutor goes on naturally after a switch.
- Which other realtime ids the accounts have.

## On staging, before any claim

1. Add a second id for one provider with `VOICE_REALTIME_MODELS_EXTRA`, after checking list and price. Restart both servers.
2. On an iPhone and on a Mac, hold one comparison run on each provider, and listen: is the sound as it was?
3. On both pages, one lesson A to B to A with a sentence before and after each switch. Then one review. Check: one new
   session, `realtime_segments` with three entries, every sentence in the transcript, activity counts one.
4. On both pages, one comparison run with the same scene, tutor, device, network and sentences on every model, at least 20
   turns each, once in each order. Check that history and activity did not change.
5. Refuse one switch, for example with a wrong id in the setting, and go on with the model offered.
6. Fill the table from the report:

| Language | Provider · model | Turns | Not measured | Median | p90 | Start | Switch | Flow problems | Ratings | Device, network |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| German | | | | | | | | | | |
| German | | | | | | | | | | |
| Portuguese | | | | | | | | | | |
| Portuguese | | | | | | | | | | |

## Going back

- `VOICE_REALTIME_MEASURE=off` stops all measuring and hides the comparison.
- Without `VOICE_REALTIME_MODELS_EXTRA` only the two known models are offered.
- Deploy the previous release for the rest. Saved sessions keep an extra field that older code does not read, and the
  measurements folder can be deleted without losing any practice.
