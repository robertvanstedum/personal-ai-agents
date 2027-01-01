# Task routes on plan and API billing

The same pattern as [model_tiers.md](model_tiers.md): a task asks for a **role**, and each role reads one **route**.
Moving a task to another model is one line. The catalogue is `core/model_routes/catalogue.json`. A host opts in by
naming its own copy in `MINIMOI_MODEL_ROUTES_FILE`, read fresh on each turn; on a host that has not opted in, nothing
changes and no route is sent.

Tier (`strong`/`mid`/`low`, shown as A/B/C), provider and billing (Plan or API) are separate. A route is offered to an
agent only when `offered.<agent>` says `available`, which means it was proved on that agent with real tools. Anything
else in that field is the reason it is not offered, and the Options menu shows it. A route that cannot serve stops the
turn, except for the one automatic switch under "Plan first, then the capped API route".

## Master Craftsman's tasks

| Role | Task | Can be chosen per conversation |
|---|---|---|
| `mc-conversation` | Conversation | Yes, under Options; applies from the next turn |
| `mc-private` | Private conversation | No |
| `mc-rooms` | Rooms | No |

MC's job agent (`mc-agent`) is not a role yet. It runs on the runtime's default model.

The Morning note is not a role either. `scripts/mc/morning.py` always runs on the CoS backend, so it follows CoS's own
model, not this catalogue.

## Switching a task (Dev)

Edit the role's `route` in `/opt/minimoi-staging/config/model-routes/catalogue.json`, holding
`/opt/minimoi-staging/.renewal-deploy.lock` and replacing the file atomically. The next turn reads it, with no restart.
The route must be `available` for that agent, or every turn of that task refuses. So does a catalogue missing any task
listed in `TASK_ROLES`: a missing line stops the work and never falls to the runtime's default.

## Offering a new route (Dev)

1. The runtime and relay must already know it. Their lists (`MC_PLAN_ROUTES`, `MC_RELAY_ROUTES`) are set in the MC
   compose file and come from `python -m core.model_routes`. Adding a model there restarts MC.
2. Set `offered.mc` to `available`, choose it in a labelled test chat under Options, and run a plain turn plus a real
   read-only task read.
3. Check the evidence: `routes.mc.last_turn.served` in the conversation's file (provider, model, api, harness), the
   tool admission in `guild.mc_tool_admissions`, and unchanged spend on the API key.
4. If it fails, put the reason back in `offered.mc`.

## Plan first, then the capped API route

Robert's decision, 6 Nov 2026, for MC and CoS. A turn on a plan route that declares `"failover"` in the catalogue moves to
that API route, automatically, and says so. The next turn tries the plan again; the chosen route doesn't change.

Since 1 January 2027 (`specs/partner-model-switch-and-fallback-2027-01-01.md`) the lower models come first: A, then B, then C of
the same provider and billing, as far as the host offers them, and only then the declared route.

**What switches.** Only OpenClaw's own error type on the turn: `rate_limit_error`, `insufficient_quota`, or
`authentication_error` (`PLAN_SIGNALS`, read from OpenClaw 2026.9.6's `openai-compat-errors`). Any other error, whatever its
words, is reported as before.

**What stops it.** Any doubt that a tool began: the turn stops and says so. MC: any text sent, a tool mark since the turn
began, or no way to read marks (`mc-tool-starts`, written by `minimoi-tools`' `before_tool_call` hook, read by the relay). CoS:
any text, no live binding, or any admitted call, native call or completed model call reported for the run.

**Limits.** Each model is tried once, so at most four: A, B, C and the declared route. A plan's declared route is its own
provider's API; Grok's is Claude's API at the same level (the owner's choice, kept on 1 January 2027). An expired sign-in skips the
lower models. A cap reached ends the turn, which then says that the model and every model behind it are unavailable. Only page, Private and Rooms turns have a
route: MC's jobs, CoS's Telegram, MC-lane and meeting turns don't switch.

**Switching it on, per host.** All are off until set, and a missing one means no switch, never an uncapped call:

- The host's catalogue carries the route's `"failover"` line. Delete that one line to turn that route's switch off.
- MC: `MC_FAILOVER_ROUTES` (the targets) and `MC_MODEL_GATEWAY_KEY` on `mc-agent`, a capped key allowed those tiers
  (`mc_failover_keygen_py` in `scripts/staging/mc_keys.sh`). On `mc-relay`: `MC_RELAY_ROUTES` from `python -m core.model_routes`,
  `MC_RELAY_TOOL_STARTS=<state>/mc-tool-starts`, and `MC_RELAY_CHAT_DB` for the served evidence. MC's tools must be on.
- CoS: `COS_FAILOVER_ROUTES` on `cos-agent-a`, OpenAI tiers only, and CoS's own capped key allowed them (`/key/update` inside the
  gateway). The key file proves it is capped; a host passing its own key by environment sets `COS_GATEWAY_KEY_CAPPED=1`. On the
  master key the target is left out.

