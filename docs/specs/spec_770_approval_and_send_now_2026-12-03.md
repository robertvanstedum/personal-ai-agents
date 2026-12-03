# Spec 770 — Approval on voice, and Send now

**Version:** 0.1 · **Date:** 3 December 2026 · **Author:** Grok · **Decision owner:** the owner
**Status:** Specification for sign-off. Nothing in this document is built. A comment on pull request 771 that says **signed off** is the only go-ahead to build it. That sign-off covers this specification only. It does not approve a Dev update, a merge, or a release.

This is the contract for the flow added on 3 December: issue 346 (Send now, both partners) and the voice-approval flow in the review of pull request 771. It sits beside `docs/specs/spec_770_voice_and_persona_bundle_2026-12-03.md`, which describes what is already on the branch. Where the two differ, this document wins, and the build changes the branch to match.

## What the owner is signing

Master Craftsman and Chief of Staff stay conversational thinking partners. A call is a low-latency conversation. A lookup is answered. Work that changes something is saved, in the exact words that will be used, and waits for the owner's approval. He can approve by voice on the call, or later by typing in that same chat, including while the call is still going. Send now is how a typed message gets in without waiting for the running reply to finish. An approval uses that same immediate admission. It does not use a second queue.

The rules below are the proposal. A review that says **changes needed** names each rule to change. The build follows the signed text, not this draft.

## Rules

1. **Save, then approve.** On a call, work that changes something becomes one pending action: what it is, who it is for, and the exact text that will be used. Nothing runs. The partner says one short line, "Saved for your approval." No card id is spoken, and there is no second spoken question. The action appears in that conversation's chat within two seconds, while the call continues.
2. **One approval, bound on the server.** Approval is bound to that action's id and the exact text. A typed remark that is not an approval approves nothing. An approval of an action that is gone runs nothing and says so. A pending action does not expire in minutes. It stays until it is approved, changed, or dropped.
3. **Spoken yes is a convenience.** On the call, a bare yes approves the one action waiting in that conversation. With two or more waiting, a spoken yes approves none of them. The chat lists them. He names which in words, approves all in words that say so, or uses the button beside one.
4. **Typed approval is the same chat.** "approved" or "yes" approves when exactly one action is waiting in that conversation. Otherwise the chat lists them and nothing is approved until he names which, or approves all. The button beside an action approves that one. This works minutes later, and during the live call.
5. **Send now does not steer.** A Send now message is not injected into a reply the model is already generating. The owner is not told that the running reply consumed it.
6. **Send now during a typed reply stops that reply and takes the next turn.** The reply is kept as far as it got and marked stopped, not complete. The Send now message is then dispatched at once. Work that reply had already committed stays recorded and is not run again. Work it had not started is not started. A proposal or pending action waiting for approval is not approved or cancelled by the stop.
7. **Send now during a voice turn runs beside the call.** The call is not ended, paused, or restarted. The typed line is kept in the thread at once and is known to the voice as the owner's words. Speech already coming out is not cut off. The partner takes up the new line at the next natural point.
8. **An approval always runs beside**, whether or not a reply or a call is in progress. It does not stop the reply and it does not stop the call. The partner keeps talking. When the app has a receipt, it tells the voice, and the voice may say one line, such as "That's sent." The voice does not say it is done before that receipt.
9. **One changing action at a time, per partner.** A second approval is accepted and bound, and marked so he can see it will run when the current action finishes. It does not join the running action, and it does not cancel it.
10. **Queue and Send now together.** A message sent without Send now stays queued, in the order typed, and goes out when the current turn ends. Send now jumps that queue for that one message. Queued messages stay queued, in their original order, behind it. They are not discarded and they are not sent as part of the Send now turn.
11. **Order on the thread.** Each message is kept when he submits it, so a reload shows the same lines. Display order is: what was already said, the stopped partial if a typed reply was stopped, the Send now message, its reply, then each queued message as it is later sent. States he can tell apart: kept, queued, stopped, sending now, answered. A line is not shown as answered unless a reply was kept for it.
12. **Idempotency.** Each submission has one request id. A repeat, a reload, a timeout, or a failed delivery does not create a second note, a second reply, or a second action.

