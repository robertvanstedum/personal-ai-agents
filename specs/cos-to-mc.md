```
Initiative:   None assigned; repository issue 991
Serves:       issue 991, "Hand-over from Chief of Staff to Master Craftsman loses what the owner meant", as opened on 26 December 2026
Purpose:      Master Craftsman receives what the owner meant when the owner speaks to him through Chief of Staff
Departs:      Replaces one built rule, by issue 991: the delivery carried only the words after "MC"; it now carries the whole message
Supersedes:   None (the hand-over had no spec; its rules stood in the code)
Status:       draft, built; the part "While he is busy" not yet run on staging   Author: Claude Code   Date: 26 December 2026
```

# From Chief of Staff to Master Craftsman

## 1. Intent

The owner talks to Chief of Staff and says "ask MC to do it". Master Craftsman must then know what the owner said and what "it" is. We know it works when the four sentences in issue 991 arrive whole, with the exchange they lean on, and Chief of Staff's account of what went matches the record.

## 2. The path

```mermaid
flowchart LR
  O[Owner's message in Chief of Staff's chat] --> T[cos_send_to_mc, no text from the model]
  T --> H[Host reads the saved message and the last exchange]
  H -->|signed, once| D[Master Craftsman's internal door]
  D --> N[His note, whole, and each quoted message as its own note]
  N --> A[One Master Craftsman turn]
  A -->|signed| R[Answer as a note in Chief of Staff's chat]
```

| Part | File | Service that runs it |
| --- | --- | --- |
| Reading the message, choosing what to attach, the receipt | `domains/cos/mc_send.py`, `core/owner_referent.py` | `cos-scheduler` |
| The line that tells her a name is an instruction | `domains/cos/confer_service.py` | `cos-scheduler` |
| The tool's description | `docker/cos-agent-a/plugins/cos-bound/index.mjs` | `cos-agent-a` |
| The door, the platform block, the relayed answer | `minimoi_portal/guild_ui/cos_delivery.py` | `portal` |
| Which of his words may ask an agent | `core/mc_tools/service.py`, `minimoi_portal/guild_ui/mc_tools_wiring.py`, `agent_ask.py` | `portal` |

## 3. What is built

**His words.** The delivery holds his whole saved message, character for character. The model supplies no text and cannot. Up to 4,000 characters, which is what the notes table holds for an owner. A longer one is refused and he is told; his words are never cut. When he says a plain yes to Chief of Staff's offer to send, what goes is his message before the yes, as before.

**What counts as telling her to send.** The sentences that counted before still do. New: opening the message by speaking to Master Craftsman by name ("Master Craftsman, I want your view on …"), also after "No," when that corrects her. The rest must be said to him: it says "you" or "your", or it is a request or a question. Not counted: "No, don't send it", "No, MC, never mind", a sentence about him, a message that says to keep it between them, and anything quoted, fenced or indented. A name at the end ("What do you think, MC?") does not count yet.

**What goes with it.** Nothing, when his message stands alone. When it leans on something earlier ("it", "this", "that", "the same", "what I asked", "my question", "your opinion") or names no subject ("for a technical evaluation?"), the last exchange goes: his earlier message and Chief of Staff's reply to it, oldest first.

- "My last message", "my question" or "what I asked" alone brings only his. "What I asked and your opinion" brings both.
- An earlier message that itself only told her to pass something on is skipped, so "what I asked" after "send this to MC" is still the question. The search goes back six turns.
- After a yes to her offer, her offer goes, and the exchange before it when his question leaned on one. That is the most: three items.
- Each item is cut visibly at 3,000 characters.

The reading of "leans on" is generous on purpose. A false match adds a labelled quotation; a missed one loses what he meant.

**When nothing is there to attach.** A message that is only a pointer ("send this to MC") is refused and he is asked, as before. A message that only leans on something is sent, and the receipt says what did not go and why.

