# Where persona text lives today

Inventory for build step 1. **Which of these is live on Dev and production is to be confirmed by Codex** (its persona review) from runtime evidence, not from source alone.

| Partner | File | What it holds | Used by (from source) |
|---|---|---|---|
| Master Craftsman | `services/mc_operations/personas/mc-chat/pin.json` → `releases/0.1.36/` | SOUL, AGENTS, RUNTIME, skills, voice card; manifest with hashes | Master Craftsman chat container; voice card read by the walk and the direct path |
| Master Craftsman | `docker/mc-agent/workspace/SOUL.md`, `IDENTITY.md` | Workspace copies | Container workspace (check whether generated from the release) |
| Master Craftsman | `services/mc_operations/workspace/SOUL.md`, `IDENTITY.md` | Workspace copies | Check |
| Both | `planning-studio/initiatives/INIT-2026-0007-interaction-vision/documents/MASTER_CRAFTSMAN_PERSONA.md` v1.1 | Shared manner, approved 16 Oct 2026 | Source of `house/manner.md` |
| Chief of Staff | `docker/cos-agent-a/SOUL.md`, `IDENTITY.md`, `AGENTS.md`, `COS_AGENTS.md`, `MEMORY.md` | Character, relationship, multilingual, tone by context, continuity | Chief of Staff agent container (check) |
| Chief of Staff | `domains/guild/config/cos_soul.md` v0.1 (11 Jun 2026) | Short soul: "make sure the queue is the right queue" | Injected into Chief of Staff `/chat` (per its own footer; check) |
| Chief of Staff | `domains/cos/voice/pin.json` → `releases/0.1.7/voice.json` | Voice card and voices | Chief of Staff voice paths |
| Language practice | `domains/german/data/config/personas.json` + `prompts/*.txt`; `domains/portuguese/data/personas.json` + `personas/*.txt` | Practice characters | Language domains |
| Template | `docs/workspace-templates/SOUL.md.template` | Generic default text | To be replaced by `kits/` |