## Safety rule

Nothing that changes something runs without the owner's approval of that action's id and exact text.

The voice model has no action tools on either path. The only function that may start such work is the approval function on the pending-action store. Send now of an ordinary message does not call it. Stopping a reply does not call it. A spoken yes calls it only when exactly one action is waiting and the yes is a bare yes for that action. The store refuses an approval whose text does not match the text that was saved.

## Architecture

```
 Owner
   |  speaks                         |  types
   v                                 v
 Voice call                      Chat composer
 (walk or direct)                Send | queue | Send now
   |                                 |
   |  transcript                     |  immediate admit
   v                                 v
 Pending-action store  <--------  Approval, if the line is one
   |  save only                      |  else ordinary Send now
   |                                 v
   |                            Stop a typed reply only
   |                                 |
   +---- approve ---->  Partner work runtime (one changing action)
   |                                 |
   |                                 v
   +<----------- receipt ------------+
   |
   +------->  Chat thread (the action, the approval, the receipt)
   |
   +------->  Voice, one line, only after the receipt
```

- **Voice call.** The browser session and the voice model. Master Craftsman's walk is `minimoi_portal/guild_ui/mc_voice.py` and `mc/voice_walk.py`. His direct path is `mc_voice_direct.py`. Chief of Staff's direct path is `domains/cos/direct_voice.py` on `core/realtime_voice/direct_host.py`. The model talks. It does not act.
- **Chat composer.** Master Craftsman: `mc_queue.js` and `conversation.js`. Chief of Staff: the queue in `domains/cos/templates/cos_ui.html`. Today both accept a follow-up only as queued. The build adds Send now on each queued line and on the composer, in both chats, on desktop and phone, including the Guild chat and the Master Craftsman popup.
- **Immediate admit.** One server admission for Send now and for a typed approval. It writes the line into the conversation at once and does not take the queue lock. Master Craftsman's queue today is `guild.mc_turn_ledger` through `api._queue_turn` (`queue: true` returns 202). Chief of Staff's is `domains/cos/history.py` `History.queue`, at most five, served by `/ui/queue`. A voice consult today waits when a turn is busy (`mc_voice_direct.py` `typed_turn`, `WAIT_CODES`). Immediate admit is the bypass of that wait for an approval and for Send now. It is not a second copy of either queue.
- **Pending-action store.** A durable record per action, in the conversation, not the direct path's in-memory waiting action (that one expires in about two minutes and is not this store). Fields: id, conversation, partner, owner, kind, addressee, exact text, text hash, state, source, created time. States: pending, approved, running, done, dropped, gone. An edit drops the old action and creates a new one. The old id cannot be approved. This store is the safety boundary.
- **Stop a typed reply only.** Master Craftsman already has a stop that asks the relay to abort (`mc/streaming.py`, `mc/openclaw.py`). Chief of Staff's queue has no stop today. The build adds one that keeps the partial and marks it stopped. If her runtime cannot abort in time, the late result is kept and marked stopped, and it is not the answer to the Send now message. A voice session is never stopped by this box.
- **Partner work runtime.** Master Craftsman's turn (`api._answer_turn` and his tools). Chief of Staff's Confer turn (`chief_of_staff._process_confer_turn`). One changing action at a time for that partner. A lookup is not this box. It still runs without approval.
- **Chat thread.** The open page reads the store on its existing refresh, often enough that a saved action is visible within two seconds. A phone that opens the chat later reads the same record. The call ending is not what makes it appear.
- **Voice, after the receipt.** The app passes one short outcome into the live call. The partner may say it once. No receipt, no claim that the work was done.

## How a pending action is captured

