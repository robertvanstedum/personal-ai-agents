# Spec 770 — Approval on voice, and Send now

**Version:** 0.2 · **Date:** 3 December 2026 · **Author:** Grok · **Decision owner:** the owner
**Status:** The specification was signed off. Slice 1 was corrected (review B1 to B6), merged, and released with production still on the walk. This revision records slice 2 as posted for review. It does not approve a Dev update of this revision, a merge, or a release. Merging this slice releases production. Slice 3, Send now, is built (corrected 23 December 2026; rules 12 and 13 amended the same day by SPEC_CONFER_INFLIGHT_NOTES v0.6 section 5, built in `specs/in-flight-notes.md`).

Version 0.1 was the draft at `d46124cb`. This version applies the review's changes C1 to C7, the owner's decision that Send now stops a typed reply without forgetting it, and the three-slice build order. Where 0.1 differs, this version wins.

The companion document `docs/specs/spec_770_voice_and_persona_bundle_2026-12-03.md` describes what is already on the branch. This document is the contract for the flow that is not built yet.

## Build order

The specification is signed off once, before slice 1. Each slice is its own commit or commits on `grok/770-voice-dev`, with its tests. Claude Code reviews that diff before the next slice starts. Production does not change. Dev may take slice 1 for a spoken try while slices 2 and 3 are built, only on the owner's word.

| Slice | What gets built | Waits on |
| --- | --- | --- |
| 1 | Save for approval, the action shown in chat, and approving it by typing, by voice, or by the button. Master Craftsman and Chief of Staff, on the shared direct voice path. Includes C1, C2, C3, C4, C6, and C7. | This specification signed off |
| 2 | Production Master Craftsman moves to `MINIMOI_MC_VOICE_PATH=direct`, so the Voice menu chooses the provider. The walk stays the fallback when that value is `realtime`. The walk keeps the same save and approval, C5, and the instruction order (rules, then the card). | Slice 1 reviewed |
| 3 | Send now, in both chats, including the rule that a stopped reply is not forgotten. | Slice 2 reviewed |

Slice 2's Dev check can still start the walk. The staging compose sets `MINIMOI_MC_VOICE_PATH=${MINIMOI_MC_VOICE_PATH:-direct}`, so Dev's default stays the direct path and `MINIMOI_MC_VOICE_PATH=realtime` starts the walk for that check. Slice 2 also sets production `MINIMOI_MC_VOICE_PATH=direct`. That file change is not live until this branch is merged, and merging releases production.

## What the owner is signing

Master Craftsman and Chief of Staff stay conversational thinking partners. A call is a low-latency conversation. A lookup is answered. Preparing a draft is not the same as changing something. Work that changes something waits until the owner has approved the text that will actually be used. He can approve on the call, or later in that same chat, including while the call continues.

Send now is how a typed message gets in without waiting for the running reply to finish. It stops that reply because the new message may change what the reply should be. The earlier work is not forgotten.

## Rules

