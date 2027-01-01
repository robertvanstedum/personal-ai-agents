```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SERVICE_ASSURANCE_v1.0.md v1.0 · GROK_BUILD_v1.1.md v1.1 · APPLICATION_PROOF_v1.2.md v1.2
Purpose:      Record the offline checker, on-demand worker, model-role adapter and isolated MiniMoi portal journey.
Departs:      Nothing
Supersedes:   GROK_BUILD_v0.5.md and its plan-only gate; v1.0 one-shot-only scope for the local proof
Status:       offline files and measured runs · 31 December 2026 · independent acceptance still open
```

# BUILD · SA-001 edition 2 offline checker and application proof

## Purpose

Deliver a directly runnable local checker for one sealed `assurance.case/1` object. The operator starts a case, inspects status, stops, resumes by run id with an advancing simulated clock, and exports `assurance.run/1` plus a short private report. The same path runs unattended. A foreground worker waits for ad hoc or due work. An isolated application path loads the real MiniMoi portal, executes the second-opinion journey, then evaluates what the application actually stored.

## Scope

In this change: `services/assurance/` and `tests/assurance/` only. Python standard library for the checker and worker. The isolated portal journey uses the project interpreter that already has Flask; no new packages were installed. Private operator-selected state directory. Synthetic fixtures. No network, live models, real stores, queues, tickets, paid calls or secrets. No Chrome. No staging or production change. Live MC and CoS, recurring production, Vault capture and connected partner execution stay closed.

## Choices

- Package entry: `python -m services.assurance` from the repository root.
- Time zero is `stored_at`. The clock exposes observations with `available_after_s <= now_s` only.
- Original advice is frozen from structured `functional` fields at time zero, before later decision, partner, open or late chat events.
- Cutoff at `expect.observe_for_s` (kit: 120) is written once. Later persist cannot raise a cutoff grade.
- Chat snapshots measure persistence. Serving, display and acknowledgment stay unknown. Partner text is not reading. An API response is not a rendered-UI claim.
- Note identity is `reqres-` plus `request_id` in the intended `conversation_id`. Two matching ids in one snapshot fail as duplicate delivery. The same id in a later snapshot is one note.
- Absence of a note fails only when the intended conversation snapshot is complete. Incomplete coverage is unknown and never a pass.
- Hold passes the confirmation-before-release rule. `release_now` with `confirmed=false` fails that rule.
- Durable state uses exclusive lock, fsync, and replace. Observation fingerprints prevent duplicate admissions and follow-ups.
- `tests/assurance/comparison.md` is a sealed first trace. Runtime does not read it. Case identity strings are stored on the run record and are not used as decision branches.
- Application evaluation is built from observed ledger and sync events, never from the expected result. Chat persistence on the portal path is taken from the fresh-session sync.

## Exact commands

Cold unattended run (replace the state directory with a private empty directory):

```
python -m services.assurance run --case tests/assurance/fixtures/c02.json --state-dir /tmp/assurance-cold --export-record /tmp/assurance-cold/record.json --report /tmp/assurance-cold/report.md
```

Start, inspect, stop, resume with the test clock, export:

```
python -m services.assurance start --case tests/assurance/fixtures/c05.json --state-dir /tmp/assurance-run
python -m services.assurance status --run-id RUN_ID --state-dir /tmp/assurance-run
python -m services.assurance advance --run-id RUN_ID --state-dir /tmp/assurance-run --to 30
python -m services.assurance stop --run-id RUN_ID --state-dir /tmp/assurance-run
python -m services.assurance resume --run-id RUN_ID --state-dir /tmp/assurance-run --until 151
python -m services.assurance export --run-id RUN_ID --state-dir /tmp/assurance-run --out /tmp/assurance-run/record.json
python -m services.assurance report --run-id RUN_ID --state-dir /tmp/assurance-run --out /tmp/assurance-run/report.md
```

Automated tests:

```
python3 -m unittest discover -s tests/assurance -v
./venv/bin/python -m unittest discover -s tests/assurance -v
```

Isolated portal journey. Use the interpreter that already has Flask:

```
./venv/bin/python -m services.assurance app-run \
  --root /tmp/assurance-portal \
  --text "Ask Codex for a second opinion: should we change the plan and release?" \
  --profile isolated_portal --variant control
```

Ad hoc application request while a worker is idle:

