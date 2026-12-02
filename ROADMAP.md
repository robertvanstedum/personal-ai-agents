# Roadmap: Mini-moi

This roadmap is as of Release 1.2, which is in production. It says where
mini-moi is going, what is being worked on now, what comes next, and what is
planned for when there is capacity.

It is the companion to [`ARCHITECTURE.md`](ARCHITECTURE.md) (what the system is
and why) and [`OPERATIONS.md`](OPERATIONS.md) (how it runs).

## Where this is going

The aim is that the owner and the agents get better together over time. Mini-moi
is built to evolve as the AI era develops, and to preserve optionality and
independence. The seven points below all serve that
aim.

1. **The platform keeps the memory.** All the work done on mini-moi is stored in
   the Vault, and work done outside it is synced in afterwards. A wide range of the
   owner's work ends up in one record the owner owns, whichever model or tool
   it was done with.
2. **Two partners that mature in their roles.** Master Craftsman (MC) and Chief
   of Staff (CoS) have tools, skills and memory of their own, and ways to work
   together, with other agents and with the owner. Each release makes them
   better at the job their role describes.
3. **Agents act within limits.** A partner reads, drafts and proposes, and a
   change to an outside system needs the owner's sign-off. Next, the partners
   work in the domains on the owner's behalf, with the user's permissions.
4. **New agents and new tools join by a standard path.** A coding agent, a
   helper or a bounded agent is set up, shadows the work, does supervised work
   and is then handed duties one at a time.
5. **New tools adopted as needed, and the platform stays in control.** Where a good
   open-source component exists the platform uses it, and keeps its own
   routing, policy and memory on top.
6. **Operated the way a business would.** Project management, change control
   and a shared model of meaning are applied to mini-moi itself first, so that
   the method transfers.
7. **A mini-moi for someone else.** The long-term aim is that a mini-moi can be
   set up for another person or another setting.

## How to read it

The work is in three groups, by its state and not by its subject:

- **In flight.** Under way or being started now.
- **Next.** Intended to follow, in the order shown.
- **Planned work.** Intended, and taken up as capacity allows.

Only work the owner intends to do is listed. The groups are not a strict
sequence: an item in a later group can start before an earlier group is
finished. Each item below is an initiative. The features built under an
initiative are tracked in the Build log, and tasks and defects in the issue
tracker. Dates belong there, not here.

---

## In flight

Most of this group is about one thing: making the owner and the agents more
effective together. Guild is a guild, not a factory. Master Craftsman is its
senior member: it sets and enforces the standards for how mini-moi is built and
operated, and the agents working in each area act with autonomy inside those
standards.

### 1. Shared notebook

An informal place where the owner, CoS and MC keep ideas and follow-ups in
view.

- It fills the gap between a formal action item and a meeting: something worth
  remembering that is not yet a task.
- All three read and write the same notebook. Entries are dated and free-form.
- It saves searching the Vault for a thought from last week.
- An entry becomes an initiative or a ticket only when the owner says so.

### 2. Send now

A small addition to both partners' chats.

- A follow-up typed while a partner is answering can be sent at once, which
  stops the answer, so the owner can redirect the partner mid-reply.
- The stopped answer stays in the conversation and is marked as stopped.

### 3. Following agreed work to completion

Several coding agents work at once, and each starts sub-agents of its own. Work
can stall without anyone noticing.

- A monitoring tool reports which agreed work has stopped moving.
- MC acts on it: it nudges the agent, deals with a real problem, and brings the
  owner only what the owner must settle.
- The owner hears that the work is done, or that there is an issue only the
  owner can settle.

### 4. Change control agent

A bounded agent under MC. When the owner approves a change for production, it
goes through this agent.

- It follows the protocol: a change ticket, test evidence, the deployment,
  verification and a rollback path.
- It is the single door for repository writes and deployments, for every agent
  and for the owner.
- It refuses a release that skipped a step.
- An emergency change has its own shorter path, recorded as such.

### 5. Operations center agent

A bounded, always-on agent under MC. Production breaks eventually if no one is
always watching and acting.

- It watches every host, service and job around the clock.
- It responds from runbooks, never ad hoc.
- One dashboard shows the state of the system.
- MC deals with what it can and brings the owner an incident, a concern or a
  regular report.

### 6. PMO agent under Chief of Staff

