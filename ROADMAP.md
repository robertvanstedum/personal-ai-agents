# Roadmap: Mini-moi

This roadmap is as of Release 1.2. Master Craftsman (MC) and Chief of Staff
(CoS) are in production. The next items to deliver give them more capability
and harden the solution. After that, the focus turns to refreshing the
functional domains: Curator and the languages.

The groups below are in priority order. They are not a strict sequence: work in
a later group can start before an earlier group is finished, and the operations
center is already in build.

It is the companion to [`ARCHITECTURE.md`](ARCHITECTURE.md) (what the system is
and why) and [`OPERATIONS.md`](OPERATIONS.md) (how it runs).

Each item below is an initiative. The features built under an initiative are
tracked in the Build log, and tasks and defects in the issue tracker. Dates
belong there, not here.

---

## Next: more capable partners

### 1. Shared notebook

A dated working area for unformed ideas. This is the fast follow to Release 1.2.

- The owner, CoS and MC all read and write the same notebook.
- Entries are dated and free-form. Nothing in it is formal.
- An entry becomes an initiative or a ticket only when the owner says so.

### 2. Consulting toolkit

Reusable methods and templates that make CoS a capable partner for professional
work.

- How to run a piece of work as a project.
- How to describe and model a domain.
- Presentation and application templates.
- Mini-moi is the first client the toolkit is used on.

### 3. Shared meaning

An ontology of goals, decisions and evidence across mini-moi. MC leads it, with
CoS as the stakeholder.

- One map of the things mini-moi deals with, used by every domain and agent.
- Names, signals and boundaries mean the same thing everywhere.
- Built by describing what is really there, then modeling it.

### 4. Agent onboarding

A new agent is productive and trusted within its first week.

- A standard kit: the ways of working, the view of the solution, and access to
  the repository and containers.
- A standard first-week task list, done under supervision. Completing it earns
  the first level of trust.
- MC owns the kit and keeps it current.
- Each onboarding shows the gaps a newcomer meets. Those findings drive the
  cleanup of code and documents.

---

## Next: a hardened solution

Guild is a guild, not a factory. Master Craftsman is its senior member: it sets
and enforces the standards for how mini-moi is built and operated, and the
agents working in each area act with autonomy inside those standards. The first
three items here put an agent in three of those areas: operations, change and
work in progress.

### 5. Operations center

An always-on NOC agent under MC. Production breaks eventually if no one is
always watching and acting.

- A helper agent watches every host, service and job around the clock.
- It responds from runbooks, never ad hoc.
- One dashboard shows the state of the system.
- MC deals with what it can and brings the owner an incident, a concern or a
  regular report.

### 6. Release management

An always-on release manager agent under MC. When the owner approves a change
for production, it goes through this agent.

- It follows the protocol: a change ticket, test evidence, the deployment,
  verification and a rollback path.
- It is the single door for repository writes and deployments, for every agent
  and for the owner.
- It refuses a release that skipped a step.
- An emergency change has its own shorter path, recorded as such.

### 7. Work watcher

An always-on agent that keeps agreed work moving. Several coding agents work at
once, and each starts sub-agents of its own.

- When the owner and an agent agree on a piece of work, the watcher follows it
  to completion and nudges an agent that has stopped.
- A real problem goes to MC, and MC deals with it.
- The owner hears that the work is done, or that there is an issue only the
  owner can settle.

### 8. Self-hosted model

An open-source model run on mini-moi's own cloud server.

- It is added as one more route in the gateway, beside the provider models.
- The domains do not change; the route catalogue points a task at it.
- On-premises hardware is a later step.

For all of these, the owner receives few messages, and each one can be answered
in a way that leads to action.

---

## After that: refreshing the functional domains

### 9. Curator 2.0

A new Curator release.

- Two or three more subject areas, with a miscellaneous bucket.
- Content sent in directly by the owner or through CoS or MC: links, documents,
  books.
- Headless use, so the partners and other domains can use Curator's intake,
  search and briefings without its pages.

### 10. Language domains 2.0

One merged platform for the languages.

- A third language is built as the target: multi-user, with every feature from
  both German and Portuguese. French is the placeholder.
- German and Portuguese then move onto it.
- An agent for the languages helps create personas and keeps the experience
  working well for the learner. Its work is product ownership, not coding.

---

## Later

### 11. Model value

Every model call measured for cost, speed and, where possible, quality.

- A model or a route is chosen on all three.
- Cost is handled as a charging system and reconciled to the vendor invoice.
- It needs every domain to call models through the gateway.

### 12. Standalone mini-moi

A generic base template of the domains, with a small or medium business as the
first use case. The consulting toolkit and the shared-meaning work supply its
method.

---

## How the roadmap is kept

- **Use decides.** Use of what exists decides what is refined next, and the
  list is expected to change.
- **An initiative adds a reusable capability.** A one-time task is absorbed into
  an initiative, not listed.
- **Done means confirmed in production.** An initiative is done when its outcome
  is confirmed against the running system, not when its code is merged.
- **One set of statuses.** Initiatives and Build log items both use idea,
  backlog, design, spec ready, in build, done, deferred, cancelled and
  superseded. Each Build log item names its initiative.

## Initiatives at a glance

