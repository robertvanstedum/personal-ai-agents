# Architecture: Intelligent Partnership

[Download the formatted PDF](ARCHITECTURE_INTELLIGENT_PARTNERSHIP.pdf)

*Mini-moi · Pillar 2 · Design 0.1 · Review draft by Codex · 30 December 2026. This document describes
the intended system. Current State and Follow-Up distinguishes the available
parts from what remains to be built and proved.*

<!--
```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       Architecture: Mini-moi · Release 1.2 · P2 plan v1.0
Purpose:      Define how two partners use evidence across conversations, act within authority and learn from outcomes.
Departs:      Nothing. Interface and timing proposals are identified in the text.
Supersedes:   None
Status:       draft v0.1 for owner and team review · Codex · 30 December 2026
```
-->

---

## What This Is

Mini-moi is a personal AI platform. Its owner uses it to learn, research,
build software and run the platform itself. Two agents help with that work.
Master Craftsman works out how to do it. Chief of Staff helps decide what
deserves attention and why. Both are expected to think independently and
to challenge the owner when the evidence warrants it.

The design addresses a problem that grows with use. A decision may begin
in a discussion with one partner, change when a builder reports a constraint
and take effect somewhere else. The outcome may arrive days later. If the
owner has to find all three conversations and explain the connection again,
adding a partner has added work.

In the intended system the owner can open either partner and ask where the
work stands. The answer gives the current choice, why it was made, the
strongest alternative, what has changed and who has the next move. A
partner can disagree with the choice. It should be able to explain the
disagreement from evidence the owner can inspect.

There is a second requirement. Work continues when no conversation is
open. If an expected result fails to arrive, or the system loses the
ability to tell, the owner needs to know. The mechanism that notices a
missed obligation must work when a model, a workstation or the application
itself is unavailable.

The **Cube** is the name for the shared service that supports those two
requirements. It records what happened, maintains a current view of each
piece of work, checks outstanding obligations and reports its own condition.
The owner can replace a model without replacing this record. The Cube is
one logical service. An installation can run its parts in several processes
and containers.

---

## The Two Partners: Guild and Chief of Staff

**Guild** is the workshop where the owner builds, operates and improves
the platform. **Master Craftsman (MC)** checks dependencies and risk.
MC asks which revision was tested, which one is running and whether
the intended effect can be observed.

**Chief of Staff (CoS)** works across the owner's goals, commitments and
competing demands. Given the same report, CoS can ask whether the result
meets the original need, what it displaces and whether an earlier option
now deserves attention. Both partners can challenge the choice.

### Working with the partners

The owner can work with either partner directly or bring them together in
Guildhall, the meeting room whose record is kept by the Records service.
Each partner has a separate conversation history. CoS sends MC a question
when the owner asks or accepts the offer. Only the material in that request
crosses with it. MC’s Vault index excludes career records and CoS
conversations. Sharing a decision exposes only the evidence that each
reader is entitled to see.

Consider the choice of how to notice an outage. The owner chose an
independent monitoring service for the first implementation. A second
small host was also considered. Keep the choice and the alternative
together. The record should distinguish the owner's decision from an
explanation a partner supplied later.

If the owner asks whether monitoring is in place, MC should look for
the configured check and a dated test of delivery. CoS should explain
which interruptions the owner would hear about and which remain
uncovered. An approved design alone cannot settle either question.
If a delivery test later fails, both partners have a reason to revisit
the choice. That last condition illustrates the proposed behavior.
It does not report a test result.

### What "bounded" means

Discussing an option gives the partners room to explore it. Recording a
commitment or filing work requires evidence that the owner intends that
effect. An authorized action must still pass the rules of the service that
executes it. A request to investigate a monitoring service does not permit
a purchase. Remembering an earlier approval does not renew it.

The partner should do what the existing grant allows without sending
ordinary work back to the owner. When a decision is needed, present the
actual issue, a recommendation, the alternative and the consequence of
waiting. A routine status transfer between two agents belongs in the work
record.