A bounded agent that keeps project-management discipline: the standard terms,
the records a project keeps, and the tools companies use for them.

- It maintains and checks the project records, flags what is missing or
  inconsistent, and prepares reports for review.
- Decisions on scope and acceptance stay with the owner.
- It starts as a project, not as an agent. The owner and CoS set up a real
  project plan in a standard work-management tool, with mini-moi as the
  project, and keep it by hand.
- Once that works by hand, the agent automates it. A specification written
  from that experience settles the details.

Three roles stay distinct: CoS holds priorities and decisions with the owner;
its helper prepares and follows through; the PMO agent keeps the records
straight and raises exceptions.

### 7. Agent onboarding

A new agent learns mini-moi and earns trust to take on real work by a standard
path. Every agent goes through the same stages:

1. **Set up.** The kit: the ways of working, a view of the solution, its
   access, and a stated role with limits.
2. **Shadow.** The newcomer follows real work done by whoever holds the duty
   today, sees how it is done and why, and does nothing on its own.
3. **Supervised work.** A first piece of real work, reviewed. Completing it
   earns the first level of trust.
4. **Hand-off.** Duties pass to the agent one at a time, each only after the
   one before is going well.

The first phase, in flight, is a new coding agent in the workshop. When a new
model or coding tool arrives, it can be brought onto the build the same way
each time. A first trial has been run, and its lessons shape the kit. MC owns
the path and keeps it current. Each onboarding shows the gaps a newcomer meets,
and those findings drive the cleanup of code and documents.

### 8. The helpers: set up and shadowing

Each partner has a helper: the Apprentice for MC and the executive assistant
(EA) for CoS. Both are in production for small read-only jobs.

- Their first phase is to be set up on mini-moi and to shadow their partner.
- A duty is handed to a helper only after the partner has carried it long
  enough for it to be well understood. Following agreed work (item 3) is a
  likely first duty for the Apprentice.

### 9. Shared meaning: a first model of mini-moi

One map of the things mini-moi deals with, goals, decisions, evidence and the
links between them, so that names and boundaries mean the same in every domain
and for every agent.

- The first step is the owner's own project: describe what is really there,
  then model it, as a consultant would for a client.
- It later becomes part of the product (see Planned work).

For all of these, the owner receives few messages, and each one can be answered
in a way that leads to action.

---

## Next

### 10. The partners work in the domains

Until now each domain has been used through its own pages. Next, each domain
can also be used without them, through the same interface a user's actions go
through. A partner uses it as the owner would: it can do what the owner could
do by hand, and nothing more. The gain is doing it inside the conversation
already under way, without stopping to open another page.

- **Save a phrase.** While talking with either partner, the owner asks for a
  phrase to be kept, and the partner registers it in Mein Deutsch.
- **Build a persona.** The owner and a partner shape a new persona in
  conversation, and the partner creates it in Mein Deutsch.
- **Send it in.** Something worth keeping, a link, a document or a book, is
  sent to Curator, stored and filed under the right subject. Today the only
  options are a bookmark, or pasting it to a partner to note for later.

Because the partner goes through the user's interface and not around it, the
domain's own rules apply unchanged. Mein Deutsch comes first, with Meu
Português to match.

### 11. Languages: the next step

After the partners can work in them, the language domains move forward. Two
directions are open, and the choice is not made:

- **Take German forward.** It is the language in daily use, so new features are
  tested by real practice.
- **Add a third language** for other learners, such as French. It serves more
  users and proves the multi-user design, but it adds technical work without
  adding features.

The lean is toward German first.

### 12. Curator: more subjects and wider use

What the platform does with the material it holds.

- Two or three more subject areas, with a miscellaneous bucket.
- Briefings across them, and use by the partners and the other domains.
- This needs a larger design before it is planned in detail.

### 13. Agent onboarding for helpers and bounded agents

The second phase of item 7: the same path for the agents that work for MC and
CoS.

- They shadow the partner whose duty they will take on.
- They need a broader view of the platform and a higher bar for trust, because
  their work passes from agent to agent, sometimes through several, with no
  person reading each step.

---

## Planned work

### 14. An open model under the platform's control

An open-source model becomes one more route in the gateway, beside the provider
models. An open-source model is in use on the development workstation today;
this item brings one into production.

