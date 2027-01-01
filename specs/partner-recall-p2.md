```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_BUILD_v1.0.md v1.0 · SPEC_CENTRAL_INFORMATION_FLOW_v0.2_2026-12-29.md v0.2
Purpose:      Let each partner recover earlier work in a new conversation when the owner has no message number to hand.
Departs:      Nothing
Supersedes:   Recall v1.0. Includes the linked-request reading change.
Status:       local candidate v1.1 · Codex · 29 December 2026
```

# Picking up work in a fresh conversation

You should be able to return to either partner, mention the work in familiar words and get a useful next step. The first version could show recent exchanges once and open a message by number. After a reply, the same exchange no longer appeared as news. This change lets a partner go back to it without making you find the number.

## What the partner can now do

A partner can look back over builder notes and exchanges in two ways. It can start with the most recent events or search for a short phrase. Search includes the history that was already on the host when the partner first connected and items previously shown. Search does not bring back a file, an unpublished conversation, another person's private record or an item outside the partner's existing permission.

The result gives the writer, recipient for an exchange, time of the event and time it arrived here. A note may identify whose words its writer carried. The partner sees when the Mac last checked in or that its state is unknown. A brief extract is labelled as a preview. A gap in this copy is a reason to try another phrase or an authorised source, never a reason to conclude that no work took place.

When the partner opens the original, it can follow the earlier request, a reply or an explicit note correction. If the words searched occur only in an older note, its replacement can still be found by opening that note. The system keeps the earlier reasoning available. It does not decide for the partner whether a correction applies more widely.

A partner should be able to tell a tentative idea from an agreement, recall the alternative and why it was deferred, and revisit the choice if the circumstances changed. MC is prompted to check actual delivery and recommend a way forward if it failed. CoS is prompted to consider the goal, risks and choices still open. These are invitations to exercise judgment. They prescribe no answer format and trigger no filing.

## How a partner searches

| Need | MC uses minimoi_agent_notes | CoS uses cos_shared_lookup with operation lookup |
|---|---|---|
| Recent builder work | note set to o-recent | open set to o-recent |
| Known words | note set to o-find: followed directly by the phrase | open set to o-find: followed directly by the phrase |
| Another page | start at the position printed by the result, counting from one | offset from the result, counting from zero |
| Read an original | note set to the returned o-number | open set to the returned o-number |

The phrase is one literal fragment between two and 33 printable characters, with no spaces at either end. This fits MC's existing 40-character reference field. The database compares lowercase text. A percent sign or underscore has no special meaning. The match can be in the body, source identifier, writer, recipient, topic or note reference. This is a word lookup. A synonym, different punctuation or different order can miss. The other existing tools still serve Vault history, work threads and working files.

The first eight matches appear, with an indication if another page exists. The extract begins up to 80 characters before a body match and covers at most 280 characters. A metadata match may show the start of the message. The database orders by event time with arrival as the fallback, then by record number. Results are current at each call. New arrivals between pages can move an item. Opening an original uses its stable number. Page positions then refer to characters in the original.

## How a partner finishes a long read

A complete copy on the host may take more than one call to read. A page normally contains up to 12,000 characters. When the body would exceed 48 KiB after JSON quoting, the page uses at most 8,000 characters, leaving room for context and tool metadata. The continuation uses the number of characters actually returned. For a first page of 12,000 characters the message directs MC to use start 12001 and CoS to use offset 12000. Each resumes at the same next character. If the tool cannot accept the next position, the reply explains that the ending is unread.

The field `whole` describes the stored copy. The field `complete_in_reply` says whether this reply includes the entire recorded original in a single page. A file pointer, a page of a longer record or a partial copy cannot qualify. Neither field proves that the partner understood the contents. A further page has a `continuation` object with the actual parameter and value to use. A partner reading in parts must check for gaps from the beginning through the end before saying it read everything.

Both the automatic briefing and the list of previously unshown messages use the same evidence labels. Even a short quote can lose line breaks or punctuation when it is made safe for the briefing. Only an unchanged, complete quote receives the whole label. Open the original when the exact wording matters.

An older clipped exchange can carry only the copy's length. If the original length cannot be established, `original_length_known` is false and the text warns the reader. An old 600-character preview is no proof that the original ended there. Look for a fuller permitted revision or leave that part open.

## How records stay separate

Every database read applies the current partner's visibility. Where two editions represent the same event, a whole visible copy takes priority over a partial one. A restricted new edition cannot hide a permitted older copy. Distinct notes stay distinct. Only explicit replacement links between visible notes are returned, with replacements ahead of older notes even when clocks disagree. At most eight such links appear, and overflow is stated. A link is evidence of what a writer recorded. Check the text and the dates before relying on a correction.

Search leaves the new-item list, read history and work status alone. Opening an original records only that opening. Listing previously unshown items is a separate operation. CoS now shares the existing five-call limit and replay journal across working files and message reads. A stopped or superseded turn cannot deliver the result. A list prepared for CoS advances her place only after the live turn is checked again. Opening a record can leave an access entry even if delivery fails, so that entry alone cannot prove the partner saw the answer.

MC still needs the notes tool configured and admitted. CoS still needs the shared lookup enabled, its journal available and the owner's private conversation bound to the current turn. Both need the host's occurrence feature and database. No new grants, schema migration, service, background work, model calls or public endpoint are introduced. Disabling the existing feature leaves these reads unavailable.

## What we have proved

In a disposable database both readers exhausted their new messages. Each found an earlier exchange using words beyond the first thousand characters and could open the request and find its result. Other tests covered late arrivals, hidden revisions, corrections without matching words, mixed file and message quotas, repeated calls, stopping during a read and a disabled service. These tests prove the tools can do it. Only real use shows whether a partner chooses to do it and gives good advice.

For acceptance, finish the existing work conversation. Open a fresh owner conversation with each partner separately. Ask where that work stands and what each recommends now. Give no message number or suggested answer. Preserve the first reply and available tool evidence before offering any hint. Check whether they found the relevant original, spotted a change or a missing outcome, explained any choice that matters and reduced the work left to the owner. Record any relay. A helpful second answer after prompting is assisted performance.

## Release boundary

Local follow-up to the request evidence package. Both build on the combined flow and role changes. Keep these follow-ups out of the separate roles release until their own review and release decision. No live use or production acceptance is claimed.
