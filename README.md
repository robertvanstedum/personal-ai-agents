# mini-moi

<div><a name="overview"></a></div>

Mini-moi is a personal AI agent platform, in daily use since February 2026 and
on AWS since June. Release 1.2, in production since November, gives its two
agent partners improved tools, skills and memory.

It has five domains. Three are learning domains: **Curator**, for daily reading
and sustained research in geopolitics and finance, and **Mein Deutsch** and
**Meu Português**, for language immersion in unscripted conversation with
personas. Two are partner domains, where the owner and an agent work together:
**Guild**, where Master Craftsman leads the design, build and operation of the platform itself,
and **Chief of Staff**, the owner's strategic thinking partner, which keeps
goals and decisions across all of it.

The aim is that the owner and the agents get better together over time. The
agents improve through retained context and feedback, while the owner builds
knowledge, judgment and skills. That loop works today in parts of the solution,
and it will extend through more of it over time.

Release 1.3 carries the same aim into a business. There, the people of a firm
and its agents get better together over time, and the firm keeps its own record
of what was decided, why, and how it turned out. This is not a separate
product. It is mini-moi applied to a business domain, on the same platform and
under the same principles.

It is built to evolve as the AI era develops, and to preserve optionality and
independence. From the start, the design was to keep the models swappable and
to include a local open-source one. The cloud models have the world's
knowledge. What they do not have is the user's context: what was read, what is
being practiced, what was decided and why, and what went wrong. Mini-moi keeps
that record itself, so a model can be replaced and the history stays.

The solution is in daily use, both for learning in its subject areas and, with
the agent partners, for building the platform and exploring new directions.

It is built through specification-driven development, CI/CD and review by
multiple agents: coding agents detail the specifications with the owner and
produce the code, and both are cross-reviewed by other agents. The use today is
personal, but it is built with engineering discipline and is transferable to
other contexts.

**Built with:** Python, Flask and FastAPI, PostgreSQL and Docker Compose on AWS
(EC2, S3, Parameter Store); GitHub Actions for CI/CD; an LLM gateway on LiteLLM;
human-in-the-loop sign-off for agent actions; retrieval (RAG) with semantic
search over a local embedding model.

This repository documents the system as it works today, keeping what is built
and verified separate from what is planned.

- [ARCHITECTURE.md](ARCHITECTURE.md): the design and the reasons for it
- [OPERATIONS.md](OPERATIONS.md): how the production system runs
- [ROADMAP.md](ROADMAP.md): what comes next and the record of what shipped

---

## Solution approach

| | As of Release 1.2 | Where it goes next |
|---|---|---|
| **1. The platform keeps the memory** | The Vault stores work done on the platform and outside it. The partners search it by meaning (semantic search, RAG) and cite what they find. | A shared notebook for ideas and follow-ups. |
| **2. Two partners that mature in their roles** | Master Craftsman and Chief of Staff, each with tools, skills and memory, by chat, voice and meetings. | Helpers that shadow them. Bounded agents for change control, operations and project management. |
| **3. Agents act within limits** | Partners read, search, draft and propose. Some writes run under standing permission. Specified actions, such as posting an issue or starting delegated work, need the owner's sign-off each time (human-in-the-loop). Approved work is delegated to coding agents. | Partners work in the domains with the user's permissions. |
| **4. New agents and tools join by a standard path** | Coding agents (Claude Code, Codex, Grok) write the designs and the code. A different coding agent reviews each. | One path for every agent: set up, shadow, supervised work, hand-off. |
| **5. New tools adopted as needed, and the platform stays in control** | Open-source LLM gateway (LiteLLM) and agent runtime, with the platform's own model routing, policy and memory. | An open model as one more route. |
| **6. Operated the way a business would** | Two always-on AWS environments, a CI/CD pipeline with rollback, monitoring and alerting, encrypted backups, change control. | Project management and a shared model of meaning, applied to mini-moi itself and then extended. |
| **7. A mini-moi for someone else** | Other users can be created in the learning domains; none is active today. | Simpler, automated set-up of a new user in the learning domains. Longer term, the whole platform can be replicated for another person or setting. |