1. **Save the text that will be used.** On a call, work that changes something becomes one pending action. The partner says the command he would approve, "Saved for your approval: to Claude Code, check the voice on Dev." The saved words are that command, not his sentence to the partner. Approval is bound to that recipient and that command. The row names which Claude Code receives it. A task the managed helper cannot do, one that needs a browser, a host, or a call, is not sent to it, and he is told that it is still waiting. No card id is spoken, and there is no second spoken question. The action appears in that conversation's chat within two seconds, while the call continues. It does not expire in minutes. It stays until it is approved, changed, or dropped.
2. **Preparing is not changing.** "Do this ticket" or "make a spec" does not approve a blank check, and it does not ask for two yeses. The request runs at once as a draft turn. That turn may propose and may not execute. The pending action is the partner's own proposal, with the real title and body: Master Craftsman's tool proposal, or Chief of Staff's task proposal. One approval, of that text. A message to Claude Code, Codex, or Grok is different: his own sentence is already the text, so no draft turn runs, and that sentence is the pending action.
3. **One approval, bound on the server.** Approval is bound to that action's id and the exact text. A typed remark that is not an approval approves nothing. An approval of an action that is gone runs nothing and says so. An edit drops the old action and creates a new one. The old id cannot be approved.
4. **A bare yes is only for the moment he was just asked.** A bare spoken yes approves only as his next utterance after "Saved for your approval," inside the answer window already used on the direct path (`ANSWER_S`, 30 seconds from the line starting to play). After that, on the call, it takes approval words: "approve it," "approved," or "send it." A bare typed "yes" approves only when that action is the last thing shown in that chat. Otherwise it takes "approved," naming which, or the button. A "yes" to a later question does not run an older action.
5. **The same words for every kind of waiting item.** He does not learn a different yes for a send card, a tool proposal, a task proposal, a walk hold, or a voice action. They appear in the one list for that conversation and take the words in rules 3 and 4. The table below says what the store does with each mechanism that already exists.
6. **Typed approval is the same chat.** "approved" approves when exactly one action is waiting and it is the last thing shown, or when his words name which, or when he approves all in words that say so. The button beside an action approves that one. This works minutes later, and during the live call.
7. **Send now does not steer.** A Send now message is not injected into a reply the model is already generating. He is not told that the running reply consumed it.
8. **Send now during a typed reply stops that reply.** The reason is that his new message may change what the reply should be. The stopped request and the partial reply stay in the conversation the partner reads on the next turn, marked stopped, not complete. The partner answers the new message knowing what it was doing and how far it got, and treats the new message as new information for the work in hand. It carries on with the earlier work in that light, unless his message says to drop it. Work the stopped reply had already done stays done and is not repeated. Work it had not finished is neither lost silently nor redone silently: the next reply says in one line what was left. A proposal or pending action waiting for approval is not approved or cancelled by the stop.
9. **Send now during a voice turn runs beside the call.** The call is not ended, paused, or restarted. The typed line is kept in the thread at once and is known to the voice as the owner's words. Speech already coming out is not cut off. The partner takes up the new line at the next natural point.
10. **What an approval does while something else is running.** An action the platform runs itself, such as a message to an agent, runs at once, beside a typed reply or a call. An action that needs the partner's work runtime is accepted and bound at once, shown as "approved, runs next," and runs when that runtime is free. It does not join the running turn and it does not cancel it. Beside a call, both kinds are fine: the voice model is not the work runtime, so the call continues either way. The partner says it is done only after the app has a receipt, and then only one line.
11. **One changing action at a time, per partner.** A second approval that needs the runtime waits as "approved, runs next." A platform send does not take that runtime, so it does not wait behind a draft.
12. **Ordinary Send and Send now together.** An ordinary Send during a typed reply is kept at once and offered to the running reply. If the runtime cannot take it, it is held and sent when the reply ends. It never stops the reply. Send now keeps its interrupt and priority. (Changed 23 December 2026, SPEC_CONFER_INFLIGHT_NOTES v0.6 section 5.)
13. **Order on the thread.** Each message is kept when he submits it, so a reload shows the same lines. Display order is: what was already said, the stopped request and its partial, the Send now message, the reply that carries on, then each queued message as it is later sent. States he can tell apart: kept, queued, stopped, sending now, answered. A line is not shown as answered unless a reply was kept for it. One reply may answer more than one of the owner's messages. A reply the runtime ended early to take the owner's message is not shown as stopped. (Two sentences added 23 December 2026, SPEC_CONFER_INFLIGHT_NOTES v0.6 section 5.)
14. **Idempotency.** Each submission has one request id. A repeat, a reload, a timeout, or a failed delivery does not create a second note, a second reply, or a second action.

Rules 7, 8, 9, 12, and 13 are slice 3. They are specified now so the sign-off covers them. Slice 1 does not build Send now.

## What already waits, and what this store does with it

One list per conversation. The same approval words. The existing executor still performs the work. The store is the record he sees and the only door that may call that executor.