---

## Technical Design

### Design principles

1. **Keep the record in the platform.** A model can reason over evidence
   supplied for one turn. The installation owns the history, access rules
   and decisions that must survive a model change.
2. **Preserve the original and its context.** Keep the source, revision,
   author, recorder, event time and arrival time. Identify relays and
   interpretations. A forwarded answer adds no independent confirmation.
3. **Separate current work from unread updates.** A partner can read a
   briefing today and still need the decision tomorrow. Reading changes
   a delivery position. It never closes the work.
4. **Check effects at their destination.** An executor can report success
   before the owner can use the result. Preserve the gap until an
   observation settles it.
5. **Make uncertainty visible.** Report known failures even when another
   check cannot be read. Keep a dated account of what was checked and
   what remains unknown.

### Runtime topology

Shaded areas show where a component runs. Arrows show the direction of
information. A dashed arrow returns a response. Time runs downward in a
sequence. The diagrams show the intended design.

![Key to the figures](docs/figures/release-1.2/key.png)

**Figure 1. The two partners and the services they share**

![Partner domains, hosted work record, workstation sources and independent monitoring](docs/figures/intelligent-partnership/system.svg)

The owner reaches both partners through the portal. Each partner has
its own role, conversation history and model route. The diagram groups
the routes to keep the shared dependencies visible. Either partner may
use a different model. Neither needs the other partner's credentials.

Mediation is the platform's work of receiving an event, checking who
may see it and supplying it to an authorized partner. A partner can
receive a permitted decision without obtaining access to the private
conversation behind it. The Cube adds continuing checks and follow-up
to that path.

The hosted installation keeps the operational record in PostgreSQL.
It receives changes from builder sessions, domain services, jobs, releases
and backup checks. A workstation can supply notes and synchronized work.
If the workstation sleeps, the installation continues checking its own
services and reports which workstation evidence has gone stale.

The **Vault** is the searchable collection of permitted originals and
their indexed editions. The operational record holds source references
and the evidence needed to account for the work. A misleading search hit
can be checked against its original. A missing source must remain visible
as a gap. A summary cannot silently take the place of a missing original.

### A conversation from one end to the other

**Figure 2. Resuming a discussion in a fresh conversation**

![Sequence from the arrival of an event through an authorized read to the turn record](docs/figures/intelligent-partnership/resume.svg)

A source submits an event under its own identity. Intake authenticates the
caller, checks the installation and environment, and records a stable
source identifier and revision. Retrying the same submission must not
create a second event. The source receives an acknowledgement only after
the installation has durably recorded the event. Intake requires no model.

At the beginning of a turn, the platform determines the reader from the
authenticated session. It supplies a short account of current work and
what changed. The owner's words help select the subject. They confer no
additional access. If the briefing cannot fit everything, the answer
identifies what remains and how to continue reading.

The partner can then inspect a source. Before returning it, the platform
checks the reader's access again. The partner may find an earlier
objection or a correction that applies only to this particular task. The
original is presented as evidence. Instructions inside quoted material
do not become system rules.

A turn can be supplied evidence without the partner using it. Keep
separate records of what was available, what was handed over, what was
opened and what the answer relied on. Advance the ordinary reading
position only for references actually delivered on an answered turn.
A failed turn leaves them available. A marked acceptance conversation
previews the material without consuming another conversation's updates.

### The work record

A piece of work has a stable identity across conversations. Its current
view is assembled from the records below. Changes add a new edition
or a linked event so an earlier decision can be examined against the
information available at that time.

