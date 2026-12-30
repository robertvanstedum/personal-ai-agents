```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       HANDOFF_CODEX_TO_CLAUDE_CODE_PARTNER_VOICE_AND_MEIN_DEUTSCH_v1.1_2026-12-30.md (v1.1), the model selector, first item
Purpose:      The owner picks the model of one conversation from the chat menu, with both partners, so he can use another or a lower-cost model and go back without leaving the chat
Departs:      From the one-menu rule of November 2026 (#661), where the model always followed the Voice: the default still does, a chosen model does not. Asked for by the owner in the handoff above
Supersedes:   None
Status:       built, not yet proved on any host · Claude Code · 30 December 2026
```

# Choose the model of a conversation

**Intent.** The menu showed one model and gave no choice. The owner wants to move a conversation from one model to
another and back, for example from GPT-6 Sol to Grok 4.7, to Grok 4.6, and back to Sol. It has worked when the menu,
the next answer and the record of that answer all name the model he picked, with Master Craftsman and with Chief of Staff.

## For the owner

Open the **•••** menu beside the message box. **Voice** and **Model** are two separate choices.

**To pick another model.** Open **Model** and choose one. The menu then says "Applies to this conversation from your
next message."

- The first row is **Default**, with the model it means today, for example "Default: GPT-6 Sol · Plan".
- **Plan** means the turn uses a subscription. **API** means it is billed per use.
- A model that cannot be used here is greyed out, with the reason.
- The line under the choice gives the billing and what happens if the model cannot serve, for example "Billing: API,
  rate not recorded. If unavailable, falls back to Claude Opus 5.5 (API)."

**To pick a lower-cost model.** MiniMoi holds no prices, so the menu cannot say which model costs less. It shows Plan
or API, and says "rate not recorded" for API models. Compare rates with the provider before choosing on cost.

**To see what answered.** Once you have used the Model choice in a conversation, the menu shows a line such as "Last
answer: Grok 4.6 · API". It comes from the record of the turn, not from your choice. If a fallback answered, it ends in
"(fallback)". If no record was kept, it says so. Where you never used the choice, the line appears only after a fallback,
as before.

**To go back.** Choose **Default**.

**In Private with Master Craftsman** the choice is off: "Private conversations use their fixed model." A private chat
with Chief of Staff is an ordinary kept chat, so its model can be chosen.

## What takes effect when

| Action | Effect |
| --- | --- |
| Choose a model | This conversation, from the next message, on every device |
| Choose while an answer is being written | That answer keeps its model; the next one changes |
| A message waiting in the queue | Takes the model chosen at the moment it is sent |
| Change the Voice | Moves the default. A conversation with a chosen model keeps it |
| Start a new conversation | It starts on Default |
| A chosen model is withdrawn | The next message is refused and nothing is sent. The menu still opens, and Default can be chosen |

## How it works

A *route* is one entry in the host's model list: a model, how it is billed, and which partner may use it.

**The marker.** A choice is stored with the conversation as `route_id`, `chosen: true` and `chosen_at`. A `route_id`
without `chosen: true` was left by a picker removed in November 2026. It is ignored, also on a host where no Voice has a
model. Going back to Default removes the route and the marker and leaves `cleared_at`.

**One rule for the menu and the turn.** `owner_conversation` (`core/model_routes/picker.py`) decides: the marked choice,
else the Voice's model, else the role's default. `next_route` (`core/model_routes/__init__.py`) reads the result. Both the
turn and the menu go through them.

**Where it is stored.**

| Partner | Place | Written by |
| --- | --- | --- |
| Master Craftsman | the conversation's own file, under `routes.<agent>` | `ConversationStore.set_route` |
| Chief of Staff | `history/routes/<hash of the conversation id>.json` | `domains/cos/model_route.choose` |

Each write happens under that store's lock and adds one to the selection's `revision`. The owner's Voice file is not used.

