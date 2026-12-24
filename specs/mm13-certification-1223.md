```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       SPEC_CONFER_INFLIGHT_NOTES v0.8; specs/in-flight-notes.md; specs/mm13-candidate-1223.md; issues 950, 951
Purpose:      Whether the 1.3 candidate does on the staging host what its specs promise, with the evidence
Departs:      Nothing
Supersedes:   None
Status:       certification by Claude Code, not the builder, 24 December 2026 (UTC); second section, for 580585596, and a third on Guildhall meetings, for b4b43c278, added the same day; not reviewed
```

# MiniMoi 1.3 staging certification, commit 649918849

**Verdict: not certified.** Three things the owner would use fail every time they were tried on staging: Send now on
Master Craftsman does not stop the reply, the Files panel cannot load for any chat, and asking Master Craftsman for a
file breaks his reply. The rest of what was tested works.

## What was tested

Read from the host at 00:16 and again at 01:15 UTC on 24 December; no container changed in between.

| Container | Image | Started (UTC) | Revision label |
|---|---|---|---|
| minimoi-portal `671a9fb3178e` | `5c216bb7753d` | 24 Dec 00:09:22 | 649918849 |
| minimoi-cos-scheduler `cb050a647d8d` | `7468e477ff8a` | 24 Dec 00:08:41 | 649918849 |
| minimoi-partnership-tasks `fb7b204f5902`, -worker `9596cafda60d` | `7468e477ff8a` | 24 Dec 00:11:58, 00:12:41 | 649918849 |
| minimoi-helper-ea `3ef6d5a2db28`, -apprentice `7c619f7db04d` | `7468e477ff8a` | 24 Dec 00:12 | 649918849 |
| minimoi-mc-agent `47a5fb517034` | `b24a17663d10` | 23 Dec 22:00:58 | **012a4574c** |
| minimoi-cos-agent-a `f03a89a8b544` | `23666a3e19c0` | 23 Dec 20:26:42 | 012a4574c |
| minimoi-mc-relay `bf77c180e47d` | `3856d0158b2c` | 22 Dec 16:05:26 | eb377ac59 |
| minimoi-model-gateway `64fdd959ef0a` | `41428036c1a4` | 22 Dec 06:40:22 | 61c6ab783 |
| minimoi-guildhall-cos `8036cd09e95a`, -mc `e2b2c3906354` | `5582dd99f5b2` | 22 Dec 20:24 | none |

The two agents, the relay and the gateway are not built from the candidate commit. The certification brief named
360f90c43 for the Master Craftsman agent; the host says 012a4574c.

## Defects

### 1. Send now on Master Craftsman does not stop the reply when any other chat has a line waiting (high)

E3 failed in three runs of three. The first reply ran to its end (60 to 88 seconds) and only then was the second line
answered. The server's own answer to Send now was position 6 and "Kept in priority order. Work already in progress may
still finish." (recorded in the second and third runs).

Cause, confirmed: `send_now.request_stop` asks for a stop only when the line is at position 1 of all the owner's
waiting lines. With one reply per chat switched on (`MC_RELAY_CHAT_PAIR`, on in staging), `TurnLedger._schedule` ranks
a chat that has a reply running behind every other chat's waiting lines. Send now is used only while a reply runs, so
one line waiting in any other chat is enough. Five lines have waited in five other chats since 23 December, 02:17 to
03:11. The real ranking function, called with made-up rows, gives position 1, 2 and 6 for 0, 1 and 5 such lines, and
position 1 in every case with the pairing off.

The five lines expire after 24 hours, from 02:17 to 03:11 UTC on 24 December. After that E3 may pass with nothing
fixed. The interruption itself was therefore not seen working on this build; the ledger shows it working on
21 December.

### 2. The Files panel cannot load for any chat (high; issue 951)

All 110 requests for a chat's files that the portal logged since the promotion, over 20 chats, were answered 503:
"Could not load the list. Files may be saved here; this is not an empty list."

Cause, read from the host and the code: the panel reads two stores and fails if either fails. The saved files in the
database read correctly. The folder of ZIP packages (`/app/runtime/guild/conversations/deliveries`) belongs to user
1000, the portal runs as user 0, and `DeliveryStore` refuses a folder it does not own. Making or downloading a ZIP
package goes through the same check, so it should fail too; that was not run. Whether production has the same ownership
was not checked.