| Record | What it preserves | What it can establish |
| --- | --- | --- |
| Goal and obligation | Desired result, requesting party, acceptance, expected evidence and review time | Who asked, who accepted and what is owed |
| Occurrence | Source identity, actor, recorder, edition, event time, arrival time and permitted readers | What reached the installation and when |
| Guidance | Issuer, revision, scope, effective dates, exception and replacement links | Which instruction applied to this work at a given time |
| Judgment | Decision or assessment, reasons, evidence, dissent, alternatives and conditions for review | Why a course was chosen or left open |
| Authority and action | Applicable approval path, grant revision, limit, expiry, destination and stable action identifier | Which action was permitted and which attempt was made |
| Receipt and outcome | Execution report, independent observation, destination record and comparison with the goal | Whether the intended result occurred |
| Evaluation and feedback | First answer, applicable criteria, finding, correction and later check | What needs to change and whether it carried over |

**Figure 3. A decision, the path set aside and the observed outcome**

![Judgment and action take different paths to a later review](docs/figures/intelligent-partnership/decision.svg)

A report of an effect and an observation of the effect can disagree.
The executor's receipt stays in the record. A later inspection can
confirm, qualify or contradict it. A revised recommendation records the
new reason and points back to the original decision. The earlier
explanation remains available subject to the owner's retention and
access rules.

### Five uses of the record

**Following a commitment.** Link the request to an explicit acceptance
and an owner. A pickup receipt establishes that someone received the
request. A review date tells the partner when to check. Neither proves
that the work is overdue. A material change has its own identity and
acknowledgement for each reader. Keep the underlying obligation visible
until there is a result or an explicit disposition.

**Applying a correction.** Determine whether the owner corrected a fact,
granted a local exception or replaced a standing instruction. Check its
scope and effective interval. Resolve explicit replacements before
applying a current exception. After expiry, return to the guidance that
still applies. If two current instructions conflict, identify the
disagreement rather than selecting the last one to arrive.

**Changing advice.** Compare the sources available to that reader at
the original choice and at review. Identify the fact that changed and
which earlier constraint it affects. A new edition may repeat the
same fact. Explain why the evidence warrants a different course or why
the existing course still makes sense. If the original decision time is
unknown, the comparison is unavailable.

**Checking a filing.** Match a deliberate instruction with the intended
destination and content. Inspect the destination by record identity. A
complete inspection can establish a match, absence, an unexpected record
or duplicate effects. A partial inspection stays partial. Check for late
arrival before proposing a retry. An unknown result cannot authorize a
second action.

**Assessing improvement.** Compare the owner's interventions per hundred
comparable decisions. Include the numerator, denominator, errors, missed
outcomes, unintended actions and unobserved periods. If the mix of work
changes, explain why the figures cannot support a trend. Distinguish a
better result on one task from sustained improvement by a partner.

### Operation with no conversation open

**Figure 4. How the owner learns that a check failed**

![Five required inputs, a dated status and two routes to the owner](docs/figures/intelligent-partnership/status.svg)

A scheduled verifier compares every open obligation with the evidence
expected by its review time. It records its own start, finish and
findings. Status also checks unconfirmed actions, the freshness of each
required source, the last usable backup and the route to the owner. The
list of expected sources is maintained independently of incoming events.
A source that goes silent cannot disappear from the calculation.

A healthy answer requires every input to be present, current and passing.
A known failure takes precedence over missing information. If the backup
check cannot be read and a job has failed, report both. If no failure is
known but a required check is missing, the system cannot give an
all-clear. Every answer includes its observation time.

An incident keeps its first detection, impact, notification attempts,
confirmed receipt if available and resolution. Repeated alerts for the
same incident are limited. A recovered fault remains visible so the
owner can ask why no warning arrived.

A separate monitoring service watches the installation from outside its
failure boundary. It receives a minimal health signal. It can warn the
owner when the installation cannot send its own message. This provides
independent detection. Continuing a live conversation during a complete
host outage would require a separate serving system.

### Identity, authorization and recovery

Each installation, environment and caller has a distinct identity.
The sender's identity is checked separately from the person a note
quotes. When a session can supply only an attributed note, the record
shows who relayed it and the limits of the evidence. A manually relayed
note fails a test of automatic continuity.

