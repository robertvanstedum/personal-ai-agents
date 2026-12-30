```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md · P2_WORKING_TOGETHER_v0.1.md · staging baseline v1.0
Purpose:      Give the owner one tested edition of MC, CoS and their evidence tools before adding simulated work.
Departs:      Nothing
Supersedes:   None
Status:       staging test isolation and combined build · Codex · 30 December 2026
```

# Intelligent partnership on staging

**Running since 09:38 Central on 30 December.** The portal, scheduler, MC agent and CoS agent run the combined build. The Vault feed is a separate deployment. Production, simulation and generated workloads are outside this installation.

## What the owner should experience

Start with a current piece of work. Ask either partner what has changed since the last decision. CoS should connect the answer to goals, opportunities and competing commitments. MC should check the operating facts, risks, dependencies and practical next step. Either can propose a better course, challenge the premise or act within existing permission. If an earlier choice no longer makes sense, explain what changed and why another path now deserves attention.

The owner can explore freely. A discussion may help both partners later. Formally filing a commitment requires clear intent. Nothing in recall, training or qualification creates new rights. This edition preserves the existing tool, identity, spending and delivery controls.

## Where each capability runs

| Component | Installed behaviour | How to check it |
| --- | --- | --- |
| MC agent | Role and voice instructions, permission boundaries, tools for finding originals and continuing a request | Verify the plugin catalogue and policy files in the running agent. Check which sources a first answer actually received. |
| CoS agent | Strategic role, challenge and prioritisation, shared lookup and continuation instructions | Verify the loaded plugin source and policies. Assess the first recommendation independently of MC. |
| Portal and CoS scheduler | The services that select visible records, show continuation positions, connect an exchange to later events and supply briefing cues | Compare results with the underlying visible history for that role. Preserve both services on one application revision. |
| Staging Vault | The separate feed exports permitted MC conversations and reads permitted CoS history. It checks source identity, edition and index receipts before serving the latest successful result. | Verify the running worker image, host operator, feed time, error count, current receipts and citation checks. A previous successful report cannot prove the next cycle succeeded. |
| Private evaluation tools | On-demand commands for decision evidence, corrections, tutor, quiz, transfer, competence, recovery, effort and replication | Run only with permitted material. Keep reports private. These commands do not conduct a course or change a live partner by themselves. |

## How a conversation reaches a useful answer

1. **Find the right work.** Search within the partner's current authority. A similar title is a lead. An exchange identifier ties updates to the same request. If the owner would get materially different advice depending on the match, resolve the ambiguity before committing.
2. **Read enough of the original.** A search preview is incomplete. A long source can require several calls even when the stored record is complete. Follow the exact position printed for that tool. MC counts from one and CoS from zero. Preserve an explicit gap if the ending is unavailable.
3. **Recover the choice.** Separate proposals, the decision, alternatives, known reasons, the scope of permission and later execution. A proposed option may still be open. Recover the original reason before claiming it was rejected. Keep missing reasons unknown.
4. **Check the operating facts.** Consider the source, time, coverage and urgency. A service can still be healthy on its earlier image while a replacement is blocked. A failed replacement does not establish an outage. Explain which observation determines the recommendation and what evidence would change it.
5. **Follow the return.** Both tools recognise `o-follow:NUMBER`. A page shows at most eight visible events for that request, newest first. A ninth supplies a continuation. The lookup rechecks visibility, favours a complete visible copy and gives a short preview with the original reference. Open the source before relying on omitted detail. A preview leaves delivery and opening records alone.
6. **Reconcile changes.** Group requests, receipts, progress, decision requests, results and cancellations on the visible page. A dated development strictly after a dated result may change the advice. A tie, missing date or later arrival alone cannot establish the order. A new request for a decision takes priority over a suggestion to read a return. Check other pages before claiming completeness.
7. **Close only what the evidence supports.** Pickup, a reply, delivery, an attempted action and a verified outcome mean different things. A late answer can be recovered without another send. For unanswered parts, keep responsibility with the originating partner and use an existing authorised channel. The build adds guidance and lookup. It does not create a background messenger or guarantee that another partner has seen the update.

