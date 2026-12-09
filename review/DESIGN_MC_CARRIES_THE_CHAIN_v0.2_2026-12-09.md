# Master Craftsman carries the chain: the fixes from the first real run

**INIT-2026-0026 · v0.2 · 9 December 2026 · Author: Claude Code · Decision owner: the owner**
**Status:** design for staging, v0.2 after Grok's review (verdict NEEDS_CHANGES on v0.1; changes taken in, section 6). Slices A to D built, E in build. The owner, 9 December: "you are approved to keep running the scenarios in staging and to fix and deploy as needed. If we need new designs, you can also prepare, review, and build into staging. I approve and accept the risk. I want to see the flow working from the end point of view and we can go back and tune or refactor after."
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

- Three rules from the repository's policy go into staging's installed policy: `github_get_v1`, `open_card_v1`, `initiative_read_v1`, all read-only, tier 1, `current_owner_turn`. The 59 installed rules stay. New revision `mc-staging-20261209-chain-tools`, digest from `core.mc_tools.policy.digest_of`, authority record quoting the owner's 9 December approval, both files backed up first. The script validates the new pair in the portal's own `compile_policy` before it installs anything (62 rules, valid, checked on staging 9 December). The portal rereads the policy when a file changes: no restart.
- The portal's `PARTNERSHIP_EXECUTOR_PROFILES` moves from the fakework profiles to `config/partnership/executor_profiles.json`. The release script allows exactly this one environment change, checks it is in the render, and puts the old value back on restore.
- The real profiles send a build card to Claude Code (subscription) and a review card to the other family's seat, Codex. Codex is at its limit until 11 December and OpenAI is off on staging, so for this run reviews go to Grok through Master Craftsman's agent request (the ledger), not through a review card.
- Breaks 1 and 8 (part). Chief of Staff: no change.

### B. Say which worker really took the job (built)

- `find_work.worker_words(card)` names the card's actor and route from the admission record; a simulated worker is said plainly: "a simulated worker (fakework). No model runs and nothing is built or reviewed". The delegate result and each step in `minimoi_task_list` carry it, and the delegate result tells Master Craftsman to repeat it.
- Break 8.

### C. Whole reviews, with a link (built)

- No new tool and no new policy rule (review point C). The report Master Craftsman reads in its turn is the ledger's whole result (up to 16 KiB, was 3,000 characters); the false note "the whole text is in the conversation" is gone.
- An owner-only page shows the whole report as plain text: `GET …/conversations/<cid>/agent-requests/<rid>/report`. The conversation note links to it, and the turn gives Master Craftsman the link as platform text, outside the agent's own words, to pass on with its summary.
- Breaks 6, and 3 for reviews. Chief of Staff: its agent requests use the same ledger and the same report page; its turn text is a follow-up.

### D. Changes in tracked work reach Master Craftsman (built)

- At the start of each turn, one block names what changed in its tracked work since its last confirmed answer, read from the same record as `minimoi_task_list` (`work_changes.py`): a proposal the owner confirmed, a task's new state, a step's work card (approved, handed over, lapsed), who does it, and work a step returned that waits for Master Craftsman to accept or review. The first turn records a baseline and names nothing; what is named is marked as told only when the answer is confirmed.
- **Break 9, cause corrected.** Staging's worker log shows the card handed over at 06:52:35 and the step's work submitted at 06:52:41, seconds after the owner's approval. The 15-minute window was not the cause: the step had returned (simulated) work that nobody accepted, and nothing told Master Craftsman. D's block now names exactly that. The approval window stays as it is; if a real run shows lapses, one shared duration replaces the seven places that check it (review point D lists them).
- Every approval Master Craftsman asks for comes with one link: in F.
- Breaks 7 and 9.

### E. Woken when work ends (in build)

A finished job or a returned agent report starts one Master Craftsman turn in the conversation where the work was asked for.

- **The turn speaks only (review point E).** It is the reviewed "voiced platform outcome" path: `g.mc_platform_outcome` set and `run_mc_turn(..., voice_only=True)`, so the tool binder returns no binding and Master Craftsman has no tools at all in it; JOB and ASK lines and deliveries are off. A full turn was rejected: several write tools do not check the owner's words, and the policy's `origins` are fixed when it is compiled. The note that starts it is the platform's, never the owner's.
- **Triggers:** the portal's job manager when a job reaches an end state, and the request ledger's `result` events for requests Master Craftsman sent, read in the job manager's existing pass. No new timer.
- **Limits:** one wake per finished item (remembered in a file), never while a turn runs in that conversation (it waits for a later pass), nothing older than 24 hours, at most 10 a day, switch `MINIMOI_MC_WAKE=1`, off by default. A wake's own answer never causes another wake.
- **What it says:** what ended, what it found, what it proposes next, with links, and that it cannot act in this turn; the owner answers in chat as usual.
- Chief of Staff: E2, after Master Craftsman's side has run once on staging (twins rule, recorded as a follow-up).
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

## 5. Open points (answered by the review)

1. Is a platform turn with no owner authority safe as described, or does any tool decide authority from something other than the owner's words?
2. D's window: is "until handed over" right, or should the approval simply not expire on staging?
3. Should the wake worker live in the portal (as the door from Chief of Staff does) or in the supervisor?

## 6. Cross review

**Reviewer:** Grok (Codex is at its limit until 11 December). **Verdict on v0.1:** NEEDS_CHANGES. **What changed in v0.2:**

- E: no full Master Craftsman turn on a wake. Write tools that do not check the owner's words (withdraw_gap, publish_update, agent_request_withdraw, revoke_preference, helper_review, task submit/accept/adopt) could act, and loops were possible. v0.2 uses the voice-only platform-outcome turn with no tools, a platform-authored note, and one wake per item.
- D: Grok listed the seven places that check the 15-minute window (service, worker, harness_port, dispatcher store with its one-minute floor, find_work, tasks_owner_api, switch_over) and advised one shared duration. Staging's log then showed the window was not break 9's cause, so v0.2 leaves it and fixes what was missing (D's block).
- C: no new policy rule without a handler. v0.2 adds no tool; the turn reads the whole result and the owner gets a page.
- A: a real review counts only as an exact `review_verdict/1` result; cards already ask for it.
- F: Grok added the reviewer reading at a commit, the marker copied server-side, and links in tool results. They are in F.

The build (slices B to E) goes to Grok for a review of the diff before the chain is run again.

*Agent: Claude Code · Model: claude-opus-5-5 · Session: MiniMoi design-build, Dec 7-11*