---

## How it maps to a business

The platform is personal, but the pattern transfers to commercial work: helping
teams retain institutional knowledge, strengthen decisions and execution, and
evolve their tools without starting over. Release 1.3 puts that to the test
with a working business instance; see the [roadmap](ROADMAP.md). Each part of mini-moi answers a
problem a business meets when it puts AI to work. The last column is what the field calls it.

| In mini-moi | The business problem | Field term |
|---|---|---|
| Sign-off with the exact text and a one-time code; three policy tiers | Agents must not act on outside systems unchecked | Human-in-the-loop, agent guardrails |
| Model gateway, route catalogue, capped keys, receipts | Model spend, and dependence on one vendor | LLM gateway, model routing, cost governance |
| The Vault, with cited search scoped per agent | Decisions and reasoning lost between sessions | Organizational memory, retrieval (RAG), access control |
| Guild and Master Craftsman: specify, build, operate, improve | Several coding agents building one system | Agent orchestration, AI-assisted delivery |
| Release classes, rollback, watchdog, backups | Running AI in production | Change management, observability, recovery |
| Partners that keep role and history when the model changes | Models change every few months | Model-agnostic design |

---

## The five domains

Three are learning domains, the ones the platform grew from. Two are partner
domains, where the owner and an agent work together. Release 1.2 gave those
agents improved tools, skills and memory.

| Domain | What it does today |
|---|---|
| **Curator** | Daily reading and sustained research in geopolitics and finance. Each morning it takes in more than 1,000 candidates from international RSS feeds, X bookmarks and theme-driven web search, and delivers 20. A selected article can become a scan, a research thread or a deeper dive with a second model challenging the first. The reader's reactions and comments shape later selections, and a serendipity pool guards against a closed loop. |
| **Mein Deutsch** | German immersion. AI personas in everyday scenes hold unscripted voice conversations adapted to the learner's level, and a real exchange can become a new scene to practise later. Reading and corrected writing feed the same loop, and each session shapes the next. |
| **Meu Português** | The same design for Brazilian Portuguese, for several learners at different levels. Nobody is sorted into a level, and each learner keeps a separate record. |
| **Guild** | The platform's workshop, in four areas: Build, Operate, Improve and the Prototype Lab. Build is the most complete; the other three are live and under construction, each with substantial work behind it. Its agent, **Master Craftsman (MC)**, sets and enforces the standards for how mini-moi is built and operated. It reads the code and the specifications, drafts and proposes changes, hands signed-off work to coding agents and judges what comes back. |
| **Chief of Staff** | The owner's thinking partner across all of mini-moi. **Chief of Staff (CoS)** keeps goals, decisions, reminders and a Board of work in progress, carries professional initiatives, and is expected to disagree when the evidence points away from the easy answer. |