| What exists today | This store | In the one list | Approval words |
| --- | --- | --- | --- |
| Send cards (`send_cards.py`) | Wraps the card. A voice-page ask does not also ask for a card id. | Yes | The words in rules 4 and 6. "yes" plus the card id still works as an alias, so an old habit is not a refusal. |
| Master Craftsman's tool proposal (`core/mc_tools/service.py`, `_pending_tool_proposal`) | Wraps it. The proposal is the pending action for a ticket or a file. Approving the list item approves that proposal. There is not a second yes. | Yes | The same words |
| Chief of Staff's task proposal (`domains/cos/task_tools.py`) | Wraps it, the same way. | Yes | The same words. "yes" plus her existing code still works as an alias. |
| The walk's Decision and Task hold (`voice_walk.confirm`) | Slice 2. A task that changes something is his transcript, or the proposal the draft turn returns, not the model's "Task:" paraphrase. A decision that only remembers stays a note and is not in this list. | The task, when it is an action | The same words. The hold's bare yes outside the answer window no longer confirms. |
| The direct path's in-memory waiting action (`direct_host.py`, 30 seconds, lifetime 120 seconds) | Left in place as the spoken answer window only. It points at the durable action. It does not run work by itself, and it is not the record that survives the call. | The durable action, not a second row | A bare spoken yes only inside that window, as rule 4 |

## Safety rule

Nothing that changes something runs without the owner's approval of that action's id and exact text.

The voice model has no action tools on either path. The only function that may start such work is the approval function on the pending-action store. A draft turn may propose and may not execute. Send now of an ordinary message does not call the approval function. Stopping a reply does not call it. A spoken yes calls it only inside the answer window, and only for the action just saved. The store refuses an approval whose text does not match the text that was saved.

A Private conversation keeps nothing. No action is written. The partner says that this conversation does not keep an action.

## Where the store lives

One module, `core/pending_actions/`. Files, not a new database table. Each process writes only the partner it serves.

| Partner | Process that writes | Folder |
| --- | --- | --- |
| Master Craftsman | The portal, which already serves his chat and his voice | The guild data root that already holds his send cards, in `pending-actions/` beside them |
| Chief of Staff | cos-scheduler, which already serves her chat and her direct voice | Her scheduler data directory, outside her runtime's mounts, in `pending-actions/` beside her voice store. The same boundary as `COS_VOICE_DIR`: her runtime does not read this folder. |

The two folders are not one merged list. Each conversation has its own list, read by that partner's chat. A reload on another device reads the same files.

## Architecture

```
 Owner
   |  speaks                         |  types
   v                                 v
 Voice call                      Chat composer
 (direct path; the walk is the       Send | queue | Send now
  fallback when PATH is realtime)
   |                                 |
   v                                 v
 Is this changing work?
   |                |                |                         |                      |
   | no             | a message      | names an agent,         | a ticket or          | approval, or Send now
   | talk, lookup   | Master          | not a ticket or         | a document,          | (Send now is slice 3)
   |                | Craftsman       | a document              | no agent named       |
   |                v                v                         v                      v
   |         Pending-action     Saved (MC) or            Earlier spoken yes     Immediate admit
   |         store              not saved (CoS).         then the turn that     is slice 3
   |                |           Not one unseen yes.    already works
   |                |
   +---- approve ---+---->  Platform send, at once
   |
   |   No arrow to the partner work runtime in this slice.
   |   A ticket or a document is not parked here, so approving
   |   a row in this store does not file one.
   |
   +<--- receipt, only after a platform send ----+
   |
   +------->  Chat thread
   |
   +------->  Voice, one line, only after the receipt
```

