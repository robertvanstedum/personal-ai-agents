# Runbook: the voice quiet check (a quiet call ends itself)

Issue #799. The owner's design (5 Dec 2026): if nobody speaks for a long time, the voice asks whether he is still there.
If nobody answers that either, the call ends. The aim is that voice is never left on by mistake, while long pauses (working
at the computer with a partner on voice) still work.

## What it does

```
 his last word ──2 min──▶ "Are you still there?" ──2 min──▶ call ends
        ▲                       │
        └──── any word ─────────┘   (the clock starts again)
```

- **Quiet** means no words from him. Background noise does not count. A sound that never turns into words does not reset
  the clock.
- **The question** is spoken by the partner, one short sentence in its own voice.
- **Any word** from him, before or after the question, starts the clock again from zero. After he speaks, the call can
  end at the earliest about 4 minutes later: 2 minutes until the question, then 2 more until the end.
- **While a partner is working,** the clock waits: while it is speaking, a reply is on its way, or a lookup is running.
  The longest it waits is 2 minutes. After that the time counts as quiet anyway, so a stuck state cannot keep the call
  open.
- **The end** keeps everything that was said. Typing still works. The page shows "Voice stopped: no answer for a
  while…". The end makes no sound, so with the screen off it is silent.

Where it runs: Master Craftsman's and Chief of Staff's direct voice, and Master Craftsman's walk. German and Portuguese
practice voice do not use it.

## Changing the times

The two times are settings in the environment, not code. They are the same for every voice path that uses the check.

| `.env` key | What | Default | Allowed |
|---|---|---|---|
| `MINIMOI_VOICE_QUIET_ASK_SECONDS` | quiet seconds before the question; `0` turns the check off | 120 | 20–600 |
| `MINIMOI_VOICE_QUIET_END_SECONDS` | seconds after the question before the call ends | 120 | 10–300 |

A value outside its range is clamped to the nearest end. A value that is not a number means the default.

Two containers read the keys: **portal** (Master Craftsman) and **cos-scheduler** (Chief of Staff). Both read
`/opt/minimoi/.env` on production. The keys take effect only when the containers are recreated; a restart is not
enough.

- **Production (owner):** on the production host, add or change the keys in `/opt/minimoi/.env`. Then recreate both
  containers with the usual compose command for the release, run as `docker compose … up -d portal cos-scheduler`. A
  call that is already running keeps its old times. The next call uses the new ones.
- **Dev (dev.minimoi.ai):** the keys go in the staging host's `.env` (`/opt/minimoi-staging`). The Dev build thread owns
  Dev deploys and recreates both containers.

No setting means the defaults above. As of 5 Dec 2026, neither host sets the keys.

## Checking it worked

Each call writes one line per step to its container's log: portal for Master Craftsman, cos-scheduler for Chief of
Staff.

```
[realtime_voice] … kind=client state=quiet_held why=…      # clock waiting (busy:…, his_turn); ":overdue" = past the 2-minute cap
[realtime_voice] … kind=client state=quiet_noise why=starts:N   # sounds without words
[realtime_voice] … kind=client state=quiet_asked            # the question was asked
[realtime_voice] … kind=client state=quiet_ending           # the call is ending
```

These are followed by the session's `/end` request.

## Code

| Piece | File |
|---|---|
| The two times, read from the environment and bounded | `core/realtime_voice/quiet.py` |
| The clock, the question, the end (shared by every path) | `core/realtime_voice/static/realtime-voice-controller.js` |
| Direct voice: what counts as busy, the end line | `core/realtime_voice/static/direct-voice-session.js` |
| The walk: a running lookup counts as busy | `minimoi_portal/guild_ui/static/js/mc_voice_walk.js` |
| Log lines allowed from the page | `core/realtime_voice/client_diagnostics.py` |
