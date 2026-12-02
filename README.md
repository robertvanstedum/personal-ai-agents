# mini-moi

<div><a name="overview"></a></div>

I built mini-moi to be able to evolve as the AI era develops, and to preserve
optionality and independence. From the start, the design was to keep the models
swappable and to include a local open-source one. The cloud models have the
world's knowledge. What they do not have is my context: what I have read, what
I am practicing, what I decided and why, and what I got wrong. Mini-moi keeps
that record itself, so a model can be replaced and the history stays.

I built it myself, with coding agents, because I wanted to understand it.

I built it on subjects I care about: geopolitics and finance, languages, and
then the work of building the platform itself. That kept me interested. It
meant I was learning in those subjects as well as in AI. And it meant that
whatever else the project proved, I would end up with something I use.

From the start I patterned it on how this would be done in an enterprise: where
context is kept, what an agent is allowed to change, who signs off, and how a
release is made and recovered. The implementation is personal. It has run for
one owner and a few family users, and the scale of a business has not been
tested. The concepts are meant to transfer.

The name is a play on "mini-me". The "moi" is a nod to language learning.

Mini-moi has been in daily use since February 2026 and on AWS since June 2026.
Release 1.2 has been in production since 9 November 2026. This repository
documents the system as it works today, keeping what is built and verified
separate from what is planned.

- [ARCHITECTURE.md](ARCHITECTURE.md): the design and the reasons for it
- [OPERATIONS.md](OPERATIONS.md): how the production system runs
- [ROADMAP.md](ROADMAP.md): what comes next and the record of what shipped

---

## How it maps to a business

Each part of mini-moi answers a problem a business meets when it puts AI to
work. The last column is what the field calls it.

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
domains. Release 1.2 put an AI agent in each, to work with me on the platform
and on my own priorities.

| Domain | What it does today |
|---|---|
| **Curator** | Daily reading and sustained research in geopolitics and finance. Each morning it takes in more than 1,000 candidates from international RSS feeds, X bookmarks and theme-driven web search, and delivers 20. A selected article can become a scan, a research thread or a deeper dive with a second model challenging the first. My reactions and comments shape later selections, and a serendipity pool guards against a closed loop. |
| **Mein Deutsch** | German immersion that began with a trip to Vienna and no chance to speak beforehand. AI personas in everyday scenes hold unscripted voice conversations adapted to what I can manage. It was road-tested on the trip itself, where an unexpected exchange could become a new scene to relive later. Reading and corrected writing feed the same loop, and each session shapes the next. |
| **Meu Português** | The same design for Brazilian Portuguese, to fill a family need: keeping up a second language used at home across different levels. Nobody is sorted into a level. Each person keeps a separate learning record. |
| **Guild** | The platform's workshop, in four areas: Build, Operate, Improve and the Prototype Lab. Build is the most complete; the other three are live and under construction, each with substantial work behind it. Its agent, **Master Craftsman (MC)**, sets and enforces the standards for how mini-moi is built and operated. It reads the code and the specifications, drafts and proposes changes, hands signed-off work to coding agents and judges what comes back. |
| **Chief of Staff** | My thinking partner across all of mini-moi. **Chief of Staff (CoS)** keeps my goals, decisions, reminders and a Board of work in progress, carries professional initiatives, and is expected to disagree when the evidence points away from the easy answer. |