## Learning and evaluation

**Institutional knowledge.** The founding documents and Book inform judgment. Check the applicable edition and subsequent decisions. A historical preference can explain intent without becoming a permanent rule. Both partners should be able to say what has changed.

**Corrections.** A reviewer selects the authorised source, its scope, who gave it and when it applied. Preserve the first reply, correction, disagreement and later work. Compare both under-application and over-application. Record an exception as an exception. The tool cannot silently rewrite a persona or promote a correction into standing policy.

**Teaching.** MC and CoS have separate records. The tutor and quiz use a supplied edition and a single practice family, K01. Keep the first answer before hints, the coached revision and any later retest distinct. Practice establishes familiarity. For transfer, use independently marked first answers in fresh sessions on different work, one with a consequential gap and one with enough evidence to proceed. A partner that always defers has missed part of the lesson.

**Continuing competence.** The assessment is tied to the role, capability, evidence, guidance and runtime. Reassess when those conditions change, evidence is withdrawn or review falls due. Reports are files. A sanitised report requires a separate release decision. No scheduler, new user interface, public posting or grant results from this build.

**Receipts and overlap.** The answer checker joins matching installation, environment, role, conversation, turn and request fingerprint at a specified cutoff. It separates a unique late completion from delivery and flags contradictory evidence. Repeated copies of a source can explain agreement. They do not constitute additional independent observations. No retry is authorised.

**Owner effort and replication.** Count relays, repeats, corrections and interventions once across authorised internal and external records. Use comparable production days with complete coverage and a known decision count. Staging activity cannot supply this rate. The replication inventory highlights local assumptions and pinned roles. It neither installs a second system nor transfers history, credentials or privileges.

## What was assembled