**Prove it on Dev first:** see "What this has not been run against" below; force each signal once in a labelled chat, then
check `routes.<agent>.last_turn` (`route_id`, `billing_label`, `served`, `switched_from`) and the key's spend.

### What this has not been run against

Tests use fake runtimes. No live plan has been exhausted or signed out. OpenClaw's classification of a real ChatGPT or Claude
limit message, and whether its stream carries the mapped type rather than `internal error`, are confirmed only by reading code;
a generic `internal error` simply never switches. Whether `before_tool_call` fires for OpenClaw's native tools on the Claude CLI
bridge is not confirmed.

## Grok: on and off (#466)

Grok text is paused and off in everything shipped. Each piece below turns on by itself; none falls back onto it, and no
plan route's failover may name it. It bills
per use against the xAI key, so check the key's cap first. Grok Voice and the `minimoi-voice-*` roles are separate: they
stay as they are, whichever way these are set.

**MC and CoS, per conversation.** The route is `api-xai-low` (`minimoi-xai-low`, Grok 4.3, shown as "pay per use · API").

- *Off, as shipped:* `"offered": {}` on that route. It isn't in the picker and can't be chosen.
- *On:* on the host, the runtime must know it first, then one line in the host's catalogue:
  1. CoS: `COS_METERED_ROUTES=minimoi-gateway/minimoi-xai-low` on `cos-agent-a`, and add `minimoi-xai-low` to the models of
     CoS's own capped gateway key (`/key/update` inside the gateway). A host on the master key doesn't get the route: CoS starts
     without it, and a Grok turn never spends on the master key. Restart it.
  2. MC: `MC_METERED_ROUTES=minimoi-gateway/minimoi-xai-low` and `MC_MODEL_GATEWAY_KEY` on `mc-agent`, a new capped key for that
     tier only (`mc_grok_keygen_py` in `scripts/staging/mc_keys.sh`). MC must be in plan mode with `MC_PLAN_MODEL` set. Add
     `"api-xai-low": "minimoi-gateway/minimoi-xai-low"` to `MC_RELAY_ROUTES` on `mc-relay`. Restart both (allow 10 minutes).
  3. In the host's catalogue, copy the route in if its copy predates it, and set `"offered": {"mc": "available", "cos": "available"}`
     (or just one of them). The owner then chooses it under Options, and it applies from that conversation's next turn on the
     same history.
- *Prove it before relying on it:* a labelled chat, one plain turn and one real tool read, then step 3 of "Offering a new
  route". This route has not been run against a live runtime or provider.
- *Off again:* put back `"offered": {}`. No restart. A conversation still on Grok refuses its next turn with nothing sent until
  the owner chooses another; it is not moved for them. Then remove the env values and restart to take the runtime's permission
  away; MC's start removes what it patched in.

**Curator's daily ranking.** `CURATOR_RANKING_MODEL` in the Curator container (`/opt/minimoi/.env` in production). Unset or
`haiku`: Claude Haiku. `grok-4.3`: Grok. Any other value stops the run, so nothing is sent, rather than choosing for you.
Recreate the Curator container for a new value; the next generation uses it.

**German text.** `GERMAN_GROK_TEXT=on` in the German container's environment, then recreate it. Translation, correction and
phrases try Grok first, and Grok becomes the selected model in the conversation picker. Unset or anything else: off.

