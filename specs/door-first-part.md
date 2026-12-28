```
Initiative:   INIT-2026-0037 MiniMoi 1.4
Serves:       TECHNICAL_PLAN_1_4_DOOR_v0.3_2026-12-27.md, parts G, H, I-1, 3b and J; DESIGN_WORKING_NOTES_1_4_CHASSIS_v0.7_2026-12-26.md sections 3b and 4a; HANDOFF_CLAUDE_CODE_1_4_BUILD_DOOR_G_TO_J_2026-12-27.md
Purpose:      Record what was built for the first part of the door, and the choices the builder made
Departs:      Nothing
Supersedes:   None
Status:       draft · Grok · 27 December 2026 · build on branch grok/14-door · comments follow code-comments (candidate) · no push, merge or deployment
```

# Door, first part

One shared check on who is calling and what they may do, good enough for Master Craftsman and Chief of Staff to use both tutors on staging. Written out of the build of parts G and H. Comments follow the installation's comments process (`code-comments`, candidate).

## Why, the goal, and how we will know

The owner: "We want one set of plumbing." 1.5's tutor work has no safe way in yet.

**Goal.** A tutor accepts a request only from a proven caller, for the right installation and environment, with a current right, from exactly one running copy.

**It worked when** the tests named in the brief pass with made-up data, the Board works as it does today, and 1.5 can move onto this without its own workarounds. G: a `dev` key is refused on staging, and the reverse. H: a private question can be posted, and an unsigned answer is unknown.

## Part G · names in the signed request

**Being on the list does not open a route.** Each receiver keeps its own explicit set of environments it serves. A name must be on `names.environments()` and on that receiver's set. Nothing translates `production` into `prod`, or `dev` into `staging`.

| Receiver | Its served set | Where |
|---|---|---|
| Signed request | `dev`, `staging`, `prod` | `SIGNED_REQUEST_ENVIRONMENTS` in `core/domain_api/contract.py`, used by `KeyProfile` and `Authenticator` |
| Master Craftsman's tools | `dev`, `staging`, `prod` | `MC_TOOLS_ENVIRONMENTS` in `core/mc_tools/binding.py`, used by `service.py` |
| The Board | `dev`, `staging`, `prod` | `BOARD_ENVIRONMENTS` in `domains/guild/board_operations.py`, used by `board_actions.py` and `board_headless_runner.py` |

The three sets are equal today. They are three objects, not one shared constant, so a later name on the list does not open these routes until the receiver names it.

The Board's present routes still work with `dev` and `prod`. Staging is now a name the Board can say; no host is switched in this change.

### Inventory · every place that still allows only `dev` and `prod`

Listed by name. Not changed in G, except the receivers in the table above. Historical SQL files are not edited. Step 3b is a later numbered migration; this inventory does not perform it. Nothing recorded under `dev` counts as `staging`.

**Settings (by name only):** `MINIMOI_BOARD_ENV`, `MINIMOI_MC_TOOLS_ENV`, `MINIMOI_MC_LESSONS_ENV`, `MINIMOI_MC_GUEST_ACTIONS_ENV`, `COS_STORE_ENVIRONMENT`. The staging host still calls itself `dev` in some of these; G does not translate that. Changing a host value is not part of G or 3b.

**The tutor path, traced.** Both partners reach a tutor. Master Craftsman's save goes through the portal tool entry, the action context, grants, receipts, runtime announcement, and a direct evidence write on a standing save. Chief of Staff's save goes through `BindingStore` (`domains/cos/binding.py`), which 1.5's `cos_tutor` uses to resolve the turn, keep it live and record the receipt. Python on the signed request and `ToolService` already names `staging`. The remaining Python and the database still refuse it. Codex reproduced PostgreSQL refusals on disposable Postgres for `mc_tool_runtime` and `mc_tool_runtime_history`, and a SQLite refusal for CoS `BindingStore` on `staging`. No later migration drops those checks. `guild.board_operations` stays off this path.