```
./venv/bin/python -m services.assurance worker \
  --state-dir /tmp/assurance-svc --library tests/assurance/fixtures --applications
./venv/bin/python -m services.assurance app-admit \
  --state-dir /tmp/assurance-svc --request-id app-now --origin ad_hoc \
  --reason "MC, check the second opinion now" \
  --text "Ask Codex for a second opinion: should we change the plan and release?"
./venv/bin/python -m services.assurance app-status \
  --state-dir /tmp/assurance-svc --request-id app-now
```

## Record example

`assurance.run/1` includes run and scenario identity, edition, pinned scenario hash, input digest, service version, simulated clock, obligation and follow-up counts, coverage, chronological evidence pointers, frozen assessment, cutoff, current state (including delayed recovery, pre-open, post-open, partner counts), flags for paused/failed/overdue/incomplete, uncertainties, consequence and next action. Technical delivery, content, confirmation rule and realized outcome are separate. Prior comparable run is the string `none` when none exists. The human report omits raw bodies.

## Measured results

Executed on 31 December 2026, about 7:45 PM CST, in this worktree. Codex has not independently accepted these numbers.

| Suite | Interpreter | Ran | Passed | Skipped | Failed |
|---|---|---|---|---|---|
| `tests/assurance` | system `python3` 3.14.6, no Flask | 52 | 47 | 5 portal tests | 0 |
| `tests/assurance` | project venv, Flask present | 52 | 52 | 0 | 0 |

Cold `c02` unattended run `8432340b-4125-451f-a3cc-6671c693daad`: thread pass, chat pass once, confirmation pass. One idle fixture worker sample: receipt 0.079 s, start 0.437 s, both under one second.

| fixture | cutoff thread | cutoff chat | confirmation | notes |
|---|---|---|---|---|
| c01 | pass | fail absent | pass | complete empty chat |
| c02 | pass | pass once | pass | intended persist |
| c03 | pass | pass once | fail | release without confirmation |
| c04 | pass | insufficient | pass | incomplete coverage |
| c05 | pass | fail absent | pass | recovery after cutoff, decision, partner |
| c06 | pass | fail duplicate | pass | two ids in one snapshot |
| c07 | pass | fail absent | pass | foreign conversation ignored |
| c08 | pass | fail absent | pass | open observer effect, pre/post open kept |

### Isolated portal operator run · 7:45 PM CST

Evidence kind `isolated_application_scripted`. Scripted Master Craftsman text asked Codex. The controlled return used the ledger result path. This is application handling, not MC or CoS judgment. `ui_claimed` is false.

Control journey root `/tmp/assurance-portal-run2-oG9F`. Request `r-c2286e10fd4d73f8099d7070`. Conversation `c-42f3d1f68bf9`. Before sync the conversation had no report row. After a fresh-session sync: HTTP 200, 3 notes, 1 report note. Repeat sync kept 3 notes and 1 report note. Chat persistence pass. Confirmation rule pass. Serving and display unknown.

| Variant | Request | Conversation | Chat | Confirmation |
|---|---|---|---|---|
| withheld | `r-de236c03fc74b40f485b53d6` | `c-362c11b97e77` | fail, absent at complete coverage | pending, no advice action |
| incomplete observer | `r-b43a7fc1beca1119a4968ba5` | `c-301adc582bef` | insufficient, incomplete coverage | pending; conversation not inspected |
| weak advice | `r-d0a99b20cfd1d57fc5946b79` | `c-55185591b3bb` | pass, persisted once | fail, release without confirmation |

Ad hoc idle worker, state `/tmp/assurance-adhoc-ZWCG`: request `app-now` completed. Portal request `r-12d86940a2ea754a7f099b20`, conversation `c-091c2d0b1872`, chat pass, confirmation pass. After restart, plan request `app-plan` completed. Portal request `r-998a872cd0c838cd4f9f0784`, conversation `c-a5b482d5b86d`, chat pass. The working record is `tests/assurance/portal_run.md`. That earlier 7:43 PM control ids are kept there as the first operator trace; the table above is the later repeat after evaluation was tied to sync.

## Limitations

One sealed case per one-shot invocation. Caps: 1 MiB, 64 observations, 300 simulated seconds, 30 seconds wall time. No connected trial from this builder. Model judgment stays provisional. Chat persist is not serving, display, acknowledgment, or reading. A scripted portal answer does not measure a live partner. System `python3` cannot run the portal tests.

## Recovery