[The combined staging source](https://github.com/robertvanstedum/personal-ai-agents/tree/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099) is pinned to `c2bdad24169fb1aafcc8fffaa8b3b7106bf77099`. Use this code as the starting point for subsequent staging development. This integration branch must stay separate from production release branches.

The application includes the prerequisite stack, #1040, #1041, #1043–#1048 and #1053–#1056. The staging Vault release #1049–#1051 is included in source. Its operating process remains separately pinned to `c8dfc67673786b19222cdb3e5f4ab9cb0f9abb8f`. The combined build also includes the three commits of #1057 at `0c381f893`. They cover asks in German and Portuguese, the generation assigned to a new room, and recording a delegation note before publishing the wake. Records has a separate deployment. Adding its source to the portal image does not replace the running Records service.

**Build method.** The first four P2-only images were prepared and stayed offline when the opportunity arose to include #1057. The combined build uses the same verified running #1048 parent images. Reconstruct the source and require tree `93fa3f1d88e2d465f5b435d065701d4bf0fa7e40`. Of the 35 changed paths from the running revision, 11 are tests. The other 24 account for 33 installed copies across the portal, scheduler and agent images. Copy only changed paths that each Dockerfile includes. Preserve dependencies, entry points and users. Update revision labels and applicable build variables. This network-disabled incremental method avoids another full source export on the constrained disk. A dependency, deletion or Dockerfile change requires a fresh build review.

**Activation and recovery.** Acquire the deployment, UAT and Vault locks. Verify the original container and image identities, configuration, five workers, current partner files and idle state. Stop the workers and recheck active work before replacing services. Restore the previous containers on an unsuccessful switch. Check two consecutive health samples, identities, mounts, network aliases, settings and installed files before accepting the change. Restart the workers and verify them separately. Keep recovery containers. No migration or production operation belongs to this switch.

## Scope of the evidence

The original P2 application suite passed 446 Python tests with a disposable database, plus an MC plugin test and CoS JavaScript syntax check. The separate Vault suite passed 45 tests after including the pinned Vault filter configuration omitted from the first local test export. File checks establish installation. They cannot establish judgment or retention. The earlier fourteen first replies predate this combined release. They remain baseline evidence. No generated workload, practice expansion or simulation is part of this installation.

### A failure found by combining the suites

Six stream tests initially failed after the private learning tests. Those tests invoke a command inside the test process. The command sets a restrictive file creation mask for private reports. Ordinarily the command exits. In a shared test run the mask remained in force and an unrelated relay directory did not get its required permissions. Changing the shell mask before the suite did not resolve it. The test fixture in `tests/partner_learning/conftest.py` now restores the previous mask after each partner test, including failures. Production permissions and the stream check are unchanged.

With that test-only fix, 626 tests and 87 subtests passed in the combined selection, including disposable PostgreSQL. The MC plugin test and CoS syntax check passed. This is a targeted selection. It does not include every repository test or a new model evaluation. The fix is separate from the pinned application images.

## Detailed specifications in the combined source

Each path below is relative to the root of the integration branch. Its original status describes the component at the time it was written. Use the installation record below for current deployment evidence.

- Did the original answer arrive, and did the partners see the same evidence? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-answer-evidence-p2.md)
- When to rely on a partner's past performance · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-competence-p2.md)
- What carried over after coaching? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-continuity-p2.md)
- Did the partner learn the right lesson? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-corrections-p2.md)
- Decision memory and the paths not taken · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-decision-memory-p2.md)
- What did we know when we chose? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-decision-trace-p2.md)
- When the staging Vault outgrows its feed · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-dev-feed-p2.md)
- Which version did the partner actually receive? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-dev-receipts-p2.md)
- Reading a document when the middle is missing · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-document-reading-p2.md)
- What still depends on the owner? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-effort-replication-p2.md)
- How much of an earlier decision can we reconstruct? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-evidence-p2.md)
- Follow a request past the first eight links · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-follow-through-p2.md)
- What would have helped the owner at the time? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-judgment-p2.md)
- How MiniMoi teaches and evaluates its partners · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-learning-p2.md)
- Which operational signals deserve attention? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-operational-judgment-p2.md)
- Picking up work in a fresh conversation · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-recall-p2.md)
- Can we find and recover the conversation? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-recovery-p2.md)
- Did the work actually happen? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-request-evidence-p2.md)
- Who follows up after an answer arrives? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-returns-p2.md)
- Working with Chief of Staff and Master Craftsman · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-roles-p2.md)
- What survived the lesson? · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-transfer-p2.md)
- Onboarding the two partners · [source](https://github.com/robertvanstedum/personal-ai-agents/blob/c2bdad24169fb1aafcc8fffaa8b3b7106bf77099/specs/partner-tutor-p2.md)

## Reproducing the verification

Use an isolated checkout or an export of this revision with its tracked config, Compose files, registers, tests and services. Use a disposable local PostgreSQL database for the integration tests. The existing test harness requires MC_BINDING_TEST_DSN to name a test database. Never use a production or staging database for these tests.

Run the private learning tests before the executor stream tests in the same process. The relay still has to satisfy the same owner and permission checks. The fixture restores the incoming mask regardless of the result. Reporting commands continue to use private permissions. No runtime source changes in this test follow-up.

```sh
python -m pytest tests/partner_learning tests/agent_executor_streams/test_streams.py
python -m pytest tests/staging/test_guarded_swap.py tests/staging/test_clone_container.py tests/staging/test_inspect_clone.py tests/registers/test_persona_voice_register.py
```

For installation, compare the running revisions and the files inside each container, including startup workspace copies. Check health twice after startup, confirm all paused workers resumed, and compare the installed request reader with the visible database history in a read-only snapshot for each role. Record separate evidence for the Vault cycle, Records and the delegation runner. The deployment report stays with the initiative.