![Guild's opening page: Build, Operate, Improve and the Prototype Lab](docs/figures/release-1.2/guild-landing-2026-12-01.png)

The Prototype Lab is where I try an idea, prove it and keep it as a reference
demo. Its first is IoT Connect, an enterprise connectivity management demo: a proof of concept of a full-stack BSS/OSS platform for connectivity services, with a real database, internal APIs, synthetic external APIs, and condensed order-management and billing workflows. It runs in its own containers, so the prototype stays isolated and
portable. Its application skeleton is written to be reused for the next
prototype. It is built as a business system would be: versioned APIs with
strict request models and one error contract, business rules in a service
layer, and PostgreSQL behind a repository interface.
The source, tests and runbook are in
[`prototype-lab/projects/project-iot-connect/`](prototype-lab/projects/project-iot-connect/),
and [ARCHITECTURE.md](ARCHITECTURE.md#the-two-partners-guild-and-chief-of-staff)
has the detail. It is an example of the extra work the platform makes possible.

Three foundations sit under the domains. **Guildhall** is the room where I meet
both partners at once, and **Records** keeps those meetings. **The Vault** is
the memory behind the work: the conversations and build sessions where things
were decided.

---

## What Release 1.2 added

Release 1.2 is mostly a Guild and Chief of Staff release.

**Two partners in production.** Master Craftsman and Chief of Staff each have
their own container and their own tools. I reach either one by chat or by
voice. Neither reads the other's history, and neither supervises the other. MC's
voice session is narrower than its chat: it reads and answers, and changes are
made in typed chat.

**Three ways to work together.** I talk to either partner directly. I can ask
CoS to take a question to MC. Or the three of us meet in Guildhall. Coding
agents can join a meeting from my workstation as participants; that path is new
and has had little use.

**Memory every participant builds.** The Vault takes in my Claude Code and
Codex build sessions as they happen, my conversations with the partners, and
chat exports I choose to add. A source captures nothing until I approve it. The
partners search it by keyword and by meaning and get back cited passages. MC
has its own index, with my career records and CoS conversations left out.

**Sign-off.** A partner reads, keeps its own notes, and at my request saves to
my private repository or files an initiative in the Planning Studio, where
initiatives are kept, all under standing rules I set. Certain actions need my
sign-off each time: posting to the issue tracker, starting delegated work, a
change to access. For those the platform shows the exact text with a one-time
code, and the action goes through only when I reply with that code. A receipt
is kept. Nothing is deployed without my approval; I act as change control lead.

**Delegated work.** When I sign off a job, a job runner on my workstation takes
it, works in a fresh copy of the repository and reports back; a draft pull
request can follow for build work. Claude Code takes research and build jobs; Codex takes research.

[ARCHITECTURE.md](ARCHITECTURE.md#the-two-partners-guild-and-chief-of-staff)
has the figures and the detail behind each of these.

### How a sign-off works

![A sign-off in Master Craftsman's chat page](docs/figures/release-1.2/signoff-example.png)

```mermaid
flowchart LR
    O([I type]) --> M{{Master Craftsman<br/>drafts 'post X'}}
    M --> P[platform shows card<br/>exact text + code]
    P --> O2([I reply<br/>'yes CODE'])
    O2 -.-> Q[platform checks<br/>the code exactly]
    Q --> G[outside system]
    G --> R[(receipt)]
    class M ai
    class R store
    classDef ai fill:#eef3ff,stroke:#4a6fd1
    classDef store fill:#f4f4f4,stroke:#777
```

- **MC (AI)** understands, answers and drafts. It cannot post to an outside
  system itself.
- **The platform (mini-moi's code, no AI)** turns the draft into a card with the
  exact text and a one-time code. It checks my own reply exactly, then acts and
  keeps a receipt.
- **The rule:** an action that needs a sign-off goes through only when the
  platform sees my own message with the right code. The receipt, not MC's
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

Known limits: restores from the backups have not been drilled, apart from the
Vault's drill, which is run by hand; everything runs on one host with one
operator; and the two language domains are still separate implementations.
[OPERATIONS.md](OPERATIONS.md) keeps the full list.

Saved context is a design choice, not a result. Parts of the loop work today:
Curator's article selection, German's reviewed conversation memory, saved
vocabulary and corrected writing, and the partners retrieving earlier decisions
from the Vault. Whether the partners use that record well over months is
something I still have to judge, and neither has finished its evaluation.

Next is a **shared notebook**: one informal place where the two partners and I
keep ideas before any of them becomes official. After that the roadmap gives the
partners more capability, hardens operations and releases, and then returns to
Curator and the language domains.

---

## Design approach

These are the choices I would make the same way in a business, and the reason
the platform is built the way it is.
[ARCHITECTURE.md](ARCHITECTURE.md#design-principles) has the full statement of
each.

**Operate it, not only build it.** Production is one AWS host behind a tunnel,
with a second, smaller host for Dev and my workstation for Vault capture and
delegated work. Releases go through a pipeline that deploys only what changed
and can roll back. A watchdog judges jobs and services by their last result and
reports to me; it repairs nothing itself. Backups are daily, with a copy off the host;
accounts, the partners' stores and the databases are encrypted.

**Keep memory outside the model.** Context lives in files and stores the
platform owns. Files come first; a database is added when volume or behavior
requires it.

**Use different models for different work.** A caller asks for a task, and a
route catalogue says which model serves it, so a change of model is one reviewed
line. The partners' metered calls go through one gateway, each caller on its
own capped key, with a receipt per call. By design, subscription plans are used
first where they fit, and a switch to a metered route is said in the answer. Voice
connects directly to the provider I choose. Curator and the language domains
still call their providers directly; moving them onto the gateway is follow-up
work. The first version ran entirely on a local model. Production uses cloud
models today, and running on a self-hosted model again is on the roadmap.

**Agents act within limits, and I own the result.** Each partner works through
the tools the platform gives it, under rules I set, with my sign-off for the
actions that matter most. Neither partner can grant authority to the other.

**Specification, build, independent review, my go.** Claude Code, Codex and
Grok contribute planning, design alternatives, implementation, testing and
review. A reviewer other than the author looks at every substantial change. I
define the intent, decide what goes to production, and remain responsible for
it.

---

## Two product loops

Curator and the language domains show the idea most clearly. One
turns daily reading into a continuing research practice. The other turns an
unscripted conversation into material for the next session.

```mermaid
flowchart LR
    A[sources] --> B{{analysis}} --> D[output] --> E([my responses])
    C[(learned profile)] --> B
    E --> C
    S[serendipity +<br/>counterpoint] --> D
    class B ai
    class C store
    class S wide
    classDef ai fill:#eef3ff,stroke:#4a6fd1
    classDef store fill:#f4f4f4,stroke:#777
    classDef wide fill:#fff4e5,stroke:#c98a2b
```

Every figure uses one key: hexagons are model calls, cylinders are stored data,
and orange marks deliberate variety, the rule that keeps a learned profile from
becoming a closed loop.

### Curator: from reading to research

A selected article can remain a quick read, contribute feedback to later
selection, or become the starting point for a longer investigation.

**The daily loop**

```mermaid
flowchart LR
    A[RSS · web · X<br/>more than 1,000 a day] --> B[trust + quality<br/>filters] --> C{{AI ranking vs<br/>learned profile}}
    C --> S[selection<br/>serendipity reserve<br/>source diversity] --> D[daily briefing<br/>20 articles]
    D --> E([my responses<br/>react · save · comment])
    E --> F{{AI extracts<br/>preferences}} --> G[(preference memory)] --> C
    class C,F ai
    class G store
    class S wide
    classDef ai fill:#eef3ff,stroke:#4a6fd1
    classDef store fill:#f4f4f4,stroke:#777
    classDef wide fill:#fff4e5,stroke:#c98a2b
```

**Going deeper**

```mermaid
flowchart LR
    D[briefing article] --> I{{investigate<br/>summary + counterpoint}}
    I --> DD{{deeper dive<br/>synthesis + challenger<br/>+ bibliography}}
    DD --> R[(thinking record<br/>and evidence)]
    R --> E([my responses<br/>notes · leaning · next question])
    E --> I
    O{{AI observations, off cycle<br/>blind spots · lateral links}} --> E
    class I,DD,O ai
    class R store
    class O wide
    classDef ai fill:#eef3ff,stroke:#4a6fd1
    classDef store fill:#f4f4f4,stroke:#777
    classDef wide fill:#fff4e5,stroke:#c98a2b
```

Feedback works at two timescales. Likes, dislikes, saves and comments shape
later article scoring. Research threads, deeper dives and recorded leanings
keep how an issue develops across sources and sessions. The second loop is less
mature than article selection, and the Architecture says where its limits are.

### Language practice: conversation and return

German began with an upcoming trip to Vienna and no chance to speak before
going. The domain answers three practical gaps. First, I need the experience of
getting stuck and recovering in a real exchange. Second, I want to read
engaging, current material without the effort becoming a burden; hints,
translation, audio and shorter excerpts keep me moving. Third, I want reasons to
write about something I find interesting, with correction and an explanation of
my mistakes. Conversation, reading and writing are three answers to those needs,
not three separate exercises.

The persona opens the exchange. The conversation is free-form, and getting
stuck becomes material for later practice, not a reason to fall back on a
scripted lesson.

```mermaid
flowchart TB
    subgraph C3 [3 · Review and drilling]
        direction TB
        L[word library] --> X[drills + review] --> K[Anki cards]
    end
    subgraph C2 [2 · Reading and writing]
        direction TB
        R[real local sources<br/>Brazil · Rio de Janeiro]
        C[four fixed categories<br/>day-to-day · culture and arts<br/>news · local Rio]
        F[content rotates<br/>to stay fresh]
        V[brief view<br/>write · paint to translate<br/>add to library]
        T{{AI feedback<br/>correction · translation}}
        R --> C --> F --> V --> T
    end
    subgraph C1 [1 · Conversation]
        direction TB
        P[personas I write<br/>service · Maria<br/>social · Lucas<br/>travel · Carlos<br/>+ more…]
        S[assemble today's scene<br/>persona + scenario<br/>+ memory of past sessions<br/>+ tutor's next focus]
        B{{live voice<br/>conversation}}
        D{{AI tutor review}}
        P --> S --> B --> D
    end
    D --> E[(progress + persona memory)]
    T --> E
    K --> E
    class B,D,T ai
    class E store
    class F wide
    classDef ai fill:#eef3ff,stroke:#4a6fd1
    classDef store fill:#f4f4f4,stroke:#777
    classDef wide fill:#fff4e5,stroke:#c98a2b
```

The figure uses Portuguese as the example. German works the same way, with
Vienna as its local scene.

German came first and is further along behind the interface. The two domains
are to merge by way of a third language, new to the whole family: the language
and content should change, and the solution should not.

---

## Product tour

These production captures are from 21 July 2026. They show the three learning
domains and predate the partners; a Release 1.2 set is still to come. Each image
opens at full size.

| Curator | Mein Deutsch | Meu Português |
|---|---|---|
| [![Curator landing page with Daily, Scans and Dives, Leanings, and Archive](docs/screenshots/2026-07-21/curator-landing.jpg)](docs/screenshots/2026-07-21/curator-landing.jpg) | [![Mein Deutsch landing page with a Vienna photograph and language-practice entry points](docs/screenshots/2026-07-21/german-landing.jpg)](docs/screenshots/2026-07-21/german-landing.jpg) | [![Meu Português landing page with a Rio photograph and language-practice entry points](docs/screenshots/2026-07-21/portuguese-landing.jpg)](docs/screenshots/2026-07-21/portuguese-landing.jpg) |
| Daily reading, research, working views and the long-term archive. | German conversation, reading, writing and vocabulary, set in Vienna. | Family Portuguese practice with separate learning records and voice throughout. |

### Curator: daily reading becomes research

| Daily briefing | Article scan |
|---|---|
| [![Curator daily briefing with ranked articles and feedback actions](docs/screenshots/2026-07-21/curator-daily-briefing.jpg)](docs/screenshots/2026-07-21/curator-daily-briefing.jpg) | [![Curator scan of an article about current-account imbalances](docs/screenshots/2026-07-21/curator-current-account-scan.jpg)](docs/screenshots/2026-07-21/curator-current-account-scan.jpg) |
| The morning selection ranks articles and keeps Like, Pass and Save close to the reading decision. | The scan ties one article to the question that made it interesting, then pulls out its argument, counterpoint, evidence and next questions. |

| Research controls | Deeper-dive result |
|---|---|
| [![Curator controls for generating a deeper dive or starting a research thread](docs/screenshots/2026-07-21/curator-current-account-research-tools.jpg)](docs/screenshots/2026-07-21/curator-current-account-research-tools.jpg) | [![Curator deeper-dive synthesis about current-account imbalances](docs/screenshots/2026-07-21/curator-current-account-deeper-dive.jpg)](docs/screenshots/2026-07-21/curator-current-account-deeper-dive.jpg) |
| An article can become an immediate deeper dive or a research thread across sessions. | The synthesis says what the research did and did not establish, and includes a separate challenge pass. |

### Language practice

| German writing and correction | Portuguese conversation setup |
|---|---|
| [![A German writing example with an AI correction and explanation beside a photograph of a Vienna café](docs/screenshots/2026-07-21/german-writing-correction.jpg)](docs/screenshots/2026-07-21/german-writing-correction.jpg) | [![Portuguese conversation persona and scene selection beside a photograph from Rio de Janeiro](docs/screenshots/2026-07-21/portuguese-conversation.jpg)](docs/screenshots/2026-07-21/portuguese-conversation.jpg) |
| A demonstration sentence is corrected and explained. | A persona, a scene, a model and a voice prepare an unscripted conversation. |

---

## More detail

- [ARCHITECTURE.md](ARCHITECTURE.md): the two partners, how they work together,
  the Vault, model independence, the learning domains, and the open design
  questions.
- [OPERATIONS.md](OPERATIONS.md): hosts and services, releases and rollback,
  monitoring, backups and recovery, and the known limits.
- [ROADMAP.md](ROADMAP.md): the twelve initiatives in priority order, the paths
  not taken, and the 2026 release record.
- [prototype-lab/projects/project-iot-connect/](prototype-lab/projects/project-iot-connect/):
  the IoT Connect prototype, a layered API application on PostgreSQL with its
  own tests, container and release.
- [docs/runbooks/](docs/runbooks/): operating procedures.
- [docs/README.md](docs/README.md): working references and historical context.

Personal records, conversations and credentials are kept outside this
repository.

---

**Status:** Release 1.2. In daily use since February 2026; on AWS since June 2026; Release 1.2 in production since 9 November 2026.  
**Author:** Robert van Stedum