- The domains do not change; the route catalogue points a task at it.
- Where it runs is not the point. It could be mini-moi's own cloud server, a
  cloud provider's managed service for open models, or later on-premises
  hardware. The choice is made when the work starts.
- This is intended work. It waits behind the functional work above, not on a
  decision.

### 15. Consulting toolkit

Reusable methods and templates that make CoS a capable partner for professional
work. Mini-moi is the first client the toolkit is used on.

- The project-management practice of item 6 is its first working part, and the
  model of item 9 its second.
- How to describe and model a domain.
- Presentation and application templates.

### 16. Shared meaning as part of the product

The model begun in item 9 becomes something every domain and agent uses.

- Names, signals and boundaries mean the same thing everywhere.
- It may need its own repository or data layer.

### 17. Model value

Every model call measured for cost, speed and, where possible, quality.

- The gateway already records the cost of every metered call the partners
  make. Speed, quality and reconciliation to the vendor's invoice are the
  parts still to do.
- A model or a route is chosen on all three.
- It needs every domain to call models through the gateway.

### 18. A mini-moi for someone else

The long-term product. A new mini-moi can be set up for another person or
another setting: a colleague in the owner's consulting practice, a small or
medium business, or somewhere else altogether.

- A nearer step comes first: set-up of a new user in the learning domains is
  simplified and automated. Other users can be created there today; none is
  active.
- Each mini-moi starts from the same base of domains and partners and then
  builds its own memory.
- The consulting toolkit supplies the method for setting one up.

---

## How the roadmap is kept

- **Only intended work is listed.** An idea the owner does not mean to act on is
  not on the roadmap.
- **Expert first, then hand off.** A duty is carried by a partner, or by the
  owner with a partner, until it is well understood. Only then is it handed to
  a helper or a bounded agent. A new agent starts by shadowing.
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

| No. | Initiative | Group | Status |
|---|---|---|---|
| 1 | Shared notebook | In flight | Spec ready |
| 2 | Send now | In flight | Backlog |
| 3 | Following agreed work to completion | In flight | Design |
| 4 | Change control agent | In flight | Design |
| 5 | Operations center agent | In flight | In build |
| 6 | PMO agent under Chief of Staff | In flight | Design |
| 7 | Agent onboarding | In flight | Design |
| 8 | The helpers: set up and shadowing | In flight | Design |
| 9 | Shared meaning: a first model of mini-moi | In flight | Design |
| 10 | The partners work in the domains | Next | Idea |
| 11 | Languages: the next step | Next | Backlog |
| 12 | Curator: more subjects and wider use | Next | Backlog |
| 13 | Agent onboarding for helpers and bounded agents | Next | Idea |
| 14 | An open model under the platform's control | Planned work | Idea |
| 15 | Consulting toolkit | Planned work | Design |
| 16 | Shared meaning as part of the product | Planned work | Idea |
| 17 | Model value | Planned work | Idea |
| 18 | A mini-moi for someone else | Planned work | Idea |

Release 1.2 delivered the main outcome of five earlier initiatives: the central
personal repository (the private shared repository the partners save to),
collaborative work (working with either partner, or with both), conversation
memory (the Vault), the working room (Guildhall and Records) and the
interaction vision (chat and voice with the partners).

---

## Paths not taken

| Path | Why not | Revisit if |
|---|---|---|
| A general request-and-task machinery for all partner work | Its outcome arrived by simpler routes: a small task service passes tasks between the two partners, and the remaining needs sit with the monitoring of agreed work and the operations center agent | Those two prove insufficient |
| One partner supervising the other | The owner works with each partner directly; an exchange between them happens at the owner's request and leaves a receipt | Daily use shows a bounded standing exchange is needed |
| The workstation as a standby for production | A second cloud host serves as the Dev environment; the workstation's role is Vault capture and delegated builds | Never as a standby |
| Home server with a cloud relay as the production host | Superseded by cloud hosting | A self-hosted model justifies owned hardware |
| A formal decision-record practice kept by hand | Tried and discontinued. The partners' stores and the Vault keep decisions through normal use | Retrieval from those stores proves insufficient |
| A daily synthetic canary for memory search | Replaced by route regression, a weekly functional run and daily freshness checks | Those miss a failure the canary would have caught |
| A reading room as its own roadmap item | A feature at most; the wider Curator work would drive it | That work ships and the need is felt |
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
