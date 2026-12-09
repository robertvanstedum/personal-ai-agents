# Master Craftsman carries the chain: the fixes from the first real run

**INIT-2026-0026 · v0.1 · 9 December 2026 · Author: Claude Code · Decision owner: the owner**
**Status:** design for staging, before review. The owner, 9 December: "you are approved to keep running the scenarios in staging and to fix and deploy as needed. If we need new designs, you can also prepare, review, and build into staging. I approve and accept the risk. I want to see the flow working from the end point of view and we can go back and tune or refactor after."
**Applies to:** Master Craftsman first. Chief of Staff gets the same where a slice touches what both use (noted per slice). Production is not in scope; each production step still needs the owner's word.
**Code facts** are from `origin/claude/replay-b-staging` at `6e1bfd44` (what staging runs) and from staging itself, read 9 December.

## 1. What happened

The use-case thread took issue 821 through Master Craftsman's chat on staging, as the owner: design, review, build. Its notes list 11 places where the owner had to step in (`CHAIN_BREAKS_2026-12-09.md`, in the shared notes folder). In short:

| | Break | Cause, confirmed in the code or on staging |
|---|---|---|
| 1 | Master Craftsman could not read the code, so it designed from the issue text | Staging's installed tool policy (`mc-dev-20261128-team-repositories`) has no rule for `minimoi_github_get`. The repository's policy has it. Seven refusals at 06:43, also `minimoi_open_card` |
| 2 | It chose Codex, which is at its limit, and couldn't tell whether the request landed | Nothing tells it which agents can take work now |
| 3 | Answers name a Build Log item or working document without a link | Links are not part of the tool results it repeats |
| 4 | The reviewer could not open the working document and reviewed the Mac's checkout, which is on a feature branch | The request names the document by id only, and no commit |
| 5 | The review came back and nothing happened | No turn starts when a result arrives (see 11) |
| 6 | Master Craftsman read only the first 3,000 characters and missed the reviewer's main warning | `agent_ask.REPORT_NOTE_MAX = 4000` in the conversation, `REPORT_CHARS = 3000` in its turn, and the note "the whole text is in the conversation" is false. No tool reads the ledger's full result (kept up to 16 KiB) |
| 7 | Building needed approvals on two other pages, and Master Craftsman didn't notice either | Neither approval reaches its turn; an approved card just drops off the waiting list |
| 8 | It said the build went to Claude Code; it went to a simulated worker | The staging portal sets `PARTNERSHIP_EXECUTOR_PROFILES=…fakework.json`. The delegate result names only the seat (`claude-code`), never the card's actor (`fakework`) |
| 9 | After the owner's approval, the card waited for a third step | The card's approval is good for 15 minutes (`APPROVAL_WINDOW_S = 900`); after that the authority must admit it again |
| 10 | The test marker didn't travel into the card | Card text is written by Master Craftsman, without the marker |
| 11 | It can't come back when the build ends; the owner must ask | Nothing turns a finished job or review into a Master Craftsman turn. The parts exist: `jobs._finalize_completed`, partnership `notice()`, the turn path that Chief of Staff's door uses (`cos_delivery._run` → `api.run_mc_turn`) |

## 2. The slices

In the order the chain needs them. Each slice ends on staging with a step of the scenario run again.

```text
  A  settings  -->  B  honest worker  -->  C  whole reviews  -->  D  approvals seen
                                                                        |
                                                                        v
                         F  smaller fixes  <--  E  woken when work ends
```

### A. Settings on staging (no code)