### 3. Asking Master Craftsman for a file breaks his reply (high)

E6 failed in three runs of three. The file was saved and verified, then the relay ended the stream as `upstream` and
the page said: "No answer was saved: Master Craftsman's run failed part way." The turn is left `unknown`. These are the
only three uses of `minimoi_working_write` since 28 November; the nine earlier uses of it or of the export tool that
were looked at were answered. They are also the only three `upstream` endings in the relay's log.

Cause not established. The agent's log says each run ended normally (`stopReason=stop`) a tenth of a second before the
relay reported the error, and the relay does not log the error's text.

With defect 2, the owner is told the work failed and cannot see that his file exists.

### 4. Master Craftsman's build card is not reliable (medium)

B6 passed in two runs and failed in the watcher's run `20261224T002814Z`: he saved the design but filed Build Log item
179 where the build proposal card was expected, twice. Nothing was built. The same reply opens with a sentence about
the Q1 plan outline, which belongs to another conversation.

### 5. Smaller

- Chief of Staff shows a line sent with Send now as "Priority request received · …", not as the owner's message, until
  the answer arrives. E1's first run failed on this. The case was then changed to accept it, because v0.8 asks for his
  own message only for an ordinary line.
- Chief of Staff said "Download delivery is pending" about a file that was already delivered (E9).
- Master Craftsman showed no words of his reply in the first 45 seconds in any replay.

## Existing cases

Full set by hand, run `20261224T001731Z`: 12 pass, 0 fail, 4 skip, 2 manual. Passed: A1, A2, A3, A6, H1, B1, B2, B3,
B4, B6, C1, C2. The watcher's own run after it, `20261224T002814Z`: 11 pass, 1 fail (B6), 4 skip, 2 manual.

Page suites on the Mac: Chief of Staff 42 passed, Master Craftsman queue and Files panel 31 passed. They pass while
defects 1 to 3 exist, because they do not run against the host's queue, folder owner or agent.

| Case | Reason given | Judgement |
|---|---|---|
| A5 walk clock | No route returns the walk instructions without starting a call | True. A unit test covers the text; the host does not. Acceptable |
| A8 fallback line | No fallback happened | True. Unit tests cover the wording. Acceptable |
| B5 ticket card, no | Staging has no repository for issue writes | True, but issue writing is untested on staging. E8 covers "no" on another card. Acceptable if named |
| B7 build end to end | Off: opens a real draft pull request | By design, and 1.3's build path is then unproven on staging. The owner should decide |
| A4, A7 call voices | A person must listen | Still to be done by the owner |

## The 1.3 cases

`tests/uat/staging_uat.py`, E1 to E13, run only when named. `tests/uat/staging_uat_host.py` reads the host's record
after a run. Evidence is in `/opt/minimoi-staging/uat/<run id>/`; the host's half is in
`/opt/minimoi-staging/operators/mm13-cert-1223/host/`.

Runs: a = `20261224T003806Z`, b = `20261224T004929Z`, c = `20261224T010437Z`, d = `20261224T011419Z`.

| Case | What was checked | Runs | Result |
|---|---|---|---|
| E1 | Bears, Chief of Staff, Send now | a, b | Reply stopped and marked unfinished, next line answered once, both times. Run a is a recorded fail (defect 5), b a pass. The answer took 138 and 120 s |
| E2 | Bears, Chief of Staff, Send | a, c | Pass, pass. First reply 48 and 57 s, next 36 and 47 s |
| E3 | Bears, Master Craftsman, Send now | a, b, c | **Fail, three of three** |
| E4 | Bears, Master Craftsman, Send | a, c | Pass, pass. First reply 74 and 78 s; second line answered 67 and 73 s after it was sent |
| E5 | Tools bound and admitted before the reply ends | a | Pass |
| E6 | Files panel | b, c, d | **Fail, three of three** |
| E7 | Shared lookup recorded as done | b | Pass, one call, `done` |
| E8 | Build Log status card, answered no | b | Pass. Item 171 stayed `design` |
| E9 | File from Chief of Staff | b | Pass. Exact text; signed out it is refused |
| E10 | Command first, Master Craftsman | b | Pass. The reply finished, the platform answered alone |
| E11 | Command first, Chief of Staff | b | Pass |
| E12, E13 | Two lines held behind one reply, each partner | b | Pass. Answered together, kept once each after a reload |