- **Is this changing work?** The deciding step has four ways out. A lookup, a status question, and ordinary talk are not pending actions. The partner answers them. A message to Claude Code, Codex, or Grok, with words beyond an empty subject, is an action whose text is his sentence, and only Master Craftsman saves it. He sends it. Chief of Staff does not: she has no sender, and she says "Master Craftsman sends messages to those agents. Nothing was saved here." A line the send grammar misses that still names one of those agents, such as "Loop in Codex on the release plan for Friday.", is the same save. It is not sent on one spoken yes he has not seen. A question that names an agent is talk, and it does not arm that yes. A ticket, a specification, or a document that does not name an agent is not recognised as one of these messages. It keeps the earlier spoken yes, then the turn that already works, including that partner's own proposal. Slice 1 does not park it and does not wrap that proposal. On the direct path the server's existing understanding of the utterance makes this choice, and a line already heard as a note or a post-it is not judged again. On the walk, the server's utterance route runs the same parser. The model's own "Task:" line does not make the choice, and it is not the text that is saved.
- **Voice call.** Master Craftsman's direct path is `mc_voice_direct.py`. Chief of Staff's is `domains/cos/direct_voice.py` on `core/realtime_voice/direct_host.py`. The walk is `mc_voice.py` and `mc/voice_walk.py`, built in slice 2. The model talks. It does not act.
- **Chat composer.** Master Craftsman: `mc_queue.js` and `conversation.js`, including the popup. Chief of Staff: the queue in `domains/cos/templates/cos_ui.html`. Slice 1 adds the action row and the button. Slice 3 adds Send now. Both, desktop and phone.
- **Draft.** Not started by this slice. A ticket or a specification keeps today's spoken yes and the partner's existing proposal. The proposal is not wrapped into this list yet, so approving a row here does not file it. When that wrap exists, a specification is written straight away and is not saved until he approves, and a long document is shown as its title and an outline, with the full text behind a link. A draft flag, when a turn is run as a draft, is an argument on that turn, the same way a lookup's read-only flag is. It is not a context variable: the turn's thread would not see one. Bound tools that act are refused on that turn. The draft guard does not cover native write, edit, or exec. The runtime reports those calls and lets them run.
- **Pending-action store.** `core/pending_actions/`. Fields: id, conversation, partner, owner, kind, addressee, exact text, text hash, state, source, created time, and the id of the wrapped proposal or card when there is one. States: pending, approved, running, done, dropped, gone.
- **Immediate admit.** Slice 3. One admission for Send now and for a typed approval during a live turn. It writes the line at once and does not take the queue lock. Master Craftsman's queue is `guild.mc_turn_ledger` through `api._queue_turn`. Chief of Staff's is `History.queue`, at most five, served by `/ui/queue`. Slice 1's typed approval is accepted while a call is up because the voice model is not the work runtime. It does not yet bypass a typed reply's lock. That bypass is slice 3.
- **Platform send.** A message to an agent. The portal sends it. It does not take the partner's runtime.
- **Partner work runtime.** Master Craftsman's turn (`api._answer_turn` and his tools). Chief of Staff's Confer turn (`chief_of_staff._process_confer_turn`). This slice does not call it from the store. One changing action at a time remains the rule for when that arrow exists.
- **Chat thread.** The open page reads the store on its existing refresh, often enough that a saved action is visible within two seconds. The call ending is not what makes it appear.
- **Voice, after the receipt.** The app passes one short outcome into the live call. No receipt, no claim that the work was done.

## The walk, slice 2

Production Master Craftsman uses the direct path (`MINIMOI_MC_VOICE_PATH=direct`), so the Voice menu chooses the provider. The host already admits that path (`MINIMOI_MC_VOICE_DIRECT` and `MINIMOI_GUILD_DIRECT_VOICE_PRODUCTION` are on in the running portal) and `MINIMOI_GUILD_AGENT_REQUESTS` is on in the host file. Slice 2 changes only the path line. It is not live until this branch is merged.

The walk remains the fallback when that value is `realtime` (a rollback, or a Dev check). That fallback still needs the work below. The menu itself does not use the walk.

- The server's utterance route, with the same parser as the direct path, decides whether the utterance is changing work. The model is not the decider.
- The saved words are his transcript. For an agent message, that transcript is the action. For a ticket or a document, the transcript starts the draft turn, and the proposal that comes back is the action. The model's "Task:" or "Decision:" read-back is not the saved text.
- A decision that only remembers something stays a note, written as today, and is not a pending action.
- The walk's instructions are composed as Chief of Staff's are: operating rules, then the card. The card is not rewritten. One length rule remains, the card's. The walk's own manner lines that the card already covers are not repeated. One walk rule is added after the card: on this call he looks things up with the read tools, and nothing is checked for him.
- The conversation composer stays usable while the call is open. The call does not take its lock. If the page hides it today, slice 2 shows it.
- A receipt, a question, or a report is kept in the chat. While he can see the page, that is all. The open call says it, once and in those same words, only when the page is hidden. The call stays open. Nothing is said when no call is open. Words past about 1,500 characters are said up to that point, and the call says the rest is in the chat. This is the same on Master Craftsman's call and on Chief of Staff's call.
- A typed line during the call, and a receipt, reach the live session as data. The server sends one note into the open walk session ("He typed: …" or "The app says: sent.") without ending the session and without turning that note into an instruction to act. The checkpoint and recent-talk behavior already on the branch stays. A checkpoint with fewer turns than the file already holds is refused, so an older post cannot shorten the record. Recent talk still reads one earlier call. Slice 2 gathers the calls of that conversation inside the window, newest last, up to about 4,000 characters, so two dropped calls in a row are both remembered.