- Add three rules from the repository's policy to staging's installed policy: `github_get_v1`, `open_card_v1`, `initiative_read_v1`. Keep every rule staging already has (its five task rules are not in the repository's copy). New revision, digest and authority record, which quotes the owner's 9 December approval. Backup of both files first.
- Remove `PARTNERSHIP_EXECUTOR_PROFILES` from the staging portal, so cards use the real worker profiles (`config/partnership/executor_profiles.json`: Claude Code on the subscription, $2 cap). It needs the portal recreated by the usual release script.
- Breaks 1 and 8 (part). Chief of Staff: no change.

### B. Say which worker really took the job

- The delegate tool's result and `minimoi_task_list` name the card's actor and route. A simulated worker is said in plain words: "a simulated worker took it; no model runs and nothing is built".
- Master Craftsman's rules: never say who builds before the tool says so; repeat the tool's words.
- Break 8.

### C. Whole reviews, with a link

- A read-only tool `minimoi_agent_request_read(request_id, offset)`: the result of a request from this conversation, about 6,000 characters per call, with `next_offset`. It reads the ledger (`ar.load`). A policy rule beside `agent_request_v1`.
- The turn's status block says how much is left and names the tool, instead of the false "the whole text is in the conversation".
- A page that shows the whole report, for the owner: one link in the conversation note and in Master Craftsman's summary. Owner only, read-only.
- Chief of Staff: its agent requests use the same ledger; the same tool goes to it in the same slice if its adapter exposes agent requests (to check while building).
- Breaks 6, and 3 for reviews.

### D. Approvals reach Master Craftsman

- Once per turn, a line like the one for agent requests: "Since your last turn: the owner confirmed proposal P-…; card C-… was approved; card C-… lapsed and needs a new approval." Marked as told only after the answer is confirmed, so a failed turn tells it again.
- The window: the card's approval counts from the owner's approval until the authority has handed it over, not 15 minutes flat. Kept short where the task never starts. If the code makes that hard, the window goes to 24 hours on staging and the design records why.
- Every approval Master Craftsman asks for comes with one link to the place where it is given.
- Breaks 7 and 9, and 3 for approvals.

### E. Woken when work ends

The largest slice. A finished job, a returned review or a returned helper result starts one Master Craftsman turn in the conversation where the work was asked for.

- **Trigger:** `jobs._finalize_completed` and `_end` (builds, research), the ledger's `result` event (agent requests), partnership `notice()` (task steps). Each writes one wake record: kind, id, conversation, when.
- **One worker** in the portal reads the wake records, at most one turn at a time per conversation, and never while the owner's own turn runs there (it waits). A wake whose conversation is busy waits; a wake older than 24 hours is dropped with a note.
- **The turn:** a platform note, not the owner's words ("Platform: the build of P-JAED ended: …"), run through `api.run_mc_turn` like the door from Chief of Staff. The turn ledger records it as kind `platform`.
- **No owner authority.** The owner-intent check finds no owner words, so nothing that needs the owner's say can happen in it: no send, no approval, no new build, no ticket. Reads and its answer only. The answer says what ended, what it found and what it proposes, with links.
- **Limits:** one wake per finished item; at most 10 platform turns a day per partner on staging; a switch to turn it off. Its cost goes on the partner's own key, as now.
- **Telegram:** only if the result needs the owner (a decision or a failure), by the existing rule.
- Chief of Staff: same mechanism for its own helper and agent results, in the same slice (twins rule); it may follow as E2 if its turn path differs too much.
- Breaks 5 and 11.

### F. Smaller fixes

- **Who can take work now (2):** the agent tool's description and the turn's status say which agents are at a limit and until when (Codex until 11 December, from the agent's own status). A send that is refused says so, and Master Craftsman checks the ledger instead of guessing.
- **The document travels (4):** a review request carries the document's text (to the ledger's limit) and the commit it was written against. The reviewer reads code at that commit, not the shared checkout.
- **The test marker (10):** a marker in the owner's message ("[E2E]") goes into every card and job made in that turn.
- **Links (3):** every Build Log item, working document, card and job Master Craftsman names comes with its link.

## 3. How the owner sees it work

The use-case thread runs issue 821 again from the start, as the owner, after each slice that touches its step. Passing: the owner gives the job, answers real questions and says yes; nobody copies a message, chases an agent or calls Claude Code for a rescue. Each run is written down in the chain-breaks file and, at the end, in a report like the replay report.

## 4. What this does not do

- No production change. No database change. The new runner's draft pull request gap stays as it is: builds use `minimoi_delegate_build`, which works.
- No new rights for Master Craftsman beyond what the repository's policy already holds, plus one read-only tool (C).
- Milestone 2 (Master Craftsman judging specs and builds) stays parked.

## 5. Open points for the review

1. Is a platform turn with no owner authority safe as described, or does any tool decide authority from something other than the owner's words?
2. D's window: is "until handed over" right, or should the approval simply not expire on staging?
3. Should the wake worker live in the portal (as the door from Chief of Staff does) or in the supervisor?

**Cross review:** to be done by Grok (Codex is at its limit until 11 December). The verdict and what changed go here.

*Agent: Claude Code · Model: claude-opus-5-5 · Session: MiniMoi design-build, Dec 7-11*