No replay was inconclusive. The model shown was "GPT-6 Sol · Plan" throughout. In runs a to d every tool turn bound
early, and there was no `tool_run_not_bound` refusal and no spend record; the spend step is off in both containers.

**Meeting.** H1, B1 and B2 are enough to say both partners are available in a meeting and answer there. They do not
check that each answers exactly once when both are asked together.

## Not checked

- Retry of a failed message: it cannot be provoked on the host without breaking something. The page suites cover it.
- Whether the panel lists, counts and downloads a file, or keeps it to its own chat: defect 2 prevents it.
- Spend accounting, by instruction. Production: not looked at.

## Before the next certification

Fix defects 1 to 3, then run E3 and E6. Run E3 with a line waiting in another chat: without one it does not test the
fault.

# Second certification, 24 December 2026, commit 580585596

**Verdict: certified with named exceptions.** The three faults above no longer appear: Send now on Master Craftsman, the
Files panel and his file reply passed every time they were run. No case failed on the product. The exceptions are listed
below; none is a failure seen on this build, and each is something not proven or a smaller fault that remains.

## What was tested

Read at 01:53 and 02:32 UTC; no container below changed in between. `applied.json` and `DEV.json` name 580585596.

| Container | Image | Started (UTC) | Revision label |
|---|---|---|---|
| minimoi-portal `a7daa117c945` | `19113c31ecb0` | 24 Dec 01:48:05 | 580585596 |
| minimoi-cos-scheduler `68f8e23db4fc` | `ff58d69d502f` | 24 Dec 01:47:24 | 580585596 |
| minimoi-mc-relay `7f27f9c4670a` | `5c219a5423de` (`mm13-relay-file-reply:580585596`) | 24 Dec 01:45:43 | 580585596 |
| minimoi-partnership-tasks `fb7b204f5902`, -worker `9596cafda60d` | `7468e477ff8a` | 24 Dec 00:11:58, 00:12:41 | 649918849 |
| minimoi-helper-ea `3ef6d5a2db28`, -apprentice `7c619f7db04d` | `7468e477ff8a` | 24 Dec 00:12 | 649918849 |
| minimoi-mc-agent `47a5fb517034` | `b24a17663d10` | 23 Dec 22:00:58 | 012a4574c |
| minimoi-cos-agent-a `f03a89a8b544` | `23666a3e19c0` | 23 Dec 20:26:42 | 012a4574c |
| minimoi-model-gateway `64fdd959ef0a` | `41428036c1a4` | 22 Dec 06:40:22 | 61c6ab783 |

The builder's claims, checked: `send_now.py`, `turn_ledger.py` and `relay_v2.mjs` in the running containers are byte for
byte those of 580585596. Nothing changed under `services/partnership_tasks` or `services/helper_seats`, and those
processes load none of the changed modules when they start. The deliveries folder and its files now belong to user 0,
the user the portal runs as.

## Runs

| Run | What | Result |
|---|---|---|
| `20261224T015957Z` | Existing full set | 12 pass, 0 fail, 4 skip (A5, A8, B5, B7), 2 manual (A4, A7) |
| `20261224T015516Z` | E3, E6, E14, E15 | 3 pass; E15 failed by the case's own fault, see below |
| `20261224T020821Z` | E1 to E13 | 13 pass |
| `20261224T022646Z` | E3, E6 | 2 pass |
| `20261224T023012Z` | E14, E15, E16 | 3 pass |

In all of them: no `tool_run_not_bound` refusal, every tool turn bound early, no spend record written. Page suites on the
Mac: 42 and 31 passed. The offline tests of the changed parts: 385 passed, 25 skipped, among them the Postgres tests of
the queue order, which need a database the Mac does not have. The skips have the same reasons and the same judgement as in the first section.

**E3, three of three.** The case now makes its own waiting line in another chat and fails if that line is not waiting
when Send now goes. Each time the server answered position 1 and "Stop requested", the relay logged `stopped`, the reply
was marked unfinished, and the next line was answered once, 44 to 59 seconds after it was sent. The other chat's reply was
not stopped and its waiting line was answered afterwards.