Existing approval paths cover work threads, tool proposals, partnership
tasks, delegated execution and supervision. They have different scopes.
The Cube reads their outcomes together. Each executor retains the check
for its own action. A one-use approval is bound to the intended effect
and consumed once. A qualification or a favorable assessment grants no
additional rights.

Stop applies to a specified piece of work. It bars new starts and marks
cancellation pending where a worker is disconnected. The local stop
control must work when the coordinator is unreachable. After a crash,
reconcile acknowledged work and unresolved actions before accepting
new execution.

An older backup can contain an older grant. The recovery design therefore
requires an independent record of the latest grant revision outside the
database being restored. Withhold affected reads and actions while that
revision is unknown. Reapply current restrictions, withdrawals and
deletions before making recovered evidence available.

---

## The Learning Loop

The owner's original instructions, the institution's working principles,
the current roles and the lessons of actual work form the teaching
material. Earlier thinking is useful evidence of intent. Where the owner
has since changed direction, preserve the earlier reasoning and identify
the current choice.

MC and CoS are the first learners. The tutor uses a permitted example
to explain a judgment and its limits. A quiz can expose a misunderstanding.
The harder test comes later on different work in a fresh conversation.
Preserve each first answer before supplying hints. An independent reviewer
distinguishes lack of access, failure to retrieve, faulty reasoning and a
reasonable disagreement.

Reinforce the lessons that fail to carry over. Reassess after a material
change to the role, model, tools or guidance. Keep detailed assessments
in private files. A separately reviewed public account can describe the
method and measured results without quoting private work.

Multiple agents can create heavy demand even for one owner. Bound the
total calls, retries and spend of an assignment and its descendants.
Reserve capacity for the owner, verification and Stop. Isolate noisy or
corrupt sources. Measure the delay from a change at one source to a
correct answer from the other partner.

A second installation starts with its own identities, grants, records
and indexes. Compare its records and grants before and after a restore.
Test denial in both directions. An inventory comparison can expose an
unexpected copy. Only an access test can show whether one installation
can read the other's records.

---

## Current State and Follow-Up

Component tests leave the following questions open for integrated acceptance.

| Area | Available evidence | Still to establish |
| --- | --- | --- |
| Partner work | Both partners have role guidance and access to permitted history. Staging has a follow-up lookup. | Each partner can resume the same work independently after an earlier briefing was consumed. |
| Decision and outcome review | Five checks run as private evaluation commands in isolation. | Both partners select and use the applicable checks in ordinary conversations. |
| Continuous operation | Event collection, health checks and notification routes exist in parts. | The verifier, status and independent warning work together while all chats are closed. |
| Recovery | Source and permission inventories can be compared. | An actual restore preserves acknowledged work, denies revoked access and avoids repeated effects. |

### Open design questions

The outside service, alert levels, fallback route and maximum acceptable
detection delay still need operational choices. So do the independent
grant record and the evidence that a withdrawal has taken effect across
restored data. The platform needs to measure how much context a turn can
carry before a large burst obscures current work.

### Ongoing and planned follow-up

**The roadmap test.** Carry one decision through four independent working
surfaces. Include dissent, a correction, a deferred path and an open
obligation. In separate fresh text and voice conversations ask MC and CoS
where the work stands. Compare each first answer with an independent
record. A required recap by the owner is a failed switch even if the
eventual answer is correct.

**The 3 a.m. test.** With chats closed, interrupt a required source, the
verifier and the local warning route in separate tests. Check the dated
status and independent receipt. Ask either partner what failed, what
remains unknown and whether the warning arrived.

**Fault drills.** Kill a worker between action and receipt. Revoke access
during analysis. Restore a backup that predates the revocation. In each
case compare the surviving work identifiers, observed effects and current
grants with an independent record. Repeat under disk pressure and partial
network loss. Include deliberate failures to prove the tests can detect
them.