| Constraint | Where | On the tutor save path | Who owns the change |
|---|---|---|---|
| Python allowlist: `MINIMOI_MC_TOOLS_ENV` must be `dev` or `prod` or tools stay off | `minimoi_portal/guild_ui/mc_tools_wiring.py:31` | Yes: portal entry | 3b widens the Python set. The host value is the technical lead's |
| `ActionContext.environment` | `core/minimoi_actions/context.py` | Yes | 3b |
| Grant definition and lookup | `core/minimoi_actions/grants.py` | Yes | 3b |
| Receipt scope | `core/minimoi_actions/receipts.py` `_scope` | Yes | 3b |
| Runtime session and binding | `core/minimoi_actions/bindings.py`; SQL `001_runtime_bindings.sql` | Adjacent harness; widen only if a traced save writes them | 3b if demonstrated |
| Runtime announcement | `core/mc_tools/sql/005_tool_runtime_instance.sql` `mc_tool_runtime_environment_check`; `binding.py` insert | Yes | 3b |
| Runtime history | `core/mc_tools/sql/010_runtime_instance_history.sql` `mc_tool_runtime_history_environment_check`; `binding.py` insert | Yes | 3b |
| Policy in force | `core/mc_tools/sql/006_tool_policy.sql`; `activate_policy` | Yes: listener start | 3b |
| Portal epoch | `core/mc_tools/sql/011_portal_epoch.sql` | Yes: listener start | 3b |
| Standing-save evidence | `core/mc_tools/sql/001_tool_turns.sql` `mc_tool_evidence`; `effects.py` `finish` | Yes: a normal standing save writes this directly, without a proposal | 3b; include in the proof |
| Proposals and taint | `core/mc_tools/sql/001_tool_turns.sql` `mc_tool_proposals`, `mc_tool_conversation_taint` | Offered effects only; demonstrate before widening | 3b if demonstrated |
| Pre-admission refusals | `core/mc_tools/sql/022_pre_admission_refusals.sql` | Yes when a call is refused | 3b |
| Action receipts and grants | `core/minimoi_actions/sql/004_action_receipts.sql`, `005_action_grants.sql` | Yes: one full save receipt | 3b |
| Installation authority | `core/minimoi_actions/installation.py`; SQL `007_installation_authority.sql` | Yes if the save names an installation grant | 3b |
| Standing, standing control, annotations, qualification, enrollment | `core/minimoi_actions/{standing,standing_control}.py`; SQL `002`, `003`, `006`, `008`, `009` | Adjacent harness; include in 3b only if the traced save writes them | 3b if demonstrated |
| Environment column, no `CHECK` | `core/mc_tools/sql/012_board_conversation.sql`, `014_host_artifacts.sql`, `015_agent_contact.sql`, `016_task_watch.sql` | SQL would accept `staging`; Python still refuses earlier | 3b Python; no SQL change unless a check is added later |
| Board operations receipt | `minimoi_portal/guild_ui/sql/008_board_operations.sql` `board_operations_environment_check`; `board_actions.py` | No demonstrated tutor-save dependency | Leave; do not widen without a new trace |
| CoS Board profile | `domains/cos/board_tool.py:107` | Board path only | Leave |
| CoS tutor binding | `domains/cos/binding.py:119`; setting `COS_STORE_ENVIRONMENT` | Yes: CoS `cos_tutor` resolve, live hold and receipt | 3b (local SQLite; no SQL migration). 1.5's `tool_listener.py` `dev` gate stays with 1.5 |
| Guest proposals and evidence | `core/mc_domain_actions/sql/001`, `002` | Guest path | Leave |
| Delegation dispatcher | `core/mc_delegation_dispatcher/sql/001`, `002` | Delegation path | Leave |

**Python checks and data shapes still `dev`/`prod` (unchanged in G):**