**Portuguese text.** `PORTUGUESE_GROK_TEXT=on` in the Portuguese container's environment, then recreate it. Grok is added to
the conversation picker, with Claude still selected. Unset or anything else: off.

## MC thinks harder on request (#586)

Same model, two efforts: `minimoi-xai-strong` (Grok 4.7, low effort) answers every turn, and `minimoi-xai-strong-deep`
(Grok 4.7, high effort) answers only when Robert's message **starts** with "think hard", "think harder", "go deep" or
"this is important" (`core/model_routes/depth.py`). "Quick answer" keeps a turn quick. "Look into this" is not a trigger: on
the quick route MC says its scope in a line, then looks (persona 0.1.35); only "think hard" or "go deep" goes deep. Words inside quotes, quoted lines or
code blocks never route. The deep turn shows "I'll take a closer look at this." and carries `depth.kind = deep` in its
`routes.mc.last_turn`. The deep route has no failover: if it can't run, the turn stops. The quick turn keeps Grok's
failover to Claude.

`"phrase_only": true` is what makes it phrase-gated. Without it, an ordinary turn also asks the model whether to go deeper
(the 10 Nov continuation), which production does not use.

**On, per host.** All five, or deep turns refuse:

1. The gateway serves `minimoi-xai-strong-deep` (`litellm.prod.yaml` / `litellm.staging.yaml`).
2. The host's catalogue: copy in the `api-xai-strong-deep` route with `"offered": {"mc": "available"}`, and on
   `mc-conversation` add `"depth_routes": {"quick": "api-xai-strong", "deep": "api-xai-strong-deep", "phrase_only": true}`
   (as in `scripts/operations/production_route_catalogue.json`). Replace the file atomically; the next turn reads it.
3. MC's capped key allows `minimoi-xai-strong-deep` (`/key/update` inside the gateway, its other models unchanged).
4. `mc-agent`: `MC_METERED_ROUTES` ends `,minimoi-gateway/minimoi-xai-strong-deep`.
5. `mc-relay`: `MC_RELAY_ROUTES` gains `"api-xai-strong-deep":"minimoi-gateway/minimoi-xai-strong-deep"`.
   Restart `mc-agent` and `mc-relay` (allow 10 minutes).

On Dev, steps 3 to 5 come from `scripts/staging/beta_dev_routes.py --default xai` once step 2 is in the host's catalogue.
On production they are `docker-compose.mc-1-2-production.yml` (4, 5) and a host key update (3).

**Prove it.** In a labelled chat: "think hard about X" shows the closer-look line and records `api-xai-strong-deep`; reload the
page during that turn and the answer still lands. An ordinary question records `api-xai-strong`. "Look into this: X" gives one
line of scope, then an answer, on `api-xai-strong`.

**Off.** Delete `depth_routes` from `mc-conversation` and set the deep route back to `"offered": {}` in the host's catalogue.
The next turn is quick, with nothing restarted. Then take the alias out of steps 3 to 5 and restart; nothing then names it
(`tests/model_routes/test_depth.py::test_revert_leaves_nothing_naming_the_deep_alias`).

## Short turns take the light route (#593)

A third route in the same pair: `minimoi-xai-strong-light` is Grok 4.7 with **minimal reasoning** (`reasoning_effort: minimal`; xAI refuses `none` on Grok 4.7, Dev check 14 Nov 2026: 1.8 s against 2.4 s on `low` for a one-sentence answer).
The portal's admission step (`core/model_routes/depth.py`, `short_turn`) sends a turn there only when all of these hold:

- the conversation is on the quick route (not set to deep or to another model under Options);
- the turn carries nothing but Robert's words: no attached document, no topic reference, no page item;
- no "think hard", "go deep", "this is important" or "quick answer" at the start;
- it is one plain line of at most 80 characters and 12 words, with no digits, links, paths, code or quotes;
- and it is either a social line on its own ("Good morning!", "thanks", "how are you?") or a general question of at least
  3 words that names nothing MC would have to look up, recall or act on (no "we", "my", "it", "that", "prod", "check",
  "latest", "today", "which", "better", ...; the full list is `_LOOKUP`). A question of four words or fewer with "the"
  in it ("What are the risks?") is about the thread and stays quick.