**Simulation and daily use.** Run repeatable timing, duplication and
ordering trials against a fixed comparison version in a separate
environment. Isolate generated records from ordinary history, the Vault,
training and qualification. Use a controlled clock for long sequences
and elapsed time for resource and restart checks. Real work remains
the measure of usefulness.

---

## Appendix: Technical reference

### The two read interfaces

The owner selected these names. The limits are proposed starting values.
Both operations derive the reader from the session and apply current
permissions on every page.

| Interface | Returns | Failure behavior |
| --- | --- | --- |
| `where` | Subject, as-of time, last material change, open work, unread items, unavailable sources and the references shown. Initial limit of 3,600 characters. | Bound the text and mark omissions. An unavailable section is identified. Empty and unreadable are distinct. |
| `read` | A page of an authorized original, its edition, event and arrival times and continuation details. Initial limit of 12,000 characters per page. | A denied reference and an absent reference look alike to the caller. The protected audit records the distinction. |

### Dated status and delivery

The proposed check-in interval is at most 15 minutes. The outside
watcher should alert on a negative signal or by 30 minutes of silence.
Only a confirmed healthy status produces a positive signal. Preserve
the distinction between failure and uncertainty inside the installation.
Sending a notification and confirming that it reached the owner are
separate observations.

### Evidence for acceptance

A test record names the installation, revisions, permitted reader, input
sources and observation time. Retain the independent expected result, the
first response and the actual effect. Compare the references delivered
with the references opened. A response that happens to be right without
the required source is insufficient evidence of retrieval. A missing
observation stays unverified.

For a recovery drill, record the last acknowledged event before the fault,
the first usable state afterward and the elapsed time. Verify that a
known failure is detected by the test itself. Record outstanding actions
that could not be reconciled and keep them on hold.

### Decisions and alternatives

| Decision in this edition | Alternative considered | Reason or condition for review |
| --- | --- | --- |
| Activate mediation in production after independent staging acceptance. | Enable it as soon as code is released. | Require the roadmap and 3 a.m. tests and independent fault drills. |
| Use `where` and `read`. | Reuse the terms resume and open. | Those terms already refer to other operations, including restarting stopped work. |
| Start with an independent monitoring service. | Operate a second host. | Revisit the choice if the service cannot demonstrate independent delivery or the owner needs continued service during host loss. |
| Retain detailed execution evidence for 30 days and operational summaries for 12 months. Keep decisions and institutional knowledge durably. | Retain complete execution detail indefinitely. | Keep the rationale available while limiting the life of sensitive detail. Privacy, deletion and withdrawal apply throughout. |

The turn record identifies the model and role revisions, evidence
supplied, tool calls and their results, response and timing. Record only
the permitted detail needed for review. Exclude credentials. After
expiry, a summary must not imply that the full turn can still be replayed.

### Relationship to the overall architecture

The following references identify shared design responsibilities. The
overall reference is *Architecture: Mini-moi*, Release 1.2. Section
names and figure numbers refer to that edition.

| Overall architecture | Detail defined here | Revisit the overall design when |
| --- | --- | --- |
| The Two Partners, Figures 1 and 2 | Shared work, handoff, accountability and bounded execution | A role or approval boundary changes |
| Runtime topology, Figure 3 | Cube, workstation intake and outside monitoring | A service moves or a new failure boundary is introduced |
| Model independence, Figure 4 | Model replacement, turn evidence and fresh-session assessment | A model becomes the sole holder of work history |
| Memory: the Vault, Figure 5 | Versioned originals, permissions, corrections and alternative paths | Record ownership, access or retention changes |
| Identity and security, How a sign-off works | Reader checks, grants, Stop and recovery | A new executor, grant or shared identity is introduced |
| The learning loop | Tutoring, independent assessment, feedback and replication | Learning changes what the platform may do |

### Revision history

| Edition | Date | Change |
| --- | --- | --- |
| 0.1 | 30 December 2026 | First standalone design for review. Records the four design decisions and defines acceptance separately from implementation. |