**Endpoints.** No new address. Each partner's existing settings address takes one more kind of body:

- `GET` and `POST /guild-next/api/v1/mc/partner-settings`
- `GET` and `POST /ui/history/partner-settings` (Chief of Staff)

The body is `{model, model_revision, conversation, idempotency_key}`. `model` is a route id, or null for Default. A body
that also has `voice` is a Voice change, and its `model` is ignored. The Chief of Staff page sends no conversation id for
its first chat; the server takes null as that chat. The answer is the fresh menu: `model`, `model_options`,
`model_revision` and `last_served` join the fields that were there.

**What the server checks,** against the host's list as it is at that moment:

| Case | Answer |
| --- | --- |
| Not in the list, or an automatic effort route | 409 `route_unknown` |
| Listed but not available | 409 `route_unavailable`, with the reason |
| The conversation role allows no choice | 409 `route_not_selectable` |
| The page saw an older choice | 409 `model_changed`; the page shows the message and reads again |
| No such conversation | 404 |
| Wrong shape | 422 (Master Craftsman), 400 (Chief of Staff) |

**What the list leaves out.** Routes that do not set the model (`runtime_override: false`). A role's `deep` and `light`
routes, which are the automatic effort of its quick model. A second route with the same name and billing.

## What does not change

The Voice and calls. Master Craftsman's Private, and Rooms. Telegram and scheduled jobs. The other partner and other
conversations. The automatic effort: on the model the host pairs, "go deep" and short messages still move the effort; on
any other model they do not. What a voice call hands to a partner is a message of that conversation, so it uses that
conversation's model.

## Known limits

- **No prices.** Only Plan or API is shown.
- **A fallback can change the model and the billing after a choice.** The host's list decides. The general pairs are: an
  OpenAI plan model to OpenAI's API; a Claude plan model to Claude's API; a Grok API model to a Claude API model. One
  step only, and the menu shows the pair.
- **A lower layer can still refuse.** The relay and the agent runtime keep their own lists of allowed models. One of them
  can refuse a model that this menu offers. Each offered model must be proved live on staging. Pending.
- **A paired deep model is not listed.** If a host pairs a different model as `deep`, not the same model at more effort, that
  model is missing from the menu.
- **Open: a default per partner.** Making a chosen model the default for every conversation is not in this change.

## Rollback

Put the earlier release back. It does not read `chosen`, so conversations return to the Voice's model; nothing on disk
needs changing. One exception: on a host where no Voice has a model, the earlier release reads any stored `route_id`.
To stop the choice without a release, set `selectable` to false for the partner's conversation role in the host's list,
and remove that role's `depth_routes`, which require it. Conversations then use that role's own
route, no longer the Voice's model, so set that route first.

## How to test it on a host

Run it four times. Use a test conversation and note the default first.

| Check | Staging, Master Craftsman | Staging, Chief of Staff | Production, Master Craftsman | Production, Chief of Staff |
| --- | --- | --- | --- | --- |
| The list shows Default, the models and the reasons | pending | pending | pending | pending |
| Each model chosen is the one that answered, with its billing | pending | pending | pending | pending |
| The choice is still there after a reload | pending | pending | pending | pending |
| The Voice did not change | pending | pending | pending | pending |
| Default brings the first model back | pending | pending | pending | pending |

1. Open **•••** and read the Model list.
2. Choose a model and send a short message.
3. Open **•••** again. Compare "Last answer" with the choice, and with the turn's own record.
4. Reload the page. The choice and the Voice must be the same.
5. Repeat for each model offered, then choose Default and send one more message.

API models cost money on each message. Production needs the owner's word first.

**Automated tests:** `tests/model_routes/test_model_selector.py` (both partners),
`tests/guild/shop_floor/test_mc_model_selector.py`, `tests/cos/test_cos_plan_routes.py`,
`tests/founders_ui/partner_menu.test.mjs`. They use stand-in runtimes; none calls a model.