Everything else, including "yes", "go ahead" and "why?", stays on `minimoi-xai-strong`. The light route keeps MC's
tools and Grok's failover to Claude; it only reasons less, so a wrong "light" costs depth on one turn, never an action.
The turn's `routes.mc.last_turn` shows `route_id: api-xai-strong-light` and `depth: light` (an ordinary turn shows
`depth: quick`).

**On, per host.** As for deep, all five:

1. The gateway serves `minimoi-xai-strong-light` (`litellm.prod.yaml` / `litellm.staging.yaml`).
2. The host's catalogue: copy in the `api-xai-strong-light` route with `"offered": {"mc": "available"}` and
   `"failover": "api-anthropic-strong"`, and add `"light": "api-xai-strong-light"` to `mc-conversation`'s `depth_routes`
   (as in `scripts/operations/production_route_catalogue.json`). Replace the file atomically; the next turn reads it.
3. MC's capped key allows `minimoi-xai-strong-light` (`/key/update` inside the gateway, its other models unchanged).
4. `mc-agent`: `MC_METERED_ROUTES` ends `,minimoi-gateway/minimoi-xai-strong-light`.
5. `mc-relay`: `MC_RELAY_ROUTES` gains `"api-xai-strong-light":"minimoi-gateway/minimoi-xai-strong-light"`.
   Restart `mc-agent` and `mc-relay`.

On Dev, steps 3 to 5 come from `scripts/staging/beta_dev_routes.py --default xai` once step 2 is in the host's catalogue.
On production they are `docker-compose.mc-1-2-production.yml` (4, 5) and a host key update (3).

**CoS (twin).** The same policy and transport serve `cos-conversation`; CoS's runtime and backend accept the alias. CoS
is on once its host catalogue pairs `depth_routes` for `cos-conversation` with a `light` entry. That pair also needs a
`deep` entry, which CoS does not have yet, so turning CoS on is a decision of its own.

**Prove it.** First, before step 2, check that xAI takes minimal reasoning on Grok 4.7: one completion through the gateway on
`minimoi-xai-strong-light` with MC's key returns 200. Then, in a labelled chat: "Good morning!" and "What is a race
condition?" record `api-xai-strong-light`; "What are the risks?", "Can you check the logs?" and a greeting with a
document attached record `api-xai-strong`.

**Measure.** Time to first words, before and after, five turns each: the same greeting and the same short question, in
a fresh labelled chat each time, the light pair off, then on. Read the first `delta` time against the send time from the
turn's stream record (or the browser's network timing for the turn's stream), and the route from `routes.mc.last_turn`.

**Off.** Delete `"light"` from `mc-conversation`'s `depth_routes` and set the light route back to `"offered": {}` in the
host's catalogue. The next turn is quick, with nothing restarted, and the deep route is untouched. Then take the alias out
of steps 3 to 5 and restart; nothing then names it
(`tests/model_routes/test_depth.py::test_revert_leaves_nothing_naming_the_light_alias`).

## Limits

- **Effort:** every MC plan route runs at the runtime's `thinkingDefault` (high), whatever its tier.
- **Evidence:** it comes from OpenClaw's own session record, read by the relay, and only from the reply stamped with this
  turn's exact run id. If that reply isn't there, the receipt says no evidence, never the selected route. `served_matches`
  compares provider and model only, so it does not prove billing; that takes `api`, the auth in use, and API key spend.
- **Claude plan routes:** passed the swap test on Dev and held back for independent review. OpenClaw refuses Claude another
  provider's transcript (`cli session history refused across auth boundary`), so MiniMoi carries the kept conversation on a
  switch. Claude's own tools are denied in its user settings, written when MC starts.
- **MC restarts:** a recreated MC can wait several minutes for its gateway owner lease, and its health check runs every 3
  minutes. Allow 10 minutes before judging it failed. Don't edit lease rows.
- **Waiting messages:** a waiting message takes the conversation's choice when it is sent, not when it was queued.
- **CoS:** its plan routes are listed as unavailable until CoS is signed in and its tool adapter is reviewed. CoS's own
  page does not show the selector yet.
- **Other services:** voice, search and embeddings keep their own routes. A chat subscription is not proof for them.