A line is changing work when it would create, change, close, or send something, including a ticket, a file, a job, a note that is an instruction to act, or a message to Claude Code, Codex, or Grok. A lookup, a status question, and ordinary talk are not pending actions. The partner answers those and does not ask for approval.

On a voice page, the line is parsed once. The action's text is that parse, not a second paraphrase by the model.

- Empty is judged on the parsed text: no substantive words, only a pronoun, or only one noun and no claim. "Notify Claude Code of a defect" is empty. "Notify Claude Code of a serious defect" and "Notify Claude Code about the defect" are empty. "Tell Claude Code about it" is empty. A sentence that states what to say is an action. The five lines Claude Code ran against the branch are test cases. An empty line is not saved. The partner asks for the sentence. Nothing is sent.
- The verbs are one set for both the parse and the emptiness check. `notify` and `ping` are in that set with tell, ask, message, and contact. A line the direct-ask check would accept becomes an action, not a model-turn send.
- Master Craftsman's send card (`send_cards.py`) is not a second confirmation. For a voice-page ask, the card is the pending action. One yes, spoken or typed, approves it. The branch's current behavior, which asks for a spoken yes and then a card id, is removed.
- Chief of Staff has no send-card door. Her changing work uses this same store and the same approval words.
- On the walk, a spoken task is this pending action, not only a register note (`voice_walk.confirm`, topic `voice-task`). A decision that only remembers something stays a note. On the direct path, changing work is parked here instead of running on the first spoken yes. The in-memory waiting action remains for the spoken yes that approves the parked action. It is not the durable record.
- The walk's instructions are composed as Chief of Staff's are: operating rules, then the card. The card is not rewritten. The card's sentence that the rules above decide what acts then points at the rules.

## What he sees

| Moment | Chat | Voice |
| --- | --- | --- |
| He asks for changing work | The action, with its exact text and a button | "Saved for your approval." |
| One action waiting, he says yes | That action approved, then its receipt | He can keep talking. One line after the receipt. |
| Two waiting, he says yes | Both still pending. The list stays. | A short line that they are in the chat. Nothing runs. |
| He types approved, one waiting | That action runs | The call keeps going |
| He types approved, several waiting | The list. Nothing runs. | The call keeps going |
| He types an ordinary line and chooses Send now during a typed reply | The partial is marked stopped. His line is next. | No call in this case |
| He does that during a call | His line is in the thread at once | The call keeps going. The voice knows the line. |
| He types an ordinary line without Send now | Queued, in order, with a way to remove it or Send now | Unchanged |
| The action he names is gone | "That is no longer waiting. Nothing was done." | The same, if he is on the call |

## Cases

Each case is one sequence the build must pass. The partner is Master Craftsman and, in the same shape, Chief of Staff, except where the case says otherwise.

1. **Phone, then typed approval.** On a call he says "Tell Claude Code the voice menu still offers Grok while the call is on OpenAI." The partner says it is saved. He ends the call. Five minutes later, on the phone, the chat shows that exact text. He types `approved`. One message is sent. The receipt is in the chat. A second `approved` does not send it again.
2. **Desktop, approve while talking.** The call stays up. He asks for the same kind of message. The action is on the screen within two seconds. He types `approved` and keeps speaking. One send, one receipt. The call does not stop. When the receipt is back, the partner may say one line that it was sent.
3. **Spoken yes.** One action is waiting. He says "yes". That action runs. He says "yes, and also tell Codex" and that does not approve the waiting one. It is a new line.
4. **Two waiting.** Two actions are in the chat. "yes" and "approved" alone run nothing. "Approve the one to Claude Code" approves that one. "Approve both" approves both, and the second is marked to run when the first finishes. The button approves only its own action.
5. **Dropped call.** The action was saved. The browser dies before End. The action is still in the chat. He approves it later. The checkpoint rules in the companion spec still apply to the transcript. The action does not depend on End.
6. **Gone.** He drops the action, or it was already approved. A later `approved`, a button press repeated, or a spoken yes runs nothing and says it is no longer waiting.
7. **Send now during a typed reply.** A reply is streaming. He sends "Make those three items one Board post-it" with Send now. The partial reply remains, marked stopped. The new message is answered next. Anything the stopped reply had already saved stays. A pending action on the screen is unchanged.
8. **Send now during a voice turn.** He is talking. He types a correction and chooses Send now. The call continues. The correction is in the thread. The partner's next spoken turn can use it. The correction is not described as having been consumed by the sentence that was already playing.
9. **Queued and Send now together.** He queues "Add a note of this" while a reply runs, then Send now "Ignore that note and answer the first question." The Send now message is dispatched next. The note message stays queued and is sent only after that turn, unless he removes it or chooses Send now on it too.
10. **Send now while an approved action is running.** An approved message to Claude Code is in progress. He Send now "Also ask what version is deployed." The send to Claude Code is not cancelled and not repeated. The new message is kept and goes next, ahead of anything still queued, when the runtime is free. He can see that the action is still running and that the new message is next.