| No. | Initiative | Step | Status |
|---|---|---|---|
| 1 | Shared notebook | More capable partners | Spec ready |
| 2 | Consulting toolkit | More capable partners | Design |
| 3 | Shared meaning | More capable partners | Idea |
| 4 | Agent onboarding | More capable partners | Design |
| 5 | Operations center | A hardened solution | In build |
| 6 | Release management | A hardened solution | Design |
| 7 | Work watcher | A hardened solution | Design |
| 8 | Self-hosted model | A hardened solution | Idea |
| 9 | Curator 2.0 | Functional domains | Backlog |
| 10 | Language domains 2.0 | Functional domains | Backlog |
| 11 | Model value | Later | Idea |
| 12 | Standalone mini-moi | Later | Idea |

Release 1.2 delivered the main outcome of five earlier initiatives: the central
personal repository (the private shared repository the partners save to),
collaborative work (working with either partner, or with both), conversation
memory (the Vault), the working room (Guildhall and Records) and the
interaction vision (chat and voice with the partners). Three parts of them are built and not yet accepted:
a sign-off made inside a meeting, MC reading a file shared in a meeting, and
voice on a phone.

---

## Paths not taken

| Path | Why not | Revisit if |
|---|---|---|
| Converging German and Portuguese before building a third language | The third language is built as the merged target, and the two move onto it | The merged build proves harder than converging first |
| A general request-and-task machinery for all partner work | Its outcome arrived by simpler routes: a small task service passes tasks between the two partners, and the remaining needs sit with the work watcher and the operations center | Those two prove insufficient |
| One partner supervising the other | The owner works with each partner directly; an exchange between them happens at the owner's request and leaves a receipt | Daily use shows a bounded standing exchange is needed |
| The workstation as a standby for production | A second cloud host serves as the Dev environment; the workstation's role is Vault capture and delegated builds | Never as a standby |
| Home server with a cloud relay as the production host | Superseded by cloud hosting | A self-hosted model justifies owned hardware |
| A formal decision-record practice kept by hand | Tried and discontinued. The partners' stores and the Vault keep decisions through normal use | Retrieval from those stores proves insufficient |
| A daily synthetic canary for memory search | Replaced by route regression, a weekly functional run and daily freshness checks | Those miss a failure the canary would have caught |
| A reading room as its own roadmap item | A feature at most; Curator 2.0 would drive it | Curator 2.0 ships and the need is felt |
| Four-cabinet Guild governance | Dissolved into the platform; each function shipped in a different form | Never as designed |

---

## 2026 release record

This table is the year's record at a
glance; detail is in the repository history and in the architecture and
operations documents. Release 1.2 has been in production since 9 November.

| Area | Released in 2026 |
|---|---|
| Platform | Cloud hosting and release pipeline (Jun) · unified identity across domains and security remediation (Jul) · model gateway with routing, receipts and cost records (Aug) · a Dev environment for staging (Sep) · per-service releases (Oct) · route catalogue, plan routes and capped keys per caller (Nov) · releases by class, one at a time, with rollback (Nov) · encrypted backups (Nov) · job registry, watchdogs on every host, alerts, outside alarm and weekly functional run (Nov) |
| Vault | Capture, sync and recall by period in production (Oct) · partner conversations captured, private ones excluded (Nov) · MC's own filtered index (Nov) · search by meaning (Nov) |
| Curator | Daily production (Feb) · v1.0 (Mar) · bookmark integration (Mar) · observations with weekly synthesis (Mar) · Deep Dive briefs with a multi-model cross-check (Jun) · reading library (Feb) and web portal · comments and research state kept across releases (Oct) · scoring and briefing refactor (Oct) |
| Mein Deutsch | Web interface (May) · live voice conversation with personas (Jun) · v1.1 (Jun) · transcript review with a selectable model · card and lesson-plan pipeline · shared voice controller with plain provider errors (Nov) |
| Meu Português | Full domain live, based on German (Jun) · in-browser voice · multi-user with custom personas · reading, conversation and writing · admin view of rounds and reading sources (Nov) |
| Guild | v1.0 with build queue, specs and operations views (Jun) · Planning Studio (Sep) · Master Craftsman across the owner's pages, with notes, reminders and repository awareness (Oct) · MC in its own container, released by tag under an approved tool policy (Oct) · MC files issues on sign-off (Oct) · delegated builds through the workstation runner (Nov) · MC voice (Nov) · helper agent (Nov) · MC as the entry point for a build (Nov) |
| Guildhall and Records | Records and join receipts (Sep) · rooms preview (Sep) · Chief of Staff connected to meetings (Oct) · meeting flow and participation controls (Nov) · file sharing and document reading in meetings, verified for Chief of Staff (Nov) · sign-offs in meetings, built and not yet accepted (Nov) · production host (Nov) |
| Chief of Staff | v0.9 as its own domain with health loop, alerts and daily briefing (Jul) · agent beta with cited search, typed and voice conversation, and verified notes (Aug) · files, downloads and search (Oct) · durable history and store (Oct) · Board and actions workspace (Nov) · send to MC with a receipt (Nov) · helper agent (Nov) · private conversations (Nov) · professional initiatives (Nov) |
| Research Intelligence | Pilot (Mar) · merged into Curator's Deep Dive (Jun) |

---

*Roadmap · mini-moi · Release 1.2 · Reviewed at major milestones or quarterly.*