**The receipt.** It names each attachment by author and time, says if one was cut, and says what was not attached. Master Craftsman's door returns how many it kept; if that does not match, the receipt says the attachments are not confirmed. The result tells Chief of Staff to say exactly this, and that nothing she writes in the current reply went with it. So "add your opinion too" carries her earlier reply, not a new one.

**What Master Craftsman is told.** A platform block says that this is the whole message to Chief of Staff, that he answers himself, evaluations and reviews included, and that he asks which agent only when the owner's words name or ask for an agent. It also says not to guess from statuses in the same turn. The cause was elsewhere: the description of `minimoi_agent_request` and the front-door card of his persona both say that a review he asks for goes to a builder. Neither was changed; the block settles it for messages that come this way.

**Who may be asked.** The check on the owner's own words reads only the part he says to Master Craftsman, found with the same grammar Chief of Staff uses. "Tell MC to ask Codex: …" asks Codex. "Ask Codex to check the lock. Tell MC the kiln is ready" does not. Quoted items never name a recipient. They go along to the agent, sharing the room of one request; if his message leaves no room for them, nothing is sent and he is told.

**Correction notes.** Master Craftsman's `capture` block and its count line are left out of the answer shown in Chief of Staff's chat. His own history keeps them unchanged, folded on his page, and the judgment store reads them there.

**Unchanged.** Private conversations and meetings send nothing. A message Master Craftsman relayed cannot go back. One delivery for each message to Chief of Staff, recorded before it is sent; an unknown outcome is never sent again.

### While he is busy

*The fault* (issue 991, found on staging). Master Craftsman takes one hand-over at a time. A second one was accepted, Chief of Staff said it was sent, and only then his worker found him busy. It ended as not sent, reason `busy`, and nothing waited. The cause: a turn needs two claims, the turn record and his one in-flight slot. The record may admit two of the owner's turns in two chats; a turn on this path runs only when no other one does. Only the first claim was taken before "accepted" was said.

*Now both are claimed at the door,* before anything is kept and before it answers. So each hand-over has one of two outcomes at the moment of sending:

- **Accepted.** He has it, and no other turn can take his attention before it runs. The claims are given back when it ends, however it ends.
- **Refused as busy.** Nothing of it is kept on his side. Chief of Staff is told that it did not go, is not waiting in line and will not be sent by itself, and she tells the owner. The same holds while the owner is in a turn with Master Craftsman himself.

Of two that arrive in the same moment exactly one is accepted.

*Sending it again.* Nothing retries by itself, and calling the tool again in the same reply returns the same refusal without sending. When the owner writes "Ask MC again" in that chat, the refused message goes, whole, with what was attached to it. It goes as the same delivery, under the same identifier:

- Only a refusal that recorded nothing on his side and passes with time is sent again: he is busy, other messages wait first, or he is paused. What was sent, or may have arrived, never is.
- His side knows a delivery by its identifier. If it already has it, it says so and starts nothing. So one message reaches him at most once, however often it is asked for.
- It must be the newest hand-over of that chat, at most six messages back, and the words must say only that, with his name in them ("Ask MC again", "send it to Master Craftsman again, please"). Anything more is a new message. An opening such as "CoS," or "just" is not anything more.
- If he is busy again, the next "Ask MC again" still means that first message.

*When nothing is waiting.* On staging a second "Ask MC again", after the retry had gone and been answered, reached Master Craftsman as a new message of three words. Now those words alone are never a message to him. If no refused hand-over can be sent again, nothing goes and nothing is recorded. Chief of Staff is told that nothing is waiting, and how the last hand-over of that chat ended as far as the records show: delivered, delivered and answered, not answered, not confirmed, not delivered, or too far back to send as it was. The rule is the same for every wording above, so "send it to Master Craftsman again" does not send the last exchange a second time. To send something new, the owner writes it, or "send this to MC". Two kinds of message are handled as before: "Ask MC again" followed by a request goes whole as a new message, and "Yes, ask MC again" to Chief of Staff's own offer sends the question she offered to send. "Ask MC once more" is not among the wordings and is still a new message.

