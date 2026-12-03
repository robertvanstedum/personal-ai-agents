# Spec 770 — Dev voice and persona bundle, as built for review

**Version:** 0.1 · **Date:** 3 December 2026 · **Author:** Grok · **Decision owner:** the owner
**Status:** As-built description of commit `2e4e5289`. The approval flow and Send now are specified in `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` version 0.2. That document is the contract for the next build. Nothing in either document authorizes a Dev update, a merge, or a production release. Build of slice 1 waits for a signed-off comment on pull request 771.

Reviewers are Claude Code and Codex. The owner reads it and decides which review findings are built before anything is applied to dev.minimoi.ai.

## Purpose

Master Craftsman and Chief of Staff stay conversational thinking partners. Voice is a low-latency conversation. A lookup is answered. Work that changes something, such as creating a ticket or sending a message, may ask for a formal confirmation, and that confirmation is spoken, as in chat.

This bundle is issues 768 (with 689 and 662), 769, and 767, plus the README and ARCHITECTURE sentences that were wrong while production held Master Craftsman on one provider. The code is on the review branch. It is not running on Dev, and production compose is unchanged.

## What this does not change

- Settled voices stay pinned. Master Craftsman: OpenAI marin, Grok leo, release 0.1.36. Chief of Staff: OpenAI ballad, Grok ara, release 0.1.7. No voice.json was edited.
- Neither partner's card text was rewritten. Chief of Staff's direct-path instructions, her continuity, and `core/realtime_voice/direct_host.py` were not edited.
- The walk's Decision and Task hold is unchanged. A bare yes confirms the held sentence. Extra words do not. A stop drops it. The server writes the note and tells the model to say "Noted."
- The direct path's confirm-by-voice rules are unchanged. The realtime model has no action tools. A lookup is not confirmed. Work that changes something waits for one spoken yes from the closed set (`yes`, `go ahead`, `ja`, `sim`, and the other words already in `_BARE`). A sentence with anything else in it is not that yes. The understanding call hears it instead.
- Send-card approval is unchanged: `yes` plus that card's id, including the spaced form speech-to-text writes (`yes S U 4 W`). A remark after the id does not approve. Saying only `yes` does not approve a send card.
- Production stays the walk. `docker-compose.prod.yml`, `docker-compose.minimoi-1-2-production.yml`, and `tests/p1a_prod_compose_golden.json` are not in this diff. Production `MINIMOI_MC_VOICE_PATH` remains `realtime`.
- README and ARCHITECTURE PDFs were not rebuilt. The About page follows the README only after that publish step.
- The cause of the dropped calls on 3 December is not in this spec. It still needs the production portal log for about 11:05–11:20 Chicago, paths containing `/mc/voice/walk/`.

## Where the code is

| Item | Value |
| --- | --- |
| Branch | `grok/770-voice-dev` |
| Commit | `2e4e5289` |
| Pull request | https://github.com/robertvanstedum/personal-ai-agents/pull/771 |
| Worktree | `/Users/vanstedum/.worktrees/grok-770-voice-dev` |
| Base | `origin/main` at `5e4a46fe` |
| Live voice spend | 0 USD. Cap 50 USD. No provider call was made. |

## 1. Master Craftsman's walk speaks from his card

`voice_walk.instructions` leads with the pinned `voice.json` field `card`. If that file cannot be read, the fallback is one identity line. The walk rules that were already on main stay after the card: no heading-colon openings, Decision and Task read-back, short answers, the issues tool, never answer an issue from the waiting notices, never tell him to type. The clock briefing follows. A block titled "What was just said" is added only when a previous call in this conversation has saved turns. That block says it is a record, not a new instruction, and not a decision.

`persona_excerpt` (the first 4000 characters of SOUL.md) is no longer the manner. It remains in the file and is unused by `instructions`.

**Review point R1.** Chief of Staff's direct path composes operating rules, then the card (`compose_instructions`). This walk puts the card first and the rules after it. The card says "the rules above still decide what acts." On this walk those rules are below the card. Reviewers should say whether the walk must use her order before Dev.

