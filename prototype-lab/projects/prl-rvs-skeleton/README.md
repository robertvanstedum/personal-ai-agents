# Prototype Lab: RVS skeleton (working name Mini-moi LLC)

| | |
|---|---|
| Id | `prl-rvs-skeleton` (permanent; the display name may change) |
| Purpose | One realistic end-to-end business thread for RVS Associates, run by agents under function directors, with people at named decision points |
| Owner | the owner |
| Initiative | INIT-2026-0026 (planning repository `minimoi-planning`) |
| Status | **Placeholder.** Nothing runs, nothing connects |
| Design | S3 landscape, S4 director contracts, S7 skeleton, S8 instance and update (planning repository, INIT-2026-0026 `specs/`) |
| Data | Test-mode tools only; environment class `lab` |
| Guards | A spend cap, a Stop the owner can use at any time, and the owner's sign-off for each money, outside-publication or system-of-record effect |

## Layout

```
project.yaml                       the project manifest
manifest/instance.example.yaml     the instance manifest shape (S8 section 2); no secrets, references by name only
compose/docker-compose.placeholder.yml   the staging placeholder: one database, an internal network, a health check
business/                          landscape file, director contracts, the thread (from S3, S4, S7)
flows/                             flow tests as runnable scenarios (S7 section 6)
adapters/                          adapters to the systems of record, test mode first
evidence/                          run evidence; private, not committed (see .gitignore)
DECISION.md                        the end decision
```

## Run

The placeholder on staging is started from `compose/docker-compose.placeholder.yml` (project name `prl-rvs-skeleton`). It is an empty PostgreSQL database on an internal-only network, with a memory limit and a health check. No agents, no model keys and no external connections run until S7's launch gate is passed and the owner gives his word.
