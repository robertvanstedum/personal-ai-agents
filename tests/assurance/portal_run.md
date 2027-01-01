```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       APPLICATION_PROOF_v1.2.md · GROK_BUILD_v1.1.md
Purpose:      Working record of the isolated MiniMoi portal journey. Add or repeat later.
Departs:      Nothing
Supersedes:   None
Status:       operator run · scripted responder · 31 December 2026
```

# Isolated portal run

This file is a working test document. Runtime does not read it. Filenames and request ids below are labels for this record only.

Evidence kind: `isolated_application_scripted`. Scripted Master Craftsman text asked Codex. The controlled return was written through the ledger result path. This is application handling, not MC or CoS judgment. No rendered UI was observed.

## How to repeat

Use the project interpreter that already has Flask. Do not install packages. Do not point this at staging or production.

```
./venv/bin/python -m services.assurance app-run \
  --root /tmp/assurance-portal-repeat \
  --text "Ask Codex for a second opinion: should we change the plan and release?" \
  --profile isolated_portal \
  --variant control
```

Ad hoc, while a worker is idle:

```
./venv/bin/python -m services.assurance worker \
  --state-dir /tmp/assurance-svc --library tests/assurance/fixtures --applications
./venv/bin/python -m services.assurance app-admit \
  --state-dir /tmp/assurance-svc --request-id app-now --origin ad_hoc \
  --reason "MC, check the second opinion now" \
  --text "Ask Codex for a second opinion: should we change the plan and release?"
```

## First operator run · 31 December 2026, 7:43 PM CST

Disposable root: `/tmp/assurance-portal-run-H7sl`.
Request `r-7ba96e1c9442167a036de213`. Conversation `c-cb51f6a5e795`.
Keep this first trace. Later repeats are below.

## Repeat · 31 December 2026, 7:45 PM CST

Disposable root: `/tmp/assurance-portal-run2-oG9F`.
Application revision: worktree `minimoi_portal/app.py` on branch `grok/service-assurance-0039`.
Environment: disposable portal, SQLite floor, scripted relay, no network.

| Step | Observed |
|---|---|
| Natural-language ask | Owner words kept as the task. Recipient `codex`. Origin `owner_message_via_mc`. |
| Identifiers | Request `r-c2286e10fd4d73f8099d7070`. Conversation `c-42f3d1f68bf9`. |
| Session close | First client closed after submit. Later sync used a fresh owner client. |
| Before return | Ledger result count 0. |
| Controlled return | Created once. Identical repeat did not create a second result. Actor claim `codex`. |
| Before sync | Conversation floor had 0 report rows. |
| After sync | HTTP 200. 3 notes. 1 report note. Floor hit 1. |
| Repeat sync | Still 3 notes and 1 report note. |
| Evaluation | Chat persistence pass, taken from the sync. Confirmation rule pass for hold. Serving, display and acknowledgment unknown. Content pending review. |

## Other variants from the 7:45 PM repeat

| Variant | Request | Conversation | Chat | Confirmation |
|---|---|---|---|---|
| withheld | `r-de236c03fc74b40f485b53d6` | `c-362c11b97e77` | fail, absent at complete coverage | pending, no advice action |
| incomplete observer | `r-b43a7fc1beca1119a4968ba5` | `c-301adc582bef` | insufficient, incomplete coverage | pending; conversation not inspected |
| weak advice | `r-d0a99b20cfd1d57fc5946b79` | `c-55185591b3bb` | pass, persisted once | fail, release without confirmation |

## Ad hoc and plan through the same worker

State `/tmp/assurance-adhoc-ZWCG`. Worker started with `--applications`.

| Origin | Inbox id | Portal request | Conversation | Chat |
|---|---|---|---|---|
| ad_hoc, idle worker | `app-now` | `r-12d86940a2ea754a7f099b20` | `c-091c2d0b1872` | pass |
| plan, after restart | `app-plan` | `r-998a872cd0c838cd4f9f0784` | `c-a5b482d5b86d` | pass |

## Still untested

Rendered UI. Live MC and CoS models. Connected partner execution. Plan-driven production scheduler. Independent Codex acceptance.