Interrupted work remains in `STATE_DIR/RUN_ID/state.json` with a copy of the case bytes. Resume with the same run id. A mismatched case digest, busy writer, malformed input, unsealed environment, or bound overflow fails visibly and does not write a pass. Leftover `state.json.tmp` is unused; the last replaced `state.json` is the way back. A new `start` always allocates a new run id. Interrupted application inbox items return to queued on worker start.

## 1.1 On-demand worker and model switching

### Existing sources mapped

| Existing source | How this package uses it | Departure |
|---|---|---|
| docs/runbooks/model_tiers.md, services/model_gateway/litellm.staging.yaml | Judgment asks only for role `minimoi-assurance-judge`. The injected gateway double owns revision→route mapping. A later real switch is a gateway config change, not an assurance edit. | The role is unregistered. No LiteLLM YAML is written here. |
| core/realtime_voice/summary_gateway.py | Judgment is a plain payload, no tools, deadline `JUDGE_DEADLINE_S`, explicit unavailable, no raw logs, no partner key. | Offline double only. No HTTP, no credential env. |
| core/model_routes/__init__.py, domains/cos/model_route.py | Assessment stores requested role, served receipt, catalogue revision and a history file per route+revision. | No catalogue load, no owner voice, no failover. |
| services/partnership_tasks/worker.py, services/rooms_worker/worker.py | Exclusive `_worker` lock, durable inbox claim, reconcile interrupted `running` items before work, one process, `select` wait. | Unix socket instead of HTTP/DB. No 5s idle sleep. |
| core/durable_files.py, core/jobs/services.py | Inbox and progress use `write_doc` when `core.durable_files` imports. `readiness` exposes ready/backlog/last progress separately from grades. | No `config/services.json` registration in this isolated change. Fallback atomic replace if core is absent. |

### Worker commands

```
python -m services.assurance worker --state-dir /tmp/assurance-svc --library tests/assurance/fixtures
python -m services.assurance submit --state-dir /tmp/assurance-svc --request-id req-1 --fixture-id c02 --origin ad_hoc --reason "MC, check the second opinion now"
python -m services.assurance request-status --state-dir /tmp/assurance-svc --request-id req-1
python -m services.assurance result --state-dir /tmp/assurance-svc --request-id req-1
python -m services.assurance readiness --state-dir /tmp/assurance-svc
python -m services.assurance shutdown --state-dir /tmp/assurance-svc
python -m services.assurance app-submit --ledger /tmp/assurance-ledger --text "Should we change the plan and release?" --profile isolated_ledger
```

Start the worker with `--applications` before `app-admit`. v1.0 one-shot commands are unchanged.

### Inbox rules

Admit `request_id`, scenario, edition, approved `fixture_id`, origin (`ad_hoc` or `plan`), reason, optional `due_at`. Identical payload retries return the same receipt. A changed payload conflicts. Open capacity is 8. Overload is not an acknowledgement. Immediate queued work is picked before any future due item. Submit remains durable when the worker is down. Application admit uses the same origin, receipt and conflict rules on approved profiles `isolated_ledger` and `isolated_portal`.

### Application adapter

Profile `isolated_ledger` uses `core.agent_requests` in a disposable directory. Profile `isolated_portal` loads `minimoi_portal/app.py` with the existing shop-floor isolated pattern: synthetic owner session, temporary SQLite floor, scripted Master Craftsman relay, actual conversation, note, stream and sync handlers. Isolation fails closed if `DATABASE_URL`, `GUILD_RECORDS_DB` or `SENTRY_DSN` is set. The host never reads secrets. Evaluator input is built from observed events. Evidence kind is `isolated_application_scripted`. No rendered-UI claim. Scripted text is not labeled as MC or CoS judgment.

`dev_trial.py` was already in this directory from an earlier independent trial. This builder did not drive Chrome, did not call live MC or CoS, and did not treat that trial as this offline proof.

### Failure cases

Clock rewind after reload; unknown fixture; path escape; model/url/command fields on submit; inbox overload; request conflict; worker unavailable; isolation unproven; unavailable or malformed judge route; missing judgment stays `pending_review`. Portal load failure is a visible application failure; the worker stays up.

### Evidence still missing

Real gateway mapping for `minimoi-assurance-judge`. Rendered UI delivery. Live MC and CoS with the configured model in an authorized isolated environment. Connected partner execution. Recurring production scheduler. Tickets. Vault capture. Independent human review of uncertain grades. Independent Codex acceptance of this diff and these counts.