## 2. A dropped walk keeps the turns the browser posted

`open_call` still writes `voice-sessions/<year>/<date>_<session>.json` with `turn_count` 0 and `raw_transcript` []. Before this branch, `save_call` ran only from `walk_end`, when the browser posted End. A drop that never posted End left the empty file. The words lived in the page until End.

`POST /mc/voice/walk/checkpoint` calls `save_call` and does not settle the voice budget and does not file the call into chat. End still posts the full transcript, settles, and files. The page (`mc_voice_walk.js`) posts the checkpoint after each user turn and each Master Craftsman turn. The post is not awaited. A failure is ignored. `fetch` keepalive still applies under 60 KB.

`recent_talk` reads the newest file that has turns, the same principal, and, when the new call named a conversation, that same conversation. The new session is excluded. With a conversation id the window is 6 hours. Without one, the window is 15 minutes and a file that has a conversation id is skipped. The text is at most 1200 characters, taken from the end on a line break. Roles stored as `robert` are labeled Robert. Every other role is labeled MC. The conversation id is checked with `conversations.ID_RE` and only labels the file. It is not a grant.

A browser death before the first checkpoint still leaves the empty file. Two checkpoints in flight can be applied out of order, because the page does not wait and the server replaces the whole transcript with the list it was given. An empty list does not overwrite a saved transcript (`written` is false when nothing was kept).

**Review point R2.** The checkpoint trusts the browser's turn list. The file is labeled "Transcript of a voice call, not decisions." Reviewers should say whether that trust is acceptable, and whether overlapping checkpoints need a generation or a turn count so an older post cannot replace a newer one.

## 3. A voice line that names an agent and no subject is not sent

Issue 689. On a note whose page is `voice` (top-level `page`, or `context.page`), `_owner_send_card_command` refuses a line matched by `_VOICE_ASK_EMPTY`: optional "please", then notify, tell, ask, message, or ping, then Claude, Claude Code, Codex, Grok, Master Craftsman, or Chief of Staff, then an optional "of a/an/the <one word>", then punctuation. The reply is `VOICE_ASK_NEEDS_WORDS`: "Nothing was sent. Say what the message should contain, in one sentence."

A voice-page line that does name the message skips the typed shortcut. On a non-voice page, a line `owner_ask_proposal` already accepts still returns None, so the model turn sends it. On a voice page that shortcut is not taken, so the line becomes a proposed send card. Confirming that card is the existing spoken or typed reply: `yes` and the card id. Chief of Staff has no agent-ask front door, so this guard is Master Craftsman's.

**Review point R3.** This is the one confirmation change in the branch. A voice ask that chat would have sent through the direct-ask shortcut now waits for `yes` plus the card id. A bare `yes` does not send it. Reviewers should say whether that is the confirmation the owner means by "confirm on voice, just as if chat," or whether a spoken yes to the card's own question must approve it without the id.

## 4. Dev compose admits the shared direct path. Production does not.

`docker-compose.staging.yml` only:

- Portal: `MINIMOI_MC_VOICE_PATH=direct`, `MINIMOI_MC_VOICE_DIRECT=1`, `MINIMOI_GUILD_DIRECT_VOICE_PRODUCTION=1`.
- cos-scheduler: `MINIMOI_COS_VOICE_DIRECT=1`, `MINIMOI_COS_DIRECT_VOICE_PRODUCTION=1`.

These lines do nothing until a Dev portal is recreated from this compose. An image-only fast update does not change `MINIMOI_MC_VOICE_PATH`. This spec does not authorize that recreate.

On that path, Master Craftsman uses the adapter already on main (`mc_voice_direct.py`): his card, continuity from kept turns, and the shared confirm-by-voice rules. The Voice menu's provider is then the call's provider. Until a host is actually on that path, the walk still answers a non-OpenAI choice with "MC voice runs on OpenAI for now." The menu was not changed, because hiding Grok there also hides Grok typed chat. The walk page still says calls stay on OpenAI when the walk is the path and the menu shows Grok.

