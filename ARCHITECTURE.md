# Architecture: Mini-moi

> **MC / CoS operating-model proposal — 24 October 2026:** [MC-OC-001](docs/specs/spec_mc_openclaw_operating_model_2026-10-24.md) is the canonical review specification for investigative autonomy, capability configuration, governed actions and versioned persona. It includes component/flow diagrams and the MC-first, CoS-fast-follow adoption contract. Pending Robert’s adoption; publication is not runtime activation. Older implementation descriptions below remain historical evidence.

[Download the formatted PDF](ARCHITECTURE.pdf)

*Release 1.2. This document describes the design that has held since inception and the
current implementation, and it ties known gaps to follow-up work. Statements about Release 1.2
were checked against the source and release records; they are not an audit of what is running
today.*

---

## What This Is

Mini-moi is a personal AI agent platform. It was built to be able to evolve as
the AI era develops, and to preserve optionality and independence. From the
start, the design was to keep the models swappable, to include a local
open-source one, and to keep the memory in the platform. The platform keeps
what its use produces: what was read, practiced and decided, and
what went wrong and how it was corrected. The agents draw on that record in
later work, and the owner learns from the same record. The record is private,
the owner controls it, and it is stored apart from any model, so a model can be
replaced without losing it.

Three choices followed from that. The owner built it personally, because
building a system is the way to understand it. It was built on subjects the
owner cares about, so that the work would hold interest, the owner would learn
in those subjects as well as in AI, and the result would be worth using
whatever else it proved. And it was patterned from the start on how the same
thing would be done in an enterprise, with the intent that the concepts carry
over. It is now used every day: to read and research, to practice two
languages, and to build and run the platform itself.

The aim is that agents and owner both get better over time. Where that is a
working loop today, and where it is still a goal, is said in each section.

The platform is made up of purpose-built domains. Each is an area of personal
focus where the owner wants to learn, improve and act: investing with a view on
geopolitics and finance, speaking a language, building an AI application,
growing professionally. Each domain follows the same basic pattern: take in
signals, use models suited to the task, build a profile of what matters, produce
something personalized, and learn from the response. The subject differs from
one domain to the next; the pattern is the same.

The owner can talk or type, and reaches the same agent with the same context
either way. Speaking with both partners and practicing languages in live
conversation are part of everyday use, and the user chooses the realtime voice
model. Voice with the partners on a phone is built and has not yet been
accepted in use.

The system is meant to keep context across months of use. Context is kept in
three places: each learning domain keeps its own profile and history; each
partner keeps a record of goals, decisions and work; and the Vault keeps the
conversations and build sessions behind the work, including the paths not taken
and the mistakes that were corrected. The design should be judged on whether
that record is still usable, by the owner and by the agents, months later.

The enterprise pattern is deliberate. A team or a business that wants an AI
system to improve at a job needs the same parts: input, analysis, a profile
that is updated, output fitted to the user, feedback, and a saved record that
later work can use. It also has to settle the same questions: where context is
kept, what an agent may change, who signs off, and how a release is made and
recovered. The implementation here is personal, and it has one active user,
the owner, with other users supported in the learning domains; it has not been
run at the scale of a business. The concepts are
meant to transfer; the scale has not been tested.

Release 1.3 is that test. In mini-moi each domain runs one loop: take in
signals, analyse, keep a profile of what matters, produce something fitted,
learn from the response, and save a record that later work can use. In a
business each function is a domain and runs the same loop on its own work:
sales on leads and proposals, accounting on the books, returns on refunds. The
business instance is not a second architecture. It is this one, with business
functions as its domains, and with one shared structure underneath so the work
is recorded in the same terms wherever it happens.

The platform began in 2025 as a proof of concept: a small Python and LLM system,
running entirely on a local model, built to show that a local model could do
useful work on private data. The premise was that capable intelligence can run
small and at low power. Cloud LLMs were used to help build it. The intention was to
show that local inference and control of one's own data are an important future
direction, and that remains the long-term path. Production uses cloud inference
today, and models have been swappable from the start.

The system is in daily production use and runs five domains. Two are agent
partner domains, Guild and Chief of Staff. Three are learning domains: Curator,
Mein Deutsch and Meu Português.

---

## The Two Partners: Guild and Chief of Staff

Release 1.2 is mostly a Guild and Chief of Staff release. It formalizes those two
domains as agent partner domains, each with one main agent that works within
defined bounds, and it adds the foundations they work on. It does not change
what the learning domains are for.

**Guild.** Guild is the platform's workshop. Its four areas are **Build ·
Operate · Improve · Prototype Lab**, and its working cycle is *spec → build → operate → improve*.
Build is the most complete. Operate, Improve and the Prototype Lab are live and
still under construction, and each already has substantial work behind it.
Specifications become build items, status remains visible, and operations are
controlled here. This shared view helps the operator follow continuous planning
and development, a need that becomes more important as multiple coding agents
contribute. Differences revealed by staged builds, along
with lessons from operation and new techniques, feed the next specification.
**Master Craftsman (MC)**, Guild's main agent, is in production. It
coordinates build quality and standards inside Guild, in a role kept separate from CoS.
Guild is a guild, not a factory. Master Craftsman is its senior member: it
sets and enforces the standards for how mini-moi is built and operated, and the
agents working in each area act with autonomy inside those standards. The
roadmap builds that role out in five areas: operations, change, onboarding, work
in progress and shared meaning.