## Empty, and correcting a bad line

Nothing is sent before he has seen the text and approved it. The empty rule refuses no words, a lone pronoun, or a short subject with no verb. After one leading article, three words or fewer, with no verb, is empty: "it," "the defect," "a serious defect." A verb is saved even when it is short, so "Tell Codex to stop." is saved and shown. Anything longer is saved and shown, including "Tell Codex the tests fail on main." He drops it if it is wrong. The verb and the name may sit after "could you," "can you," "please," or "I want you to."

He corrects a mistranscribed action by typing "change it: " and the new words, or by the Edit button beside it. That drops the old action and creates a new one with the new text. The old id cannot be approved. Drop is its own button and does not approve.

Test lines, all of them:

| Line | Result |
| --- | --- |
| Notify Claude Code of a defect. | Refused. He is asked for the sentence. Nothing is saved. |
| Notify Claude Code of a serious defect. | Refused. "a serious defect" is an article and a noun phrase with no claim of what to say. |
| Notify Claude Code about the defect. | Refused. |
| Tell Claude Code about it. | Refused. |
| Tell Codex to stop. | Saved, shown, and waiting. |
| Tell Claude Code that the Voice menu offers Grok while the call is on OpenAI. | Saved, shown, and waiting. |
| Tell Codex the tests fail on main. | Saved. Four words after "the", so it is not a short subject. |
| Tell Claude Code the Voice menu shows Grok. | Saved, for the same reason. |
| Could you tell Claude Code that the build is broken? | Saved. The verb is found after "could you". |
| Do this ticket. / Close issue 755. | Not recognised. The earlier spoken yes stands. Nothing is parked. |

The verbs are one set: tell, ask, message, contact, notify, and ping.

## What he sees

| Moment | Chat | Voice |
| --- | --- | --- |
| He asks for a message with real words | The command, who receives it, and a button | "Saved for your approval: to Claude Code, check the voice on Dev." |
| He asks for a ticket or a specification | "Preparing the draft." Then the proposal. A short one shows its title and body. A long one, past about 800 characters, shows its title and an outline, and the full text is behind a link. Nothing is saved yet. | One line that it is saved, once the proposal exists |
| He says yes as his next utterance | That action approved, then its receipt | The call continues. One line after the receipt. |
| He says yes later, or to another question | Nothing runs | The call continues |
| Two are waiting, he says yes | Both still pending | Nothing runs |
| The action is the last thing in the chat and he types yes | That action runs | The call keeps going, if one is up |
| He types yes and the last thing is not the action | Nothing runs | |
| He types approved, or uses the button | That action, as rules 4 and 6 | The call keeps going |
| He types change it, and the new words | The old action is gone. The new text is waiting. | |
| He drops it | Gone. A later approval says nothing was done. | |

## Cases

Each case is one sequence the build must pass, for Master Craftsman and, in the same shape, Chief of Staff, except where the case names the walk.