**E6, three of three.** The file is listed, counted on the button, downloads exactly, is absent from another chat, and is
refused through another chat's address. The relay logged each of these replies as plain `done`, not `recovered`. All 146
file lists served since the promotion were answered 200.

**The recovery path, seen live on both partners, twice each.** E14 and E15 ask for a reply that ends with a file link.

- Master Craftsman: the relay logged the append-only error and `recovered: true`. The owner received the whole reply, with
  the link replaced by "(under Files in this chat)".
- Chief of Staff: the scheduler logged the same error, then "the answer was complete and recorded; the runtime's closing
  error is set aside". The owner received the whole reply.

E15's first run was recorded as a fail because the reply held a `file:///tmp` link. The case's own message had dictated
that link word for word, so the check was wrong and was corrected; the reply itself was kept both times.

**E16, new.** Both partners were asked at once in a meeting, and each answered his own question once.

## Exceptions

1. **Chief of Staff still calls a delivered file pending** (small). E9 delivers the exact file and refuses it to someone
   signed out, but his reply says "The platform has not yet confirmed the download."
2. **The Files panel rests on a repair of staging's data, not on code** (could be high in production). Where that folder
   belongs to another user than the portal runs as, every chat's list fails again. Production was not looked at. Check it
   before a promotion.
3. **Three things were tested offline only, or not at all.** The words that tell the owner his file exists when a reply
   still breaks after a save: offline only. ZIP packages from Master Craftsman: not run. Retry of a failed message: page
   suites only.
4. **The build card is not proven reliable** (medium). B6 passed in this run. Of the four runs read in both sections it
   failed one, and nothing was changed for it. His reply in this run again opened with the Q1 plan outline, from another
   conversation.
5. **Issue writing (B5) and the build end to end (B7) are not exercised on staging,** and the call voices (A4, A7) still
   need the owner's ear.
6. **The two agents and the gateway do not come from this commit.** What was certified is this commit with those images.

## Smaller things that still stand

- Chief of Staff shows a Send now line as "Priority request received · …" until the answer arrives (code unchanged).
- Master Craftsman seldom shows a word of his reply in the first 45 seconds of a replay.
- In one E12 run the two held lines were answered in two replies, not one. The first reply had ended as the second line
  was sent. Nothing was lost.

# Guildhall meetings: who can join, who can read a file, 24 December 2026, staging at b4b43c278

Asked by the owner. Cases E17 and E18, one run, `20261224T030712Z`. Four-way room
`fa59083d-1c2d-4f92-8052-6c5af84fca56`; MC and CoS alone `43c7c38b-a697-4e86-b865-04821786a748`. Both cases fail.

| Member | Joins | Answers in the four-way meeting | .txt | .docx | .pdf | .txt in the four-way meeting |
|---|---|---|---|---|---|---|
| MC | yes | no, refused by rule | yes | yes | no | no |
| CoS | yes | yes | yes | yes | yes | no |
| Claude Code | no | no | not testable | not testable | not testable | no |
| Codex | no | no | not testable | not testable | not testable | no |

- **Claude Code and Codex.** Records on staging knows both: approved, proven on 2 October, credentials not revoked, so the page
  offers Invite. Nothing runs that would answer. The staging host has no connector for either. The four connectors on the
  owner's Mac talk to the Mac's own Records and to production. Both invitations timed out after two minutes and no
  question was picked up. No Prove step is involved. `transport_profile.py` has no address for a Mac connector to reach
  staging, so either the connectors run on the staging host or that address is added.
- **Inviting either one costs MC and CoS their access, even if it never joins.** The private-meeting rule counts every member,
  invited or not (`core/room_scope.py`, `room_approval.owner_private`). MC then answers only with a platform line that he meets
  with the owner, MC and CoS alone; CoS still talks, without files or tools.
- **Files against the code.** In the private meeting both partners were given copies: MC's in his evidence folder, CoS's in his
  inbox. In the four-way meeting neither was: `metadata_only`, the file's name and no content. This matches the code. The code
  gives Claude Code and Codex verified copies, by their own credential, once a connector runs; not seen live.
- **MC and PDF.** MC was given the PDF but said he cannot read it. Only Word files get a plain-text copy beside them
  (`mc_rooms_bridge.meeting_files`). Tried once, with a one-page PDF with real text; a scan was not tried.