![Guild's opening page: Build, Operate, Improve and the Prototype Lab](docs/figures/release-1.2/guild-landing-2026-12-01.png)

**The Prototype Lab** belongs to MC. It is where an idea is tried, proven and
kept as a reference demo. Its first is IoT Connect, an enterprise connectivity management demo: a proof of concept of a full-stack BSS/OSS platform for connectivity services, with a real database, internal APIs, synthetic external APIs, and condensed order-management and billing workflows. It runs in its own containers on the
production host, so the prototype stays isolated and portable. Its application
skeleton is written to be reused for the next prototype, when the business
context and the tables change.

The prototype is a conventional layered application, built the way a business
system would be:

- **Four layers.** Browser pages with one shared API client; thin HTTP routes;
  an application service that holds the business rules and the transactions;
  and a repository behind an interface. PostgreSQL runs the demo, and an
  in-memory repository serves the tests.
- **One API discipline.** Every public operation is a versioned route. Request
  models are strict and reject fields they do not know. Every error has the
  same shape, with a request id. The API reference is generated from the same
  routes the pages use. Administrative changes are a separate group of routes
  that require an explicit role. Database credentials never cross the API.
- **An identity contract.** Each business object has a permanent internal id, a
  human-readable number, and a reference to its source system.
- **A system-of-record boundary.** The design says which system is
  authoritative for each function, and what stays with the existing billing
  system it sits beside.

Its source, tests and runbook are in this repository, under
[`prototype-lab/projects/project-iot-connect/`](prototype-lab/projects/project-iot-connect/). It is an example
of the extra work the platform makes possible.

**Chief of Staff (CoS).** Guild and CoS were both planned from the start, with
different purposes. Guild builds the system. CoS holds the overall view of the
platform and keeps it to its intent, and is where the owner thinks through
future directions: for the platform, professionally and personally. Guild came
first because keeping the build under control and laying a strong foundation
mattered most early on. CoS is designed as a working partner,
not an executive assistant or secretary. It should retain the reasoning behind
decisions, not only the task list; act within defined limits; watch across
domains; surface unrequested but relevant information; and disagree when the
evidence points away from the easy answer. Its functions include conversation by chat and voice, a
store of goals and decisions, reminders, a Board, and professional initiatives.
The longer-term role is to keep the owner's goals in view across the domains
and to act on them within set limits. Since Release 1.2 it is live by chat and
voice.

The two roles are kept apart by design. Guild
owns visibility into specifications, build work, quality, and operations. CoS
owns cross-domain coordination and judgment. Keeping Master Craftsman
inside Guild preserves that role boundary. It provides local access to
build context without expanding CoS access or mixing build coordination into
its broader responsibilities.

### What "bounded" means

**The partner contract.** Both partners have authority to act, each in its own
territory. MC acts in Guild: it reads build context, drafts, proposes changes
and delegates build work. CoS starts and keeps new initiatives in a private store, which fits the
domain's purpose: an initiative begins there and is promoted to an official
Planning Studio initiative when it is ready. CoS files and updates initiatives
in the Planning Studio, and reads the owner's private professional repository.
It also converses, searches with citations, keeps its store of goals and
decisions, sets reminders and works its Board. Either partner can save a file to
the private shared repository when the owner asks. Neither partner inherits a
permission silently, and neither can grant authority to the other.

Four repositories are named in these documents. **The platform's repository**
holds the code and these documents; each partner has a read-only copy. **The
planning repository** holds the Planning Studio's initiatives. **The private
shared repository** is where either partner saves a working file at the owner's
request. **The owner's private professional repository** holds professional
records, which CoS reads.

Certain updates need a sign-off. For these, the platform shows the exact text
with a one-time code, and the update goes through once the owner confirms it.
This works like an executive sign-off: it does not mean every decision goes
through the owner. It marks the update as official, so the partners and the
coding agents know it stands, and it leaves a record that can be returned to
later: what was signed off, when, and the exact text.

![A sign-off in MC's chat page](docs/figures/release-1.2/signoff-example.png)

*A sign-off as the owner sees it in Craft, which is MC's chat page in Guild: the
partner states the exact change and a one-time code, the owner replies with the
code, and the partner reports the result.*

The platform enforces this, not the agent's good behavior. Reads need no
sign-off. Writes to the partners' own stores, to the private shared repository
and to the Planning Studio run under standing rules: they happen on the owner's
turn, at the owner's request, and are read back afterwards. A sign-off with a
code is kept for a named set of effects: writing to the issue tracker, inviting
or refusing a user, adopting a standing lesson, and starting delegated research
or a build. A deployment or a repair is not a partner action: it happens on the
owner's approval, as change control lead (see Operations). Policy changes are
held at the sign-off level in code.

These rules cover the tools the platform provides. MC's job agent can also run
commands inside its own container. Those commands are not checked by the policy;
they are limited by what the container can reach. Both partners run in a
replaceable agent runtime (OpenClaw today) and hold no provider keys. The
appendix describes the runtimes, the policy tiers and the helpers.

**Each partner has a character suited to its domain.** MC works in the workshop:
its focus is the build, its standards and its quality. CoS holds more of the
owner's background and goals, and works as a longer-term partner across the
platform and the owner's professional and personal direction. They have
different voices. Both are expected to be direct and to say "I don't know" when
that is the honest answer.

**Their focuses differ, and that is deliberate.** A technical solution has to
meet the objective it serves, and an objective has to be something that can be
built well. The two partners look at the same work from those two sides, and
the design aims to keep them in balance.

The prompts and identities of both partners are still being tuned and
evaluated. What is described here is the intent, not a finished result.

### Working with the partners

The figures in this document share one key. A shaded zone shows where something
runs. On a sequence, time runs downward.

![Key to the figures](docs/figures/release-1.2/key.png)

**Figure 1. Three ways to collaborate**

![Three ways to collaborate](docs/figures/release-1.2/T5-collaboration.png)

- **Direct, by request, or in a meeting.** The owner talks to either partner
  directly. CoS sends MC a question only when the owner asks or accepts its
  offer, and the reply returns to CoS. Guildhall is the meeting room.
- **Independent agents.** Each partner keeps its own history and cannot read
  the other's. A request between them carries only what is put in the request.
- **Scoped memory.** Memory access is scoped as well: MC's Vault index leaves out career records and CoS conversations.

Guildhall is the meeting room inside Guild; Records keeps its meetings. It is new
in Release 1.2: a standing room, the kind a business team keeps in its chat tool.
The owner, CoS and MC are its core team and are always there, so any of the
three can step in to talk at any time. Others can be added: people,
and external agent partners such as Claude Code and Codex, which join from a
workstation through a connector, each approved by the owner and posting under its
own identity. A meeting message can be handed to an external agent as a work
request. They take part as participants, not as members of the core team: work
reaches them through that handoff. Two external agents are supported; the design
is open to others. The path is new and has had little use, so Figure 1 draws it
dashed.

In a meeting, the platform works out who a message is addressed to, lets agents
answer independently or in turn when one answer depends on another, and records
who said what. The owner can correct course while agents are working: work that
has not started follows the new direction, and an action already running
finishes and reports its real result. CoS reading a file shared in a meeting is
verified in production. MC reading a meeting file, and a sign-off made inside a
meeting, have not yet been accepted.

Coding agents appear in three places in this document, and the three are
different:

- **Coding assistants the owner works with directly.** Claude Code, Codex and
  Grok, in the owner's own sessions on a workstation. Most build work is done
  this way.
- **Workers for delegated jobs.** After a sign-off, MC hands a job to a runner
  on the workstation (Figure 2). Claude Code can take research and build jobs;
  Codex takes research only. There is no Grok worker.
- **Meeting participants.** Claude Code and Codex can join a Guildhall meeting
  through the connector, as described above.

### Signed-off work, local execution

**Figure 2. Signed-off work, local execution**

![Signed-off work, local execution](docs/figures/release-1.2/T4-delegation.png)

- **Sign off, then pull.** Nothing is recorded as a job until the owner signs off
  MC's exact proposal. A runner on the workstation then asks for the job;
  nothing in the cloud connects in. The job runs in a fresh clone.
- **Publish, then report.** A separate publisher may open a draft pull request.
  The final result is resent until it is acknowledged. Acknowledged is not
  accepted: review, merge and deploy remain owner decisions.
- **Build and test.** A delegated build builds the change and tests it. Deploying its
  result, to Dev or to production, is on the owner's approval.

Neither partner has completed its daily-use evaluation, and a successful result
is not assumed: if a partner proves indistinguishable from a well-prompted
neutral agent, a plainer agent is the better choice.

---

## Technical Design

### Design principles

Most of these principles were established before the platform reached its
current scope. Real growth has tested them since.
The final two were added after that growth exposed new requirements.

**1. Retain context and data, and keep options open.** Context and learned state
live in stores the platform owns, not inside any one model, provider or machine.
That keeps the history usable as models and tools change, and it preserves the
freedom to move as the industry evolves, including toward local inference.
Retained context includes the reasoning, not only the results: why a direction
was dropped is as useful later as what was built.
Learned state lives in application-owned files, structured so they can migrate
to a relational store when volume or query complexity justifies it.

**2. Model-agnostic and multi-model.** The personal context is held by the platform and
added to a request before any model is called. A model can therefore change
without rewriting what makes the output personal. This is an operating
discipline with four practical benefits.

**Cost:** model choice is a key cost factor, weighed against quality and
performance. A model that does better on that balance can be added, evaluated
against the current option, and adopted. This add-evaluate-switch cycle is
normal operation. Release 1.2 adds a second lever: metered partner calls run
under capped keys with receipts (see the appendix).

**Capability:** different jobs need different strengths. Fluent spoken German
and bulk article filtering are not the same problem, and no provider is best at
every task. Realtime voice is the clearest case (see the language domains).

**Continuity:** providers do not improve in step, and one can lag for a time. A
subscription plan can also reach its limit. In either case the owner switches a
partner to another model and keeps working.

**Independence:** the system is designed to retain a fully local option. It ran
on a local model before any cloud model was used, and local models run on the
development machine today. Production uses cloud inference, which gives more
capacity while model options are evaluated for cost and quality. The next step
on the roadmap is a self-hosted open-source model, run on a cloud server and
reached as one more gateway route. Owned hardware is a later step. The original
target was a Mac mini; better cost and performance options have appeared since,
so the choice of machine is being held open.

**3. Components can be replaced.** A component should be replaceable without
breaking the rest of the system. This is a design boundary, not a tested claim
for every part. The agent runtime is the clearest case: the partners sit behind
an interface the platform owns, but one runtime is in use and a replacement has
not been tried on the current partner containers. Principle 7 and the
current-state notes say where else the implementation falls short.

**4. Quiet paths over noise.** If there is nothing meaningful to say, nothing is
sent. No domain pads its output to appear active. This applies to Telegram,
logs, and the rest of the platform.

**5. Agents collaborate within a disciplined delivery process.** Domains have
defined purposes and lead agents with explicit instructions. Agents coordinate
work, develop specifications, build artifacts, and review one another's
specifications and implementations. Tests, engineering checks, and release and
production gates provide layered quality controls. The owner sets direction and
authority boundaries, with escalation for exceptions and decisions outside those
boundaries. Making more of these gates run without the owner is the direction;
it is not fully in place today.

Release 1.2 adds bounded paths through explicit platform capabilities: CoS can
send MC a question when the owner asks, and MC can delegate signed-off work to a
coding agent. Master Craftsman is a separate build-focused agent that
communicates directly with the owner; CoS is neither its supervisor nor a
required relay. Each partner acts within its own authority.

**6. Reuse proven designs; share code when the common pattern is clear.** A
domain can adapt an existing design to its own purpose. Shared code is extracted
when working implementations show what is common and what needs to remain
specific to each domain.

German reading and Portuguese reading (Lesen in Mein Deutsch, Leitura in Meu
Português) apply Curator's selection
design to a smaller reading palette for language practice: daily life, culture,
news, and local interests in Vienna and Rio de Janeiro. They reuse the approach
while tailoring the interests, language and setting. This does not require
turning Curator into a general-purpose reading component. Shared code can follow
where the implementations show a stable common need.

**7. Verify production reality.** Documented intent and running behavior are
different claims. Earlier checks found a directory that appeared committed but
was not, a volume mount with no sync step, an incomplete backup script,
inconsistent identity labels, and a configured model override that was ignored
while the intended fallback model still ran. Every case looked correct in code
or documentation.
Outputs and logs exposed the difference. Production behavior must be verified,
not inferred.

### Runtime topology

**Figure 3. Runtime topology: mini-moi across cloud and devices**

![Figure 3. Runtime topology](docs/figures/release-1.2/T1-topology.png)

- **Five domains, each in its own container,** reached through one portal and one
  sign-in. A Guild-only outage need not stop the learning domains; the portal,
  PostgreSQL and the host remain shared dependencies.
- **Partner turns reach models through the model gateway.** Voice connects
  directly by design, and Curator and the language domains call their providers
  directly.
- **Workstations take part.** Every workstation connection is opened from the
  workstation. One Mac does this today; the role is meant to be portable.
- **Two cloud hosts.** Production runs on one. A second, smaller host is the Dev
  environment, where a release is tried first. The workstation is not a standby
  for production.

### One loop, five domains

Every domain is an instance of the same loop: input sources, analysis, a learned
profile, personalized output, and feedback that returns to the profile. The
pattern was defined before German, Portuguese, or CoS existed.

**Curator:** RSS, X bookmarks and web search → AI scoring → learned preferences → daily
briefing → reactions, Deep Dive requests, and observation responses.

**German and Portuguese:** sessions and transcripts → correction and analysis →
per-user progress → next practice material → corrections accepted or revised.

**Guild and CoS:** specifications, build status, and external signals → triage
and synthesis → build queue and store of decisions → briefings and recommendations →
approved, revised, or rejected.

The same shape appears in all five. It runs end to end, with no step waiting on
the owner, in Curator's ranking and in German's transcript review. For the
partners the last step is not automatic: a partner's later answers change
through the notes, preferences and lessons the owner chooses to keep, and
through what it finds in the Vault. In Release 1.2 the two partner domains add a
second shape: work that is directed and signed off, not only content that is
learned from.

### Model independence

**Figure 4. Model-independent partners**

![Figure 4. Model-independent partners](docs/figures/release-1.2/T2-model-independence.png)

- **The partner stays the same.** A partner's role, history, permissions and
  tools belong to mini-moi, not to a model.
- **OpenClaw is the agent runtime.** Both partners run on OpenClaw, an
  open-source agent runtime. Here it runs in cloud containers inside a bounded
  domain, not as an unrestricted tool on a laptop. It holds no provider keys,
  its container exposes no port to the host, and every call it makes to a
  platform tool is checked against the owner's policy. The intent is that the
  runtime can be upgraded or replaced without changing the partner; a
  replacement has not been tried.
- **The model gateway has two layers.** The first is the platform's own
  routing: a catalogue of routes, from which one is chosen per turn, by model
  and by billing. The second is metering, which runs on LiteLLM: it holds the
  provider keys, enforces capped keys and writes receipts. The split is
  deliberate: an open-source component does the metering, and the decision of
  which route to use stays in the platform's own code. New tools are adopted
  as needed, and the platform's routing, policy and memory stay its own. The agent runtime follows the same rule.
- **Plan first, then metered.** A plan route uses a signed-in subscription and
  goes from the routing layer to the provider. If the plan reaches its limit,
  the turn switches once to the matching metered route, through LiteLLM under a
  capped key, and says so. The next turn tries the plan again.
- **Partner voice does not go through the gateway.** The browser connects to
  the voice model with a short-lived token, and deep work goes back to the
  partner's normal turn. The summary written after a voice session does go
  through the gateway. The user chooses the voice model, for the partners as
  for the language domains. Curator and the language domains also call their
  providers directly (see the appendix).
- **Models are added or swapped as routes.** Local models run on the
  development workstation, not in production. A self-hosted open-source model
  is the next route to add.
- **Permissions stay with the platform.** A model reply is an answer or a
  proposed tool call, never a permission. Effects that need a sign-off wait for
  it: the platform shows the exact text with a one-time code and keeps a receipt.

### Memory: the Vault

**Why the Vault exists.** Much of the thinking behind the platform happens in
conversations with coding agents, and it would otherwise be lost when a session
ends. The Vault reads Claude Code and Codex sessions as they happen, takes
exports from Grok and from chat applications through an inbox, and adds the
partners' own conversations. It keeps all of it searchable.
Put plainly: all the work done on the platform is stored in the Vault, and work the
owner does outside the platform is synced in afterwards. A wide range of the
owner's work ends up in one record that the platform keeps, whichever model or
tool it was done with.
The finished code shows what was built. The Vault keeps the rest: the directions
considered and not pursued, the ideas deferred for later, the mistakes and how
they were corrected, and the cases where an agent went past its bounds and was
pulled back. When such a correction changes how agents should work, the agents'
standing instructions are updated, and the Vault keeps the reasoning for the
change.

**Figure 5. The Vault: building context over time**

![The Vault: building context over time](docs/figures/release-1.2/T3-vault-sequence.png)

- **Once per source.** The owner approves each source once, after a dry run. No
  transfer waits on the owner.
- **Repeated background jobs** run on independent schedules: export, capture,
  sync and apply. Everything in transit through S3 is encrypted.
- **Where it lives.** One workstation runs the capture writer and holds the
  source shelf today; cloud services maintain the serving copies. The capture
  role is meant to be portable; a second active writer is not established.
- **Used by the partners.** When a partner needs earlier context, it gets back
  cited passages within its scope, found by keyword or by meaning. That includes
  why something was decided against and what was deferred, so a settled question
  is not reopened by accident, a past mistake is not repeated, and a deferred
  idea can be picked up when its time comes.

### Identity and security

Every domain sits behind a single portal. The portal owns session authentication
and forwards identity to the appropriate backend. Domains never trust identity
sent directly by the client. A security review found and closed cases
where a missing identity was treated as "match everything" rather than "match
nothing." Details of the exposure remain outside this public document. The
architectural lesson belongs here: nothing ships without review, including the
fix.

The multi-agent working model also separates roles. A decision authority approves
every deployment. Other roles handle design and specification, implementation
and deployment, memory and coordination, and independent review. The agent in
any role may change over time. The roles stay the same. Claude Code, Codex and Grok all perform build work within the same
specification, review, and approval workflow. Adding a coding agent changes who
can implement; it does not change the authority or review requirements attached
to the role.

Meetings have limits enforced in code. An agent can follow up only a set number
of times. Membership and sign-offs are checked at the moment of each action.
Each reply is tied to the agent that made it, and a duplicate is dropped. A
discussion between agents cannot repeat the owner's original request as a new
action, and it cannot give an agent a tool it did not have.

---

## The Learning Domains and How They Use Models

The learning domains are where the platform began, and they remain the clearest
examples of AI use in a product loop: Curator's path from daily reading into
deeper research, and live voice conversation in the language domains. Each uses
models differently because the model architecture is fitted to the job, not
imposed uniformly.

### Curator

Curator is the oldest domain and the one with the longest record of
daily production use. Each morning it pulls more than 1,000 candidates from
international RSS feeds, enriched X bookmarks, and targeted web search. Its first
topics are geopolitics and finance, chosen out of personal interest and because
they were timely when the domain began; more topic areas are planned. The
topics are focused, but the sources are deliberately broad. An untargeted
serendipity pool adds "friction" by surfacing material the learned profile might
otherwise suppress. This reduces the risk that previous choices turn into a
self-reinforcing filter.

The top 20 articles arrive each morning, but delivery is only the start of the
loop. Reactions, saved articles, Deep Dive requests with stated motivations, and
responses to the system's own observations are also captured. Together they
form a record of reading and thinking over time. The laptop site is the preferred
interface: reading full articles and writing comments is more comfortable on a
larger screen. The mobile site is available as an option.
Telegram, the original pre-UI channel, remains available for notifications and
as an alternate path.

A model ranks the filtered candidates against the learned profile. The
production ranking path is deliberately single-stage today: one model pass over
the full filtered pool. A two-stage mode, using a lower-cost pre-filter followed
by a higher-capability ranking model, is available per run but is not the
production default.

The closed selection loop is implemented: article feedback updates learned
patterns, and those patterns are injected into later scoring. From the daily
briefing, Curator also opens a longer research path. A scan of a selected article
sets out its argument, implications, counterpoint, data and sources. Deeper dives
follow on request, and the question, the reader's leaning and the evidence are
kept as a thinking record.

Not every stored response closes an automatic loop yet. Article reactions and
comments update the learned profile, and a shift of direction in a research
thread changes the next session. Responses to AI Observations are stored but not
yet acted on automatically.

**AI Observations** is the platform's clearest working example of collecting
for a month and then reviewing. Five observation types use model tiers matched to
their cost and complexity. They work across a rolling 30-day baseline instead
of reacting to a single day. The weekly higher-capability pass reads the
accumulated history and asks, in effect, *what has been thought about this
before?*

Observation responses, Deep Dive motivations and reactions are what the record
of the owner's reading and thinking is made from. The daily and weekly runs are scheduled in production.

**Multi-model challenge capability.** Curator's Deeper Dive closing path uses a
first synthesis, a challenge from a different provider, a final review of that
challenge, and a closing counter-analysis. The middle two calls use Guild's shared
`ChallengerService`; the surrounding calls remain in the Research Intelligence
generator. The overlapping mechanisms still need consolidation under one name
and one maintained implementation.

**Model choice.** Models are chosen per task for cost and output quality; a
lower-cost model replaces another only when it meets the required quality
threshold. Low-cost models carry the high-volume work, and higher-capability
models are used where quality matters. Which model fills each slot is
configuration, and it changes: for cost, for quality, or when a provider
improves. As an example, ranking has run on a fast Grok model, and exploration
and the weekly synthesis on Claude Sonnet. Figure 6 shows the pattern. Cost control sits at the platform
level (see *Model independence* and the appendix); Curator's own provider calls
do not go through the model gateway.

**Figure 6. Different models for different work: the Curator example**

![Different models for different work](docs/figures/release-1.2/T6-curator-models.png)

- **One domain, one workflow.** The model changes by task, chosen for cost, depth
  and volume. Several models serve one domain's tasks; that does not mean several
  models on every request.
- **The challenge pattern** (dashed) is documented capability and was not re-run
  for this revision.

**Deep Dive script consolidation.** Several generation scripts coexist while the
frontend offers Scans, Deep Dive, and Deeper Dive as related but distinct options.
The paths need to be traced before cleanup begins. This is a consolidation of
existing behavior, not a redesign.

### Mein Deutsch and Meu Português

**Mein Deutsch** was inspired by an upcoming trip to Vienna and too few opportunities
to speak German. It is built around immersion rather than fixed lessons.
The learner chooses or designs AI personas and real-world scenes for unscripted
conversation at an appropriate level of complexity. Reading and writing keep the
context local and reinforce the loop. During the Vienna trip, unexpected
communication challenges could be recreated as new scenes and relived later;
activity and corrections then shape future practice.

The domain also keeps classical tools: Anki flash cards and a vocabulary library
for drills. They serve both ends of the range. A novice uses them to lock in
basic words and phrases; a more capable speaker uses them on weak areas. During
the Vienna trip the two worked together: after a real interaction, the gaps it
exposed could be drilled, so the next one went better.

**Meu Português** fills a family need: maintaining a second language
used at home across varying levels of proficiency. Brazilian-focused personas,
scenes, and reading content support immersion without putting users into fixed
levels. An advanced learner can choose a more demanding scenario and respond in
more complex language; a novice can use simpler scenes, hover translation,
English tips, and speaking throughout. Drills and vocabulary practice are
available at every level. Each authenticated user has separate data and custom personas.

German and Portuguese present the same core experience: the same navigation and
interaction model over deliberately different first-stage implementations. The
direction is to merge them. A third language is built as the shared target,
with the features of both, and German and Portuguese then move onto it.

**Voice conversation has delivered the greatest practical value in the language
domains.** Unscripted exchanges preserve the parts that scripted exercises
remove: hesitation, getting stuck, using filler sounds, recovering, and
continuing the interaction. This supports practice in conversational repair and
recovery phrases, not only vocabulary and grammar. Real interactions can also be
recreated afterward as scenarios, turning a difficult exchange into preparation
for the next one.

Live persona conversation requires a model that understands the prompt and
speaks the language fluently. That combination remains difficult, and quality
from one provider can vary even within a single day. Voice quality is also
partly personal: which voice is comfortable to speak with differs from one
person to the next. The realtime voice model is therefore the user's choice,
with one default and others one click away. The same choice is offered for
voice with CoS and MC. This is also a standing side-by-side test: the same
conversation can be tried on realtime models from different providers, OpenAI
and xAI today, and judged by how each one feels in use. Realtime voice is
changing quickly, and which model is preferred has changed over time and
continues to. On the shared in-browser realtime path the user selects the
voice model. The provider handles turn-taking and interruption; mini-moi keeps
the transcript and the learning record.

![Persona and voice provider in Meu Português](docs/figures/release-1.2/voice-choice-example.png)

*A conversation in Meu Português: the learner picks a persona and a scene, and chooses
the realtime voice provider before starting.*

**The surface follows the activity.** Speaking practice suits the phone, where
voice is natural. Reading and writing suit the laptop, where a full text and a
keyboard are in view. Matching each activity to the surface that fits it
encourages regular use, and regular use is what builds the skill.

Deterministic parsing
normalizes the transcript first. A strong model then analyzes it and produces
feedback. On German's automated path, the analysis has concrete downstream
effects: Anki card generation, the next lesson plan, and progress tracking.

**Model choice is split between the interface and the backend.** Voice and review
model choice are personal and visible at the point of use. Translation is not:
German uses a three-tier fallback (fast model, capable model, then a local model
with no external dependency), and Portuguese uses a cached translation path. The
translation provider should be selected quietly on the backend through
configuration; both domains still hard-code parts of that choice.

**Language reading should be engaging, varied, and contemporary.** It combines
language practice with cultural exposure rather than following a textbook
sequence. Current material from everyday life, culture, news, and local sources
provides a reason to read beyond the exercise itself. Contextual hints,
translation, audio, and shorter excerpts preserve reading momentum; they support
authentic reading rather than replace it. This requires freshness, variety, and
source balance, but not Curator's full ranking apparatus. Language learning is
closer to learning an instrument than solving a decision problem; progress is
felt through practice.

Writing is also anchored in current material so the learner has something worth
responding to. Correction preserves both the original attempt and a more natural
version, turning mistakes into material for later practice.

### The learning loop

Every domain runs the same loop in its own form: use produces a record, the
record shapes the next round, and a periodic review looks across the record for
what a single day does not show.

**Curator** has run it longest. Reactions update a learned profile, that profile
is applied to the next ranking run, and a weekly higher-capability pass reads
the accumulated observations to identify what changed.

**The language domains** run it through practice. A conversation is reviewed by
a model, which gives feedback and corrections and produces Anki cards, the next
lesson plan, and hints for the next round. The gaps are drilled before the next
conversation, and the hints shape it.

**The partners** keep a record of work: goals, decisions and build history.
The Vault adds the thinking behind them, including paths not taken and mistakes
corrected, so a partner can start from what is already known. Nothing here
updates a partner on its own; the owner decides which notes, preferences and
lessons are kept.

One reason for the pattern is cost: a cheaper model that is given the saved
context may do as well as a more expensive one without it. That has not been
measured here.

Release 1.2 adds the Vault as the shared store for this record, including what
was tried and set aside (Figure 5).

---

## Current State and Follow-Up

**All five domains emerged from actual use.** Each exists because it met a real
need, and daily usefulness continues to drive focus and priority. Some
periods add capability fast because use demands it; others tidy up what was
built. The gaps listed below are a visible result, and the follow-up work is
how they are corrected.

| Domain(s)           | Maturity                                                                   | Key current gaps                                                                                                                                    |
| ------------------- | -------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Curator             | Longest in daily production                                                | Provider calls not on the model gateway; Deep Dive script consolidation; observation responses do not yet close an automatic loop |
| German / Portuguese | Active twins; identical from the user's perspective, to be merged underneath | Merge into one platform, built as a third language; translation model choice not yet backend-configured |
| Guild / CoS         | Partner domains formalized in Release 1.2: Master Craftsman and Chief of Staff live | Daily-use evaluation of both partners; default model route per partner not documented; external agents in meetings little used |

### Open design questions

Stated plainly rather than resolved by default:

**What becomes of the earlier coordination agent?** The agent runtime depends on
the platform, not the other way round. That was the original design and it
holds for the partners: OpenClaw is the runtime inside each partner's container,
and the partner's identity, history, tools and permissions belong to the
platform. Before the partners existed, a local OpenClaw agent kept plans and
memory for the build. The project's working agreements still describe that
role, but nothing in the platform is wired to it. Whether it is retired or given
a defined role is open.

**Is the multi-model challenge pattern in Curator's Deep Dive pipeline the same
mechanism as Research Intelligence's Synthesizer+Challenger framework and Guild's
`ChallengerService`?** If so, one real capability deserves one name and one home.

### Ongoing and planned follow-up

The roadmap lists the initiatives that set direction. The items below are the
architecture-level follow-ups; several sit inside those initiatives.

1. **Instrumented live session.** Run a real end-to-end session with monitoring
   and document which code paths execute, what they do, and which paths never
   fire. Exercise the local-model path on the development host; production should
   claim local fallback only after suitable compute and operations are provided.
2. **Confirm or rule out** whether Curator's Deep Dive pipeline, Research
   Intelligence's `generate_dive.py`, and Guild's `ChallengerService` are the
   same underlying capability.
3. **Re-verify** the purpose of Curator's three coexisting Deep Dive-family
   scripts (Scans, Deep Dive, and Deeper Dive) before writing a cleanup spec.
4. **Move Curator, German and Portuguese onto the model gateway** so their model
   choice, receipts and cost control sit with everything else.
5. **Correct `LLM_REGISTRY.md`.** The current registry is silent on CoS, Guild,
   and Portuguese; undercounts German; omits TTS; and overstates which model
   handles German's user-selectable review path.
6. **Merge the language domains.** Build a third language as the shared target,
   with the features of both, then move German and Portuguese onto it.
7. **Move translation model choice into backend configuration.** Apply the
   change across both language domains after item 6.
8. **Exercise runtime swap boundaries.** OpenClaw depends on the platform's
   bounded interface. Prove that contract through upgrades and, later, a second
   agent runtime implementation before claiming full runtime portability.
9. **Measure both partners in daily use.** Run the founding two-to-three-week
   measurement for each partner. Compare before and after, track novel
   suggestions, and make the explicit "partner or tool" judgment. That turns the
   design from documented intent into a validated or rejected approach.
10. **Keep the figures current** as implementation changes. The durable user and
    operational flows belong here; detailed call graphs should remain separate so
    they can update on their own schedule.
11. **Use delegated builds routinely:** sign-off, runner, fresh clone, build and
    test, then deployment to Dev on sign-off or pre-approval.
12. **Make the workstation role portable.** Vault capture and sync, and the
    delegation runner, run on one Mac. A second machine should be able to take
    the same role.
13. **Document the default model route for each partner,** and keep it in step
    with the route catalogue.
14. **Run a self-hosted open-source model** on a cloud server, as one more gateway
    route. An on-premises server is a later step.
15. **Use external agents in Guildhall meetings enough to judge the path,** in
    production as well as on Dev.

---

## Appendix: Release 1.2 reference

This appendix holds the reference detail behind the partner and technical design
sections. Its statements were checked against the source at commit 80672a54 and
release records, and the statements changed since then against commit 2c3714cb.
They are not an audit of what is running today.

### The model gateway, routes and cost control

- **Callers ask for a task, not a model.** The route catalogue
  (`core/model_routes/catalogue.json`) names the route that serves each task, so
  changing a model is a one-line change: in the repository by a reviewed release, or on a host's own copy of the catalogue by an operator's command (see Operations). For the partners and helpers, no model,
  runtime or provider is bound into the code.
- **A capped key per caller.** Metered calls from the partners and helpers go
  through one gateway, each on the caller's own key. A key is limited to named
  routes, with a spend cap and a rate limit; production setup refuses to issue a
  key without a cap. There is one exception: a recovery command can put CoS back
  on the gateway's master key, which has no cap, until a new capped key is set
  (see Operations).
- **Plan routes and fallback.** Plan routes use a signed-in subscription where
  one fits. A plan turn that reaches its limit before any tool has run moves one
  step, to the same tier's metered route, and the answer says so. A fallback is
  never silent, and no switch crosses billing quietly. A fallback inside the
  gateway, from one model to another, is recorded in the receipt and shown as a
  "(fallback)" note beside the last answer in the chat menu.
- **Receipts.** Every call leaves a receipt without content, and a daily cost
  check reports what ran. The check never changes a route.
- **Not yet on the gateway.** Curator, German and Portuguese still call their
  providers directly, outside the gateway.
- **Local capability is retained.** The development Mac still exercises a local
  model path, and German keeps a local translation fallback where a local
  provider is available. Production does not run a local chat model.

### The two partner runtimes

**Master Craftsman.** MC runs in its own container stack on an internal network
and is deployed on a release tag, not on a push to main. It holds no provider
keys. One runtime hosts two agents, one for conversation and one for jobs. It has
two ways out: a proxy that reaches only model providers, and a fixed door into
the platform's tool service and gateway. The portal reaches MC through one relay
with no host port. Every call MC makes to a platform tool is checked against
the owner-approved policy, and only inside the owner's live turn. MC reads a mirror of the planning
studio, its own filtered Vault index, a repository copy at the deployed commit,
GitHub issues and files, and its own past conversations. The container is not a
sandbox: the job agent can run commands inside it. Those commands are not
checked by the tool policy; the protection is the network and tool limits. The
conversation agent has no shell.

**Chief of Staff.** CoS runs in an OpenClaw container (service `cos-agent-a`)
behind an adapter the platform owns. The platform owns authentication, session
identity, note mutation, policy and the turn interface, so a runtime change does
not change CoS. Every Board, reminder and note change goes through bound tools,
is tied to the owner's turn and leaves a receipt. CoS reads a read-only mirror of
the owner's professional records. In 1.2 it can converse, search with citations,
keep its store, set reminders and work its Board. It can save to the private
shared repository and file or update Planning Studio initiatives directly, at
the owner's request, with no code. It cannot change the platform: its copy of
the platform's repository is read-only, and code changes and deployments go
through the reviewed build path. The runtime's own sandbox is off for the main
agent; its reach is limited by the folders mounted into its container and by
typed tool calls bound to the owner's turn.

**Helpers.** Each partner has one helper for small, read-only jobs: the
Apprentice for MC and the EA for CoS. Helpers work under a versioned,
owner-approved charter with small per-task and daily caps. They hand back
drafts, never actions, and never speak to the owner.

### How a sign-off works

- **A partner drafts; the platform acts.** MC understands, answers and drafts.
  It cannot post to an outside system itself.
- **The card.** Platform code, with no model involved, turns the draft into a
  card showing the exact text and a one-time code. It checks the owner's own
  reply exactly, then acts and keeps a receipt with an operation id
  (`core/mc_tools/proposals.py`, `core/mc_tools/effects.py`).
- **The policy behind the card** has about fifty rules in three tiers. Tier 1
  reads. Tier 2 covers writes that run under standing rules on the owner's turn
  and are read back afterwards: notes, the Board, the Build log, the private
  shared repository and Planning Studio initiatives. Tier 3
  needs the owner's sign-off for each effect, with a single-use grant, a
  receipt and a read-back check. Floors enforced in code keep issue writes,
  invitations, deployments, repairs, delegation and policy changes at tier 3,
  and a missing or invalid policy disables every tool. The floor on deployments
  and repairs is a guard: both are made on the owner's approval, as change
  control lead, not through a partner's tool. The policy is
  owner-approved and pinned by digest; it is not cryptographically signed. An
  owner Stop revokes at once.
- **Demonstrated in production:** a proposal posted a comment on a GitHub issue,
  carrying its operation id.

### Delegated work

- Build and review requests to the coding agents are kept as files in a request
  ledger: an immutable request and an append-only event log
  (`core/agent_requests/`). A receipt there means a session picked the request
  up, not that work was done.
- The runner renews its lease while a job runs and stops the job if the lease is
  lost or the job is cancelled. The worker never sees the publisher's token.
- Two worker adapters exist: Claude Code for research and build jobs, and Codex
  for research only. There is no Grok worker. Every worker route is still marked
  as supervised only.

### The Vault

- **Sources.** Builder sessions with Claude Code and Codex, read as they
  happen; MC and CoS conversations exported from production; and an inbox for
  exports from Grok and chat applications and for pasted transcripts. Capture
  of Guildhall meetings is written but not switched on; meetings are kept in
  Records.
- **Approval scope.** Approval belongs to a source's configuration. If the
  configuration changes, it needs approval again.
- **Schedules.** As configured at the reviewed commit, the cloud exports and the
  workstation jobs run every two hours and the cloud apply runs every fifteen
  minutes. That is configuration, not an audit of what is running today. Sync
  never deletes.
- **Retrieval.** Keyword search and meaning search are both in production.
  Retrieval working does not mean every answer is right. The meaning index holds no note
  text; every hit re-reads the file and cites file and lines.
- **Backup.** The shelf has its own encrypted backup, run daily from the
  workstation. It needs free disk space there to complete. A failed run sends an
  alert, and the watchdog judges the job like any other.

### Voice

- **The direct route.** The browser gets a short-lived token from the platform
  after a budget check and connects to the voice model directly. Audio does not
  pass through mini-moi, and the provider key never leaves the server.
- **Light talk and deep work.** The voice model answers light talk itself. Deep
  work goes to the real partner turn, with the same tools and policy as typed
  chat. That works for CoS. MC's voice is a lighter session with three read
  tools; a task spoken to it is kept as a note for a later typed turn, and
  changes are made in chat. Voice with the partners is in everyday use in a
  desktop browser. Its automated tests use synthetic sessions, and an acceptance
  run on a physical phone is still open.
- **Notes and sign-offs.** Notes are written by the platform only after the
  owner's spoken yes. The spoken yes prevents accidents; it is not
  authentication. A sign-off still uses the card and code.
- **Budgets.** MC and CoS voice run under a daily budget reserved before any
  provider call. German and Portuguese tutoring use the same voice core, with a
  rate limit and a session timer.