1. **Phone, then typed approval.** On a direct-path call he says "Tell Claude Code the voice menu still offers Grok while the call is on OpenAI." The partner says it is saved. He ends the call. Five minutes later the chat shows that exact text. He types `approved`. One message is sent. The receipt is in the chat. A second `approved` does not send it again.
2. **Desktop, approve while talking.** The call stays up. The action is on the screen within two seconds. He types `approved` and keeps speaking. One send, one receipt. The call does not stop. After the receipt the partner may say one line that it was sent.
3. **Spoken yes, in the window.** One action was just saved. He says "yes" next. That action runs. He says "yes, and also tell Codex" and that does not approve it.
4. **A bare yes too late.** The partner asks a later question. He says "yes." The saved action does not run. The same for a typed "yes" when the action is no longer the last thing in the chat.
5. **Two waiting.** "yes" and "approved" alone run nothing. "Approve the one to Claude Code" approves that one. "Approve both" approves both. The one that needs the runtime is marked to run when it is free. The button approves only its own action.
6. **A ticket.** Not this slice. He says "Open a ticket for the dropped calls, title and what we know." The line is not parked. It keeps the spoken yes, then the partner's existing proposal. Approving a row in this store does not create the ticket. The document is not saved until he approves that proposal, through the approval that proposal already has.
7. **A specification.** Not this slice, and the same shape as the ticket. "Make a spec of the approval flow" is not parked. When a proposal is wrapped, the draft text is written straight away and is not saved until he approves, a short draft is shown in full, and a long one is shown as its title and an outline, with the full text behind a link.
8. **Dropped call.** The action was saved. The browser dies before End. The action is still in the chat. He approves it later.
9. **Gone.** He drops the action, or it was already approved. A later approval runs nothing and says it is no longer waiting.
10. **Send now during a typed reply.** Slice 3. A reply is streaming. He Send now "Make those three items one Board post-it." The partial stays, marked stopped. The new message is answered next, with the partial still in what the partner reads.
11. **A correction in the middle of long work.** Slice 3. A reply is writing a specification. He Send now "The window is 30 seconds, not two minutes." The partial stays, marked stopped. The next reply uses 30 seconds and carries on with the specification. It says in one line what was left. It does not start a new document and does not silently redo what was already written.
12. **Send now during a voice turn.** Slice 3. He types a correction and chooses Send now. The call continues. The correction is in the thread. The sentence already playing is not described as having consumed it.
13. **Queued and Send now together.** Slice 3. He queues "Add a note of this," then Send now "Ignore that note and answer the first question." The Send now message is next. The note stays queued unless he removes it or chooses Send now on it too.
14. **Send now while an approved action is running.** Slice 3. A platform send is in progress. He Send now "Also ask what version is deployed." The send is not cancelled and not repeated. The new message is kept and goes next, ahead of the queue, when a turn is free.
15. **Walk.** Slice 2. The same as cases 1, 2, 6, and 8 on the walk. The saved text is his transcript or the draft proposal, not a "Task:" line. He can type `approved` in the composer while the call is open.

## Tests

No live provider call.

Slice 1: cases 1 to 9 through the API, both partners, including the six lines in the empty table, a second approval of the same id, a bare yes inside the window, a bare yes after it, a typed yes when the action is last, a typed yes when it is not, a Private conversation that writes nothing, and a draft proposal that cannot execute before approval.

Slice 2: case 15, the walk instruction order, a checkpoint that refuses a shorter transcript, and a typed line delivered into an open walk session without ending it.

Slice 3: cases 10 to 14, in both chats, including that Send now does not approve a pending action and that the stopped partial is still in the context of the next turn.

## What is already on the branch

Kept: the walk speaks from the pinned card, checkpoints, recent talk, the register, and the Telegram poller guard. Slice 2 amends the walk as the fallback this document describes, and sets production `MINIMOI_MC_VOICE_PATH=direct`. That compose change is on the branch and is not released.

The README and ARCHITECTURE sentences on the branch describe Dev. They are not true until Dev is recreated, and they are not part of these slices. They belong to the release that changes production, if the owner still wants them.

## What waits

| Item | Why it waits |
| --- | --- |
| Slice 1 | Corrected against review B1 to B6. Waiting on that review. No Dev update from this commit. |
| Slice 2 | Slice 1's diff reviewed |
| Slice 3 | Slice 2's diff reviewed |
| Dev, for a spoken try of slice 1 | The owner's word, after slice 1 is reviewed |
| Production `MINIMOI_MC_VOICE_PATH=direct` | In this slice's compose file. Live only when the branch is merged, which releases production |
| README and ARCHITECTURE, and their PDFs | The production release, on the owner's word |
| Why the 3 December calls dropped | The production portal log, about 11:05–11:20 Chicago, paths containing `/mc/voice/walk/` |
| Proof that the 26 November filler and confirmation loops are gone | The spoken try on Dev. This specification does not claim they are gone. |

The waiting-notices panel reads this store. Dismissing a notice does not approve the action and does not drop it.

## Sign-off

Claude Code reviews this version and answers on pull request 771 with **signed off** or **changes needed**, naming each change. The owner is told when the commit is posted. Grok builds slice 1 only after the signed-off comment.