## Differences between the partners and the paths

| | Master Craftsman | Chief of Staff |
| --- | --- | --- |
| Production voice today | Walk, OpenAI only (`MINIMOI_MC_VOICE_PATH=realtime`) | Direct path, the provider he chooses |
| Dev voice in the companion spec | Direct path, not yet applied to the host | Direct path |
| Where a typed follow-up waits today | `guild.mc_turn_ledger` | `History.queue`, five messages, `/ui/queue` |
| Stop a running typed reply | Relay abort exists | Must be added |
| Agent-message parse | Send-card parse becomes the pending action | Same store. She has no send-card door. |
| Voice consult while a turn is busy | Waits on the consult line | Her typed voice turn is her Confer turn |

Both paths, walk and direct, use this store and these approval words. The walk does not grow a second provider. Provider choice remains the companion spec's Dev switch, and production stays the walk until the owner releases it.

## What is already on the branch, and what this build changes

Already on `grok/770-voice-dev` and kept: the walk speaks from the pinned card, checkpoints, recent talk, the register, the Telegram poller guard, and the README and ARCHITECTURE split. Production compose stays unchanged.

This build, after sign-off, changes these parts of that branch:

- Walk instruction order becomes rules, then the card.
- A voice-page agent ask becomes one pending action, judged empty on the parsed text. The extra spoken card-id confirmation is removed.
- The durable pending-action store, the chat row, and typed and spoken approval are added for both partners.
- Send now and immediate admit are added for both chats.

## What waits

| Item | Why it waits |
| --- | --- |
| Applying the branch to dev.minimoi.ai | The owner gives the word after the build is reviewed |
| Production `MINIMOI_MC_VOICE_PATH` | A separate release. This spec does not switch it. |
| README and ARCHITECTURE PDFs | `scripts/docs/publish_key_docs.py`, on the owner's word |
| Why the 3 December calls dropped | The production portal log, about 11:05–11:20 Chicago, paths containing `/mc/voice/walk/` |
| A Guild Operate link to the register | Not part of this flow |
| Proof that the 26 November filler and confirmation loops are gone | A spoken check on Dev, after the build. This spec does not claim they are gone. |

The waiting-notices panel reads this store, so a saved action is on the list he already has. Dismissing a notice does not approve it and does not drop it. Dropping is its own action.

## Tests the build adds

No live provider call. The API cases above, including both partners for the approval sequences and both composers for Send now. Also the five spoken lines from the review: two empty "notify" lines, "notify … about the defect", "tell … about it", and one line that states the message and therefore becomes one action. A test that a second approval of the same id does not send twice. A test that Send now does not approve a pending action. A test that a voice session is still the same session after a typed approval.

## Sign-off

Claude Code reviews this document and answers on pull request 771 with **signed off** or **changes needed**, naming each change. The owner is told here when the commit is posted. Grok builds only after the signed-off comment. The build is reviewed before Dev. Dev is updated only on the owner's word.