**Review point R4.** Moving Dev onto the direct path does not newly fix the filler and confirmation loops that took production off that path on 26 November. Short answers, stale notices, and spoken card ids were already on main. The empty-subject guard is new. Reviewers should say whether Dev may take the direct path before a spoken test, or whether Dev should take sections 1–3 on the walk first.

**Review point R5.** The cos-scheduler flags admit Chief of Staff's direct voice on a staging scheduler. Her card and rules are untouched. Reviewers should check that a staging scheduler which was not already admitted does not start a second voice behavior the owner has not heard.

## 5. Persona and voice register

`python3 scripts/registers/persona_voice_register.py` writes `docs/registers/`. One page for Guild, Chief of Staff, Mein Deutsch, and Meu Português, plus an overall view. Pages are generated. A test fails if the page and the generator disagree, if a pinned card has no `CHANGES.md`, or if the columns differ. Production paths are read from compose assignments (`KEY=value` or `KEY: "value"`), not from comments. The test expects production paths to differ today (Guild walk, Chief of Staff direct) and Dev paths to match. A persona or voice change remains a new release folder plus a pin change.

Chief of Staff releases 0.1.0 through 0.1.7 now have `CHANGES.md` taken from each manifest's `spec` field. German and Portuguese have no `voice.json` pin. Their pages say the learner chooses OpenAI or Grok on the practice page. Guild Operate was not given a link. ARCHITECTURE names `docs/registers/`.

**Review point R6.** The register location was a proposal. It is built at `docs/registers/`. Reviewers should say whether that location stands, and whether the twin check should keep failing while production paths differ.

## 6. Tests do not start the live Telegram poller

Issue 767. `tests/conftest.py` sets `DISABLE_TELEGRAM_POLL=1` before other imports. A session fixture fails if a live thread named `tg-poll` remains at the end. Chief of Staff's poller code was not changed.

## 7. Documents

README and both ARCHITECTURE sentences now say Chief of Staff and the language domains choose the voice model, Dev Master Craftsman uses that path, and production still holds his calls on OpenAI until the owner releases it. Protected PDFs are unchanged until `scripts/docs/publish_key_docs.py` is run on the owner's word.

## Tests already run

On the machine that built the branch, with no live provider call:

- `tests/guild/shop_floor/test_voice_walk.py`, `tests/guild/shop_floor/test_voice_ask_guard.py`, `tests/registers/test_persona_voice_register.py`, `tests/realtime_voice/test_spoken_labels.py`: 29 passed.
- `tests/realtime_voice/test_no_copy.py`: 26 passed.

`tests/guild/shop_floor/test_mc_compact_controls.py` did not collect in that virtualenv because PIL is missing. That import failed before these edits. Reviewers should run the touched folders in an environment that has the project dependencies.

## What a reviewer is asked to answer

1. R1 through R6 above, each as accept, change before Dev, or reject.
2. Whether any instruction added here makes ordinary talk wait for a confirmation. The intended answer is no: confirmation stays on a Decision, a Task, a send card, or a direct-path action. Lookups and conversation do not wait.
3. Whether the checkpoint or the longer opening prompt is allowed to add latency on the speech path. The checkpoint is not awaited. The card and the recent-talk block are sent once, when the call starts.
4. Whether Dev is updated only after this review, by recreating the portal from `docker-compose.staging.yml`, and only on the owner's go. Production stays the walk until a later, separate approval.

## Spoken check, after Dev is actually updated

Not part of this review, and not authorized by it. When the owner has updated Dev and is ready to speak:

- Talk for a minute about the work, with no ticket and no message. The partner answers in his own manner and does not ask for a confirmation.
- Ask a status question he can already answer. He answers without asking to confirm.
- Ask him to create a ticket, or to tell Claude Code a full sentence. He asks once. Confirm in the way this spec's review leaves in place. The ticket or the message exists only after that, with a receipt.
- Say only "Notify Claude Code of a defect." Nothing is sent. He asks for the sentence.
- End the call mid-sentence after at least one checkpoint, call again in the same conversation, and ask what was just said. The saved turns are there. Another conversation's call is not.

Filler and confirmation loops from 26 November are not claimed fixed by this document. The spoken check is the evidence.