- `core/mc_tools/handoffs.py`
- `core/mc_lessons/ledger.py`
- `core/minimoi_actions/{receipts,installation,grants,context,standing_control,bindings,standing}.py`
- `core/mc_learning/{floor_source,statement_journal,corrections,statements}.py`
- `core/supervision/store.py`
- `core/mc_delegation_dispatcher/store.py`
- `core/shared_files/host_lookup.py`
- `core/mc_delegation_runner/{host,cli,envelope}.py`
- `core/agent_publisher/contracts.py`
- `domains/cos/{board_tool,binding}.py`
- `minimoi_portal/guild_ui/{jobs_wiring,mc_tools_wiring,api,supervision,standing_control_routes}.py`
- `minimoi_portal/action_waiting/settings.py`
- `scripts/mc_host/{runtime_install,agent_worker}.py`
- `scripts/operations/provision_team_repositories.py`
- `services/agent_coordinator/job_start_resolver.py`
- `services/minimoi_actions/{runtime_listener,standing_ingress}.py`
- `services/agent_terminal_return/{startup,passive,app}.py`

`core/work_registers.py` allows `dev` and `production` (the word `production`, not `prod`). `core/activity` and `domains/cos` history already name `staging`.

## Part H · where a request came from

Version 2 of the signed request. Version 1 is unchanged and is what the Board still uses.

The signed envelope carries the installation, a conversation and turn on a partner's request (questions as well as saves), the selected message ids on a save, and a work thread when there is one. The same fields in the body must match; if they disagree the request is refused. An origin grants nothing.

The receiver names each route as a question or a change, and names the HTTP methods it will take (`RouteRule`). A caller's `X-MiniMoi-Request-Kind` that says otherwise is refused. A method the rule does not name is refused. A change cannot be a `GET`, and every change needs a valid operation id. Find and Open share the `POST` question route with no operation id, so private words stay out of the address and nothing is changed. `DomainClient.ask` is that call. Practice and word lookup are `GET` questions.

A tutor receiver is version 2 only by construction (`tutor_authenticator`). Mixed `{1, 2}` is refused at construction, and a version-2 receiver cannot carry a version-1 route. German and Portuguese also refuse version 1 on the generic `Authenticator`, including the default. Version 1 stays on the Board (`guild`). Version 2 on the Board's present receiver is refused. Existing shared version-1 tests use the Board's domain.

The answer is signed with the same version. An unsigned or wrongly signed answer is unknown. No reply on a save is unknown, not failed. A retry is signed again and keeps its operation id.

| Tutor route | Kind | Methods | Operation id |
|---|---|---|---|
| `/tutor/exchanges/query` (Find, Open) | question | `POST` | none |
| `/tutor/exchanges` (save) | change | `POST` | required |
| `/tutor/exchanges/recover` | change | `POST` | required |
| `/tutor/practice/…/…` | question | `GET` | none |
| `/tutor/words/…` | question | `GET` | none |

| Header / field | Version 2 |
|---|---|
| `X-MiniMoi-Domain-Version` | `2` |
| `X-MiniMoi-Installation` | listed installation word; must match the key and the receiver |
| `X-MiniMoi-Request-Kind` | `question` or `change`; must match the route |
| `X-MiniMoi-Origin` | canonical JSON of the origin; inside the HMAC |

## Part I-1 · one description, one decision

A caller is described by kind, seat and principal, plus installation, environment, how it was proved, which one credential, its rights, expiry and whether it is withdrawn (`Caller`). It never holds the secret. An origin is not copied into it.

The decision is yes only when that one credential still has the named right, the right is current, and the domain's own rule allows the record and the live turn. Rights of two credentials are never added together. A signed key never carries the owner's authority. Only a later person-session adapter can.

Rights are `domain.thing.verb`. For the tutors the four verbs are `read`, `save`, `review` and `word`. A right whose tutor is not the credential's domain is refused. Saving without review does not need the review right and does not call the model provider. A seat that may only read cannot save or ask for a review. Both `cos` and `mc` may hold these rights.

