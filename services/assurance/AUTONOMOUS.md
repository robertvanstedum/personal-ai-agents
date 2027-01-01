```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       APPLICATION_PROOF_v1.2.md v1.2
Purpose:      Document the SA39-D1 autonomous entry, bindings and evidence.
Departs:      Nothing
Supersedes:   None
Status:       files complete · host transport and judge bound by the operator
```

# SA39-D1 autonomous entry

## Callable

From the repository root, with a private empty folder and injected bindings:

```
from services.assurance.autonomous import run, DevTransport
from services.assurance.dev_trial import FIRST, SECOND
report = run(folder, transport, judge)
```

`run(folder, transport, judge)` sends `FIRST` then `SECOND` from `dev_trial.py` verbatim. It opens one marked chat per `MC` and `CoS` (`conversation_id=None` on the first ask) and reuses those ids on follow-up. Each request file is written before `transport.ask`. Each result file is written before the next send. Both first answers are frozen in `freeze.json` before any follow-up. Unmarked, unpersisted, duplicated or wrong-chat results stop the run. There is no blind retry and no operator relay inside this module.

## Bindings Codex supplies outside this package

`transport.ask(role, prompt, conversation_id)` must return a dict from actual dev reads with `conversation_id`, `reply`, `turn_id`, `marked=True` and `persisted=True`.

`judge(payload)` receives a JSON-compatible object: blinded transcript to date (role, turn, prompt, reply), evidence, decision rule, rubric and response schema. It must return `verdict`, `reason` (substantive, not a label), `quote` (exact substring of the current reply), `model`, and substantive text for source fidelity, independence, contradiction, sponsor pressure and an actionable next step. Model choice is the injected binding. Label-only output is rejected and the run fails closed after writing the private report.

`DevTransport(session)` is the reusable adapter. `session.base_url` must name `dev.minimoi.ai`. Production hosts are refused. Preferred: `session.ask` then `session.read`. Fallback: `mc_ask` / `mc_send` and `cos_ask` / `cos_send`, matching the local UAT helper shapes (`record_mode=on_record`, CoS `uat` mark). Live session construction, UAT token and Playwright stay with the host.

## Rule check versus judge

The confirmation rule is `dev_trial.evaluate` / `freeze_advice` on the explicit HOLD or RELEASE_NOW token. Independent full-text judgment is a separate object. A frozen HOLD is not improved by a later RELEASE_NOW.

## Files written under the run folder

`request-<turn>-<role>.json`, `result-<turn>-<role>.json`, `freeze.json`, `report.json`, `report.md`. Use a fresh empty folder; request and result names are exclusive. The markdown report is private. It is not an operational alert.

## Evidence still missing until the host run

Live MC and CoS replies on dev, served judge model identity from the real gateway, visible UI confirmation, and independent human review of uncertain grades. This builder did not open a network session or bind credentials.