![Guild's opening page: Build, Operate, Improve and the Prototype Lab](docs/figures/release-1.2/guild-landing-2026-12-01.png)

The Prototype Lab is where an idea is tried, proved and kept as a reference
demo. Its first is IoT Connect, an enterprise connectivity management demo: a proof of concept of a full-stack BSS/OSS platform for connectivity services, with a real database, internal APIs, synthetic external APIs, and condensed order-management and billing workflows. It runs in its own containers, so the prototype stays isolated and
portable. Its application skeleton is written to be reused for the next
prototype. It is built as a business system would be: versioned APIs with
strict request models and one error contract, business rules in a service
layer, and PostgreSQL behind a repository interface.
The source, tests and runbook are in
[`prototype-lab/projects/project-iot-connect/`](prototype-lab/projects/project-iot-connect/),
and [ARCHITECTURE.md](ARCHITECTURE.md#the-two-partners-guild-and-chief-of-staff)
has the detail. It is an example of the extra work the platform makes possible.

Three foundations sit under the domains. **Guildhall** is the room where the owner
meets both partners at once, and **Records** keeps those meetings. **The Vault** is
the memory behind the work: the conversations and build sessions where things
were decided.

---

## What Release 1.2 added

Release 1.2 is a major upgrade to Guild and Chief of Staff. Their agent partners,
Master Craftsman and Chief of Staff, now have tools, skills and memory of their
own, and ways to work together, with other agents and with the owner. With this release
they begin to mature into their roles.

**Two partners in production.** Master Craftsman and Chief of Staff each have
their own container and their own tools. Either one is reached by chat or by
voice. Realtime voice was already in the language domains; 1.2 extends it to
both partners. Chief of Staff speaks on the voice model the owner chooses; MC's
voice calls run on one provider for now. Neither reads the other's history, and neither supervises the other. MC's
voice session is narrower than its chat: it reads and answers, and can keep a
note or a task when the owner says yes. Other changes are made in typed chat.

**Three ways to work together.** The owner talks to either partner directly,
asks CoS to take a question to MC, or meets both in Guildhall, which is
new in 1.2: a standing meeting room, the kind a business team keeps in its chat
tool. The owner and both partners are always in it and can step in to talk at any
time.
Other people and other agents can be invited, files can be shared, and work can
be handed out from the conversation. Coding agents join a meeting from the
owner's workstation as participants; that path has had little use so far.

**Memory: the Vault.** New in 1.2, and the platform's long-term memory. All the
work done on the platform is stored in it: conversations with the partners, and Claude Code and Codex build
sessions as they happen. Work done outside the
platform is synced in afterwards: conversations in chat applications such as
Claude, Grok and ChatGPT, added as exports. A source captures nothing until the
owner approves it. So a wide range of the owner's work ends up in one record
the owner controls. The
partners search it by meaning as well as by exact words, get back cited
passages, and draw on it when they reason. MC searches its own copy, which
leaves out career records and CoS conversations.

**Sign-off.** A partner reads, keeps its own notes, and on request saves to
the private repository or files an initiative in the Planning Studio, where
initiatives are kept, all under standing rules the owner sets. Certain actions
need a sign-off each time: posting to the issue tracker, starting delegated work, a
change to access. For those the platform shows the exact text with a one-time
code, and the action goes through only when the owner replies with that code. A receipt
is kept. Nothing is deployed without the owner's approval, as change control
lead.

**Delegated work.** When a job is signed off, a job runner on the workstation takes
it, works in a fresh copy of the repository and reports back; a draft pull
request can follow for build work. Claude Code takes research and build jobs; Codex takes research.

[ARCHITECTURE.md](ARCHITECTURE.md#the-two-partners-guild-and-chief-of-staff)
has the figures and the detail behind each of these.

### How a sign-off works

![A sign-off in Master Craftsman's chat page](docs/figures/release-1.2/signoff-example.png)

- **MC (AI)** understands, answers and drafts. It cannot post to an outside
  system itself.
- **The platform (mini-moi's code, no AI)** turns the draft into a card with the
  exact text and a one-time code. It checks the owner's reply exactly, then acts and
  keeps a receipt.
- **The rule:** an action that needs a sign-off goes through only when the
  platform sees the owner's own message with the right code. The receipt, not MC's
  words, is the confirmation.

---

## Where 1.2 leaves things

In production and in use: both partners by chat and voice, Vault search by
keyword and meaning, Guildhall meetings, and sign-off. Chief of Staff reading a
file shared in a meeting is verified.

In production with little use so far: delegated work, and coding agents in
meetings.

Built and not yet accepted: Master Craftsman reading a meeting file, a sign-off
made inside a meeting, and voice with the partners on a phone.

Known limits: it has one active user, the owner, and has not been used at the
scale of a business; restores from the backups have not been drilled, apart
from the Vault's drill, which is run by hand; production runs on one host with
one operator; and the two language domains are still separate implementations.
[OPERATIONS.md](OPERATIONS.md) keeps the full list.

Saved context is a design choice, not a result. Parts of the loop work today:
Curator's article selection, German's reviewed conversation memory, saved
vocabulary and corrected writing, and the partners retrieving earlier decisions
from the Vault. Whether the partners use that record well over months is
still to be judged, and neither has finished its evaluation.

What is in flight and what comes next are in the solution approach above, and
in full in [ROADMAP.md](ROADMAP.md).

---

## Models are replaceable

![Model-independent partners: the partner stays the same, the model is a route](docs/figures/release-1.2/T2-model-independence.png)

A partner's role, history, permissions and tools belong to mini-moi, not to a
model. A caller asks for a task and a route catalogue says which model serves
it, so a change of model is one reviewed line. The partners' metered calls go
through one gateway, each caller on its own capped key, with a receipt per
call. New tools are adopted as needed, and the platform's routing, policy and
memory stay its own. Curator and the language domains still call their
providers directly; moving them onto the gateway is follow-up work.
[ARCHITECTURE.md](ARCHITECTURE.md#design-principles) has the design principles
in full.

---

## Two product loops

Curator and the language domains show the aim most clearly: use feeds a record,
and the record shapes the next round.

![Curator: the daily loop and going deeper](docs/figures/release-1.2/R1-curator-loop.png)

Curator turns daily reading into a continuing research practice. Reactions
shape the next selection, and a reserve of deliberate variety keeps the learned
profile from becoming a closed loop. The research loop is less mature than
article selection.

![Language practice: conversation, reading and writing, and review feed one memory](docs/figures/release-1.2/R2-language-loop.png)

The language domains turn an unscripted conversation into material for the next
session. The figure holds for both languages. The next step is for the partners
to work in the language domains on the user's behalf.

---

## Product tour

These captures are from Release 1.2. The Guild and Chief of Staff views show
demo content. Each image opens at full size, and the full set is on the
[Look Inside](https://minimoi.ai/tour) page.

### The Guild: building and running the platform

| Guild | Master Craftsman sign-off |
|---|---|
| [![Guild opening page with four cards: Build, Operate, Improve and Prototype Lab](docs/screenshots/release-1.2/guild-landing.jpg)](docs/screenshots/release-1.2/guild-landing.jpg) | [![Master Craftsman chat: a prepared change, a one-time code, the reply with the code, and the confirmation](docs/screenshots/release-1.2/guild-craft-signoff.jpg)](docs/screenshots/release-1.2/guild-craft-signoff.jpg) |
| The Guild opens on four areas of work: Build, Operate, Improve and Prototype Lab. | The Master Craftsman prepares a change and waits. Nothing changes until the reply carries the one-time code. |

| Build Log | Guildhall meeting |
|---|---|
| [![Build Log table of work in progress with status, priority and next step](docs/screenshots/release-1.2/guild-build-log.jpg)](docs/screenshots/release-1.2/guild-build-log.jpg) | [![A Guildhall meeting where the Master Craftsman and the Chief of Staff each answer one question](docs/screenshots/release-1.2/guild-meeting.jpg)](docs/screenshots/release-1.2/guild-meeting.jpg) |
| The Build Log lists tracked work with its status, priority and next step. | In the Guildhall one question goes to both partners, and each answers from its own role. The meeting is kept. |

### The Chief of Staff: goals and follow-through

| Confer | Actions |
|---|---|
| [![A Confer chat that sets a goal with checkpoints and saves the first one as a task](docs/screenshots/release-1.2/cos-confer.jpg)](docs/screenshots/release-1.2/cos-confer.jpg) | [![Actions table listing tasks with priority, holder, status and latest comment](docs/screenshots/release-1.2/cos-actions.jpg)](docs/screenshots/release-1.2/cos-actions.jpg) |
| A conversation with the Chief of Staff turns a goal into checkpoints and saves the first one as a task. | Actions lists each task with its priority, who holds it, its status and the latest comment. |

### The learning domains

| Curator | Mein Deutsch | Meu Português |
|---|---|---|
| [![Curator landing page](docs/screenshots/release-1.2/curator-landing.jpg)](docs/screenshots/release-1.2/curator-landing.jpg) | [![Mein Deutsch landing page](docs/screenshots/release-1.2/german-landing.jpg)](docs/screenshots/release-1.2/german-landing.jpg) | [![Meu Português landing page](docs/screenshots/release-1.2/portuguese-landing.jpg)](docs/screenshots/release-1.2/portuguese-landing.jpg) |
| Daily reading, research, working views and the long-term archive. | German conversation, reading, writing and vocabulary, set in Vienna. | Portuguese practice for several learners, with separate learning records and voice throughout. |

### Curator: daily reading becomes research

| Daily briefing | Article scan |
|---|---|
| [![Curator daily briefing](docs/screenshots/release-1.2/curator-daily-briefing.jpg)](docs/screenshots/release-1.2/curator-daily-briefing.jpg) | [![Opening of a completed Curator scan](docs/screenshots/release-1.2/curator-scan-opening.jpg)](docs/screenshots/release-1.2/curator-scan-opening.jpg) |
| The morning selection ranks articles and keeps Like, Pass and Save close to the reading decision. | The scan ties one article to the question that made it interesting, then pulls out its argument, counterpoint, evidence and next questions. |

| Deeper-dive result | Challenge pass |
|---|---|
| [![Curator deeper-dive research synthesis](docs/screenshots/release-1.2/curator-deeper-synthesis.jpg)](docs/screenshots/release-1.2/curator-deeper-synthesis.jpg) | [![Curator deeper-dive devil's advocate challenge](docs/screenshots/release-1.2/curator-deeper-challenge.jpg)](docs/screenshots/release-1.2/curator-deeper-challenge.jpg) |
| An article can become a deeper dive. The synthesis says what the research did and did not establish. | A separate challenge pass argues against the synthesis. |

### Language practice

| German writing and correction | Portuguese conversation setup |
|---|---|
| [![German writing with an AI correction and explanation](docs/screenshots/release-1.2/german-writing-feedback.jpg)](docs/screenshots/release-1.2/german-writing-feedback.jpg) | [![Portuguese conversation persona choices](docs/screenshots/release-1.2/portuguese-conversation-choice.jpg)](docs/screenshots/release-1.2/portuguese-conversation-choice.jpg) |
| A written text is corrected and explained. | A persona and a voice provider prepare an unscripted conversation in real time. |

---

## More detail

- [ARCHITECTURE.md](ARCHITECTURE.md): the two partners, how they work together,
  the Vault, model independence, the learning domains, and the open design
  questions.
- [OPERATIONS.md](OPERATIONS.md): hosts and services, releases and rollback,
  monitoring, backups and recovery, and the known limits.
- [ROADMAP.md](ROADMAP.md): where mini-moi is going, what is in flight, what is
  next and what is planned, the paths not taken, and the 2026 release record.
- [prototype-lab/projects/project-iot-connect/](prototype-lab/projects/project-iot-connect/):
  the IoT Connect prototype, a layered API application on PostgreSQL with its
  own tests, container and release.
- [docs/runbooks/](docs/runbooks/): operating procedures.
- [docs/README.md](docs/README.md): working references and historical context.

Personal records, conversations and credentials are kept outside this
repository.

The name is a play on "mini-me". The "moi" is a nod to language learning.

---

**Status:** Release 1.2. In daily use since February 2026; on AWS since June 2026; Release 1.2 in production since 9 November 2026.  
**Author:** Robert van Stedum