The final check and the change share one file lock with withdrawal (`Admission`), including across processes. A failed lock setup releases the thread lock and any opened descriptor. A withdrawal is either before the change, and refuses it, or after it. The signed path must name the verified caller and the current turn and record facts; there are no defaults. The same check is used before private words are returned, before a review is sent, and between Find and Open. A rights file that is missing or unreadable means no, including on withdraw. Expiry must be a finite number. Two handles on one store share the lock. The write is atomic. A model wait does not belong inside `change()`.

## Part 3b · staging on the partner-to-tutor path

Staging is a served environment on the traced save path for both partners. Being on `names.environments()` still grants no route. Each receiver keeps its own set.

| Receiver | Served set | Where |
|---|---|---|
| Action context, grants, receipts | `dev`, `staging`, `prod` | `ACTION_ENVIRONMENTS` in `core/minimoi_actions/context.py` |
| CoS tutor binding | `dev`, `staging`, `prod` | `COS_BINDING_ENVIRONMENTS` in `domains/cos/binding.py` |
| MC portal tools entry | the tools' served set | `minimoi_portal/guild_ui/mc_tools_wiring.py` using `served_environment` |

New additive migrations `core/mc_tools/sql/025_staging_environment.sql` and `core/minimoi_actions/sql/013_staging_environment.sql` name staging on runtime, runtime history, policy, portal epoch, standing-save evidence, pre-admission refusals, proposals, taint, handoffs, action grants and action receipts. They replace only the known environment membership CHECKs, after matching PostgreSQL's full canonical definition of the original `dev`/`prod` rule or the known `dev`/`staging`/`prod` form. Extra values, OR, AND, negative membership, a missing named rule or any other wording stop the run and leave the original rule in place. Other CHECKs stay. Historical files still say `dev` and `prod` only. No row is rewritten. Dev, staging and prod grants stay separate rows. Both files are listed in `scripts/operations/mc_prod_db_migrate.sh`.

The host value of `MINIMOI_MC_TOOLS_ENV` and `COS_STORE_ENVIRONMENT` is unchanged here. Claude Code owns staging host configuration. Board operations, delegation, installation, standing and guest tables stay off staging. 1.5's `tool_listener.py` `dev` gate stays with 1.5.

## Part J · one copy, four keys

A tutor takes an exclusive lock on a file in a lock folder made for this, named for that tutor, installation and environment (`ReceiverLock`). That folder is not the tutor's data folder, and an existing folder's mode is not changed. The lock is taken first; signed calls then wait `RECEIVER_WAIT_S` (33 seconds, the freshness window). Without the lock, or during the wait, signed calls are refused. The tutor's own pages stay available. Ownership and authentication are checked again inside the admission lock immediately before a change or a private disclosure. If the file is replaced, signed calls stop. `close()` is idempotent.

`scripts/domain_api/provision_tutor_keys.py` writes four staging keys (CoS and MC × German and Portuguese). Each secret is stored in the caller's folder and in that one receiver's folder, mode 0600. Keys are refused under `data/`. Principal and owner number are required. A matching complete pair is kept during recovery of an incomplete pair; a second full setup is still refused. Key files are read strictly. A copied key would still verify: the folders and the host's `allowed_actors` are part of the proof. The script prints key ids and paths, never secrets, and refuses production.

`SignedReceiver` loads only the named actors for that host. A failed construction releases the lock. Master Craftsman's key is refused on a Chief of Staff receiver, and the reverse. Reading, saving, review and word stay four rights. A stopped turn starts no new save; a save already made is reported only if the caller may still read that record. Save without read is refused. Live-turn and record facts may be trusted callbacks evaluated inside admission.

## What this does not do

Historical migrations stay intact. 1.5's files are not edited. No secret, key or private text is in a log, an error, an address or a test. Host configuration, live keys and the private-network check are not applied. A file lock is not claimed to hold on a second host or on storage that does not keep `flock` (part O).