*Why not a queue.* The owner's own waiting messages have one, but his page works it off, and it holds identifiers only. A hand-over would need its attached messages and its platform block kept, a worker that sends it later, and rules for a chat that has moved on or been paused in between. A message could then go long after he asked. A refusal in the same reply is true at once, and he decides.

## 4. The delivery format

`minimoi.cos.to_mc/3`: `delivery_id`, `words`, `attachments` (a list of up to three), `origin`, `source`. Each item keeps the five fields it had: author, label, text, whether it was cut, full length. A list was chosen over one combined text because each message keeps its own author, its own cut and its own note in the record. The door also takes `/1` and `/2` (one item), so an old delivery can be replayed.

The two sides are separate containers, so during a release they differ for a while:

| Chief of Staff | Master Craftsman | What happens |
| --- | --- | --- |
| new | old | The old door refuses `/3` before it keeps anything. She is told that nothing arrived and that he can send it again in a new message in a few minutes. Nothing is retried by itself. |
| old | new | Works as it did before the change: the words after "MC" and at most one item. |

Releasing `portal` before `cos-scheduler` avoids the refusals. The refusal at the door is `portal`'s: with an older `portal`, a second hand-over can still be accepted and lost.

## 5. Telegram

A Telegram message has no conversation record here. His whole message goes, and speaking to Master Craftsman by name works in the tool. Nothing earlier can be attached: a message that leans on something goes with a receipt that says so, and "send this to MC" is still refused. For the same reason "Ask MC again" cannot find a refused message: he is asked to write the whole message again. The line in the turn that reminds Chief of Staff to send is given only in her web chat.

## 6. The other direction

Master Craftsman has no tool that sends the owner's words to Chief of Staff, so there is nothing to mirror there. His own hand-over is to the agents (`minimoi_agent_ask`). It already sends the owner's whole message. The shared list of pointers gained "what I asked" and "my question", so both sides attach the item for those words. It still attaches one item, not the exchange.

## 7. Not built, and not proved

- No queue: a hand-over that finds him busy does not wait, and Chief of Staff is not told when he is free.
- "Ask MC again" reaches the newest refused hand-over of the chat only. An older one has to be written again.
- An accepted hand-over can still end without an answer, for example when its route is refused or his runtime fails. Then a note in Chief of Staff's chat says so. It is not sent again by itself.
- The in-flight slot is one process's own. The turn record is shared, and it settles two turns in the same chat; with more than one `portal` process, two chats could again both be accepted. One process runs today's door (`minimoi_portal/guild_ui/cos_delivery.py`).
- The hand-over itself was seen on staging on 26 December (issue 991, points 1 to 6). Not shown there: Telegram, a yes to Chief of Staff's offer, and the correction note left out of the relayed answer.
- "While he is busy" is not run on staging or with a real model. Only that can show whether Chief of Staff says plainly that a message did not go, and whether she calls the tool on "Ask MC again".
- Nothing on the host checks Chief of Staff's sentence about attachments against the receipt; she is told, not prevented.
- `docker/cos-agent-a/COS_AGENTS.md`, "Sending to MC", still describes the older rule (one latest message; no mention of speaking by name). It is a persona source and changes with the persona.
- The words that lean are read in English. Speaking to him by name also works with German and Portuguese "you".
- In the Guildhall, the folded correction note still leaves a count line that ends in a full stop visible (`rooms.js`).

## 8. Checks

`tests/cos/test_cos_send_to_mc.py` holds the sentences of issue 991, the declines, the receipts and the mixed versions. `tests/guild/shop_floor/test_cos_delivery_real_turn.py` runs a delivery through the real door, notes and turn, and a second one while the first is being answered. Both files hold section 3's part on a busy Master Craftsman: two at once, the same one twice, and the retry when he is free. `tests/mc_tools/test_agent_ask_tool.py` holds who may be asked.
